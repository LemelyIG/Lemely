"""Harness-only spend guard for the M-ALL smoke run.

Production's ceiling check (``GeminiClient._check_cost_ceiling``) refuses a call only once
the ledger is AT or ABOVE the ceiling. It makes no estimate of the call it lets through,
and the schema-correction re-call is never checked. This module does not touch it.

The guard sits on the provider request itself: ``GuardedAnthropic`` wraps the Anthropic SDK
client that ``GeminiClient`` is handed, so every ``messages.create`` and ``messages.stream``
(first try, tenacity retry, cap-truncation repeat, schema-correction re-call, re-reads)
passes through ``SpendGuard.reserve`` before anything is sent. Nothing else can bill:

* SDK automatic retries: a wrapped client must have ``max_retries == 0`` (refused otherwise).
* ``messages.count_tokens``: refused. It is free, but its count is documented as an estimate
  that can differ from billing, so it is not a bound; refusing it keeps the wrapper simple.
* ``tools`` (code execution bills container time) and ``document`` blocks: refused, unbounded.
* Any model but ``claude-haiku-5-5`` (Gemini, Sonnet, ...): refused, both in
  ``SmokeGuardClient._call_once`` and at the request itself (``SpendGuard.reserve``).
* Any endpoint but the local magpie gateway: the live client is ``build_gateway_client()``
  (explicit loopback base URL, dummy key, no retries, no proxy or key from the environment)
  and its effective ``base_url`` is re-checked before every request (``gateway_refusal``).
* Files API: refused (the run uploads nothing).
* Durable cap: with a ``DurableLedger`` every attempt is reserved there first (see
  ``spend_ledger.py``); a crash or failure keeps the hold. Three connection errors in a row
  trip the guard (``note_outcome``), which then refuses every later request.

The reservation for one attempt is an upper bound on what the provider can bill for it:

* Input tokens <= UTF-8 bytes of the JSON request body with image payloads removed (byte-
  level BPE: every token is at least one byte), plus the output schema's bytes a second time
  (structured outputs restate it), plus ``REQUEST_OVERHEAD_TOKENS``, plus, per image block,
  ``IMAGE_TOKEN_CAP + PER_IMAGE_OVERHEAD_TOKENS``. ``IMAGE_TOKEN_CAP`` is the documented
  per-image visual-token limit of the high-resolution tier (Claude 4.7 and later: 4,784;
  every other model 1,568). An image is ceil(w/28) x ceil(h/28) visual tokens and anything
  over the limit is downscaled before processing, so no image bills more (vision docs,
  platform.claude.com/docs/en/build-with-claude/vision, read 2026-12-04).
* Input: production totals a reply's input as uncached + cache reads + 5-minute and 1-hour
  writes (``anthropic_adapter._usage_of``). If the read and write fields cover the same prefix
  that is up to twice the prompt (live run 2026-12-04: a ~74k-token prompt priced as 132,284
  tokens, tier 2, $0.0901 instead of $0.0065). So the bound covers B tokens at the dearer of
  input and cache-read rate (uncached + reads) plus B tokens at the dearest write rate, the
  1-hour one whatever TTL the request asked for (the gateway reported 1-hour writes for 5-minute
  requests).
* Output tokens: ``max_tokens``, which bounds thinking too (thinking counts inside it).
* Tier: the long-context (tier-2) rates for every token unless TWICE the input bound is at or
  under the tier line, which then proves neither the true prompt nor production's reading of
  it can pass the line.
* Rates: the elementwise maximum of the repo table (``pricing.py``) and the claude-api
  skill's figures (2026-12-04), so a disagreement always resolves to the higher price.

Accounting: spent = sum over finished attempts of the reply's cost from its usage, or the full
reservation when there is no usable usage (timeout, error, ambiguous reply); that charge is also
written to the ledger COPY. A reply is priced two ways, both at the guard's maximal rates and at
the tier of the larger total, and charged the larger: production's reading (uncached + reads +
the ``usage.cache_creation`` 5-minute and 1-hour writes) and the top-level reading (uncached +
reads + ``cache_creation_input_tokens``). They disagree when the usage object is inconsistent.
An attempt is refused when max(ledger, start + spent) + reserved-in-flight + its reservation
>= ceiling.
A reply whose cost exceeds its reservation trips the guard: every later attempt is refused.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn

import anthropic
import httpx2

from lemely.io.gemini import GeminiClient
from lemely.io.llm.pricing import CLAUDE_PRICING, PriceRow
from lemely.runtime.errors import CostCeilingError, ExternalServiceError
from scripts.mall_smoke.spend_ledger import (
    ALLOWED_MODEL,
    CapExceeded,
    DurableLedger,
    LedgerError,
    ModelRefused,
)

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from lemely.io.cost_ledger import CostLedger
    from lemely.runtime.config import Settings
    from scripts.mall_smoke.launch_ledger import LaunchLedger

#: The only endpoint a model call may reach: the local magpie gateway (owner decision 54).
GATEWAY_URL = "http://127.0.0.1:3425"
GATEWAY_HOST = "127.0.0.1"
GATEWAY_PORT = 3425
#: The SDK needs some key; magpie holds the real credentials. This is never a real secret.
GATEWAY_DUMMY_KEY = "magpie-local-gateway-dummy-key"
#: One client request can become several upstream requests inside magpie (it drives a ``claude``
#: CLI: normally two turns, a few more on its own retries). The durable ledger holds this many
#: times the single-request worst case for every attempt, so those stay covered.
UPSTREAM_ATTEMPT_FACTOR = 3
#: Failed requests in a row with a connection-level error after which the guard stops everything.
CONNECTION_BURST_LIMIT = 3
#: The model name on the wire. Magpie routes ``<provider>/<model>``; the prefix pins the Claude
#: provider (mark-acc2 used it against the same gateway). The guard sees, and checks, the bare
#: ``ALLOWED_MODEL``; this constant is applied after the check and is not caller-controlled.
GATEWAY_WIRE_MODEL = "claude/" + ALLOWED_MODEL

#: Documented per-image visual-token limit, high-resolution tier (the highest of any model).
IMAGE_TOKEN_CAP = 4_784
#: Framing around each image block (its label text is already in the body bytes).
PER_IMAGE_OVERHEAD_TOKENS = 100
#: Input the magpie gateway adds to every request (mark-acc2 measured a fixed 3.3-3.55K prefix
#: and a second whole-script read billed 9K over its static estimate): reserved for explicitly.
GATEWAY_OVERHEAD_TOKENS = 12_288
#: Role and message framing, the structured-output instruction the API adds, end tokens, and the
#: gateway's own additions.
REQUEST_OVERHEAD_TOKENS = 2_000 + GATEWAY_OVERHEAD_TOKENS


class Rates(NamedTuple):
    """USD per 1k tokens."""

    input: float
    cached: float
    output: float
    write_5m: float
    write_1h: float


class ModelRates(NamedTuple):
    tier1: Rates
    tier2: Rates | None
    tier_threshold_tokens: int | None


#: From the claude-api skill (fetched 2026-12-04): Haiku 5.5 $0.10/$0.50 up to 100K prompt
#: tokens, $0.50/$2.50 above; Sonnet 5.5 $2/$10, cache reads $0.10. Writes 1.25x (5 m), 2x (1 h).
SKILL_RATES: dict[str, ModelRates] = {
    "claude-haiku-5-5": ModelRates(
        Rates(0.000100, 0.000010, 0.000500, 0.000125, 0.000200),
        Rates(0.000500, 0.000050, 0.002500, 0.000625, 0.001000),
        100_000,
    ),
    "claude-sonnet-5-5": ModelRates(
        Rates(0.002000, 0.000100, 0.010000, 0.002500, 0.004000), None, None
    ),
}


def _max_rates(a: Rates, b: PriceRow) -> Rates:
    """Field-wise maximum of skill rates ``a`` and a ``pricing.PriceRow`` ``b``."""
    w5 = b.cache_write_5m if b.cache_write_5m is not None else b.input
    w1 = b.cache_write_1h if b.cache_write_1h is not None else b.input
    return Rates(
        max(a.input, b.input),
        max(a.cached, b.cached_input),
        max(a.output, b.output),
        max(a.write_5m, w5),
        max(a.write_1h, w1),
    )


def model_rates(model: str) -> ModelRates:
    """The guard's rates for ``model``: the higher of skill and repo, field by field."""
    if model not in SKILL_RATES:
        raise Unboundable(f"no checked price for {model!r}")
    skill = SKILL_RATES[model]
    row = CLAUDE_PRICING.get(model)
    if row is None:
        return skill
    tier1 = _max_rates(skill.tier1, row)
    thresholds = [t for t in (skill.tier_threshold_tokens, row.tier_threshold_tokens) if t]
    tier2 = skill.tier2
    if row.tier2 is not None:
        tier2 = _max_rates(tier2, row.tier2) if tier2 is not None else _max_rates(tier1, row.tier2)
    return ModelRates(tier1, tier2, min(thresholds) if thresholds else None)


class Unboundable(Exception):
    """A request the guard cannot bound; it is refused."""


@dataclass(frozen=True)
class Bound:
    input_tokens: int
    output_tokens: int
    images: int
    one_hour_ttl: bool


def _strip(node: object, found: dict[str, Any]) -> object:
    """``node`` with image payloads removed; counts images, notes 1-hour TTLs, refuses documents."""
    if isinstance(node, dict):
        kind = node.get("type")
        if kind == "image":
            found["images"] += 1
            return {"type": "image"}
        if kind in ("document", "search_result", "container_upload"):
            raise Unboundable(f"a {kind!r} block cannot be bounded")
        cache = node.get("cache_control")
        if isinstance(cache, dict) and cache.get("ttl") == "1h":
            found["one_hour"] = True
        return {k: _strip(v, found) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [_strip(v, found) for v in node]
    if isinstance(node, (str, int, float, bool)) or node is None:
        return node
    raise Unboundable(f"request holds a {type(node).__name__}, which cannot be sized")


def request_bound(kwargs: dict[str, Any]) -> Bound:
    """Upper bounds on the input and output tokens one ``messages`` request can bill."""
    if kwargs.get("tools"):
        raise Unboundable("tool requests (code execution bills container time) are refused")
    max_tokens = kwargs.get("max_tokens")
    if not isinstance(max_tokens, int) or max_tokens <= 0:
        raise Unboundable("no max_tokens: output is unbounded")
    found: dict[str, Any] = {"images": 0, "one_hour": False}
    body = {k: v for k, v in kwargs.items() if k not in ("timeout", "extra_headers")}
    stripped = _strip(body, found)
    body_bytes = len(json.dumps(stripped, ensure_ascii=False).encode("utf-8"))
    schema = ((kwargs.get("output_config") or {}).get("format") or {}).get("schema")
    schema_bytes = len(json.dumps(schema, ensure_ascii=False).encode("utf-8")) if schema else 0
    images = int(found["images"])
    input_tokens = (
        body_bytes
        + schema_bytes
        + REQUEST_OVERHEAD_TOKENS
        + images * (IMAGE_TOKEN_CAP + PER_IMAGE_OVERHEAD_TOKENS)
    )
    return Bound(input_tokens, max_tokens, images, bool(found["one_hour"]))


def _tier(rates: ModelRates, prompt_tokens: int) -> tuple[Rates, int]:
    if rates.tier2 is not None and rates.tier_threshold_tokens is not None:  # noqa: SIM102
        if prompt_tokens > rates.tier_threshold_tokens:
            return rates.tier2, 2
    return rates.tier1, 1


#: Production can total a reply's input as up to twice the prompt (read and write of one prefix).
PRODUCTION_TOTAL_FACTOR = 2


def reservation_usd(model: str, bound: Bound) -> tuple[float, int]:
    """USD reserved for one attempt, and the tier it was priced at.

    ``bound.input_tokens`` (B) bounds the true prompt; production may total it as up to 2B, so the
    tier is decided on 2B. Worst-case price of that reading: B uncached-or-read tokens plus B
    written tokens at the dearest write rate (1-hour), plus ``max_tokens`` of output.
    """
    rates, tier = _tier(model_rates(model), PRODUCTION_TOTAL_FACTOR * bound.input_tokens)
    write = max(rates.write_5m, rates.write_1h)
    usd = (
        bound.input_tokens / 1000 * (max(rates.input, rates.cached) + write)
        + bound.output_tokens / 1000 * rates.output
    )
    return usd, tier


def _int(obj: object, name: str) -> int | None:
    value = getattr(obj, name, None)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


@dataclass(frozen=True)
class UsageReading:
    """One reply's usage, priced both ways production and the top-level fields can read it."""

    usd: float  # the larger of the two readings
    production_usd: float
    top_level_usd: float
    tier: int
    production_total: int  # uncached + reads + 5m and 1h writes (``_usage_of``)
    top_level_total: int  # uncached + reads + ``cache_creation_input_tokens``
    mismatch: bool  # the detail writes do not add up to the top-level write count


def read_usage(model: str, usage: object) -> UsageReading | None:
    """Price ``usage`` at the guard's rates; None when it is not usable."""
    if usage is None:
        return None
    fresh, out = _int(usage, "input_tokens"), _int(usage, "output_tokens")
    if fresh is None or out is None:
        return None
    read = _int(usage, "cache_read_input_tokens") or 0
    created = _int(usage, "cache_creation_input_tokens") or 0
    split = getattr(usage, "cache_creation", None)
    w5 = _int(split, "ephemeral_5m_input_tokens") if split is not None else None
    w1 = _int(split, "ephemeral_1h_input_tokens") if split is not None else None
    # Production (``anthropic_adapter._usage_of``): the split's writes when there is a split
    # (a missing count is 0), else the top-level count as a 5-minute write.
    p5, p1 = ((w5 or 0), (w1 or 0)) if split is not None else (created, 0)
    production_total = fresh + read + p5 + p1
    top_level_total = fresh + read + created
    rates, tier = _tier(model_rates(model), max(production_total, top_level_total))
    consistent = w5 is not None and w1 is not None and w5 + w1 == created
    # Summed in ``pricing.row_cost``'s order, so equal inputs give bit-equal production prices.
    production = (
        fresh / 1000 * rates.input
        + read / 1000 * rates.cached
        + p5 / 1000 * rates.write_5m
        + p1 / 1000 * rates.write_1h
        + out / 1000 * rates.output
    )
    if consistent:
        t5, t1 = (w5 or 0) / 1000 * rates.write_5m, (w1 or 0) / 1000 * rates.write_1h
    else:
        t5, t1 = created / 1000 * max(rates.write_5m, rates.write_1h), 0.0
    top_level = (
        fresh / 1000 * rates.input
        + read / 1000 * rates.cached
        + t5
        + t1
        + (out / 1000 * rates.output)
    )
    return UsageReading(
        max(production, top_level),
        production,
        top_level,
        tier,
        production_total,
        top_level_total,
        split is not None and not consistent,
    )


def usage_fields(usage: object) -> dict[str, int | None]:
    """Every token count the reply reported, raw (ints only), so a disagreement can be read off."""
    if usage is None:
        return {}
    split = getattr(usage, "cache_creation", None)
    fields = {
        name: _int(usage, name)
        for name in (
            "input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "output_tokens",
        )
    }
    for name in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"):
        fields[f"cache_creation.{name}"] = None if split is None else _int(split, name)
    return fields


def usage_usd(model: str, usage: object) -> float | None:
    """The reply's cost from its usage at the guard's rates; None when usage is not usable."""
    reading = read_usage(model, usage)
    return None if reading is None else reading.usd


@dataclass(frozen=True)
class Refusal:
    """One attempt the guard refused, kept for the report."""

    model: str
    task_tag: str | None
    estimate_usd: float
    ledger_usd: float
    reserved_usd: float
    ceiling_usd: float
    reason: str = "ceiling"


@dataclass
class Attempt:
    """One attempt the guard let through."""

    model: str
    task_tag: str | None
    reserved_usd: float
    tier: int
    input_bound: int
    output_bound: int
    images: int
    actual_usd: float | None = None
    charged_usd: float | None = None
    reported_input_tokens: int | None = None  # top-level fields: uncached + reads + creation
    reported_output_tokens: int | None = None
    production_input_tokens: int | None = None  # production's total: uncached + reads + 5m/1h
    usage_mismatch: bool = False  # the 5m/1h detail does not add up to the top-level creation
    usage_raw: dict[str, int | None] = field(default_factory=dict)  # as the reply reported them
    settled: bool = False
    ledger_id: str | None = None  # the durable ledger's reservation id
    held_usd: float | None = None  # what the durable ledger holds until the reply settles it


@dataclass
class SpendGuard:
    """Reservations, spend and refusals for one run. Thread-safe.

    ``durable`` is the programme's hard cap (``spend_ledger.DurableLedger``): when set, every
    attempt is reserved there, durably, before it is sent (``UPSTREAM_ATTEMPT_FACTOR`` times its
    worst case) and settled there after. Only ``claude-haiku-5-5`` is ever allowed through.
    """

    ledger: CostLedger
    ceiling_usd: float
    start_usd: float
    spent_usd: float = 0.0
    reserved_usd: float = 0.0
    tripped: str | None = None
    durable: DurableLedger | LaunchLedger | None = None
    hold_factor: float = UPSTREAM_ATTEMPT_FACTOR
    #: What the run is doing now (``paper/path``), written into every durable reservation.
    context: str = ""
    connection_failures: int = 0
    attempts: list[Attempt] = field(default_factory=list)
    refusals: list[Refusal] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _local: threading.local = field(default_factory=threading.local)

    @property
    def task_tag(self) -> str | None:
        return getattr(self._local, "task_tag", None)

    @task_tag.setter
    def task_tag(self, value: str | None) -> None:
        self._local.task_tag = value

    def _base(self) -> float:
        return max(self.ledger.total(), self.start_usd + self.spent_usd)

    def refuse(self, model: str, reason: str, estimate: float = math.inf) -> CostCeilingError:
        with self._lock:
            return self._refuse(model, reason, estimate)

    def _refuse(self, model: str, reason: str, estimate: float) -> CostCeilingError:
        base = self._base()
        self.refusals.append(
            Refusal(
                model, self.task_tag, estimate, base, self.reserved_usd, self.ceiling_usd, reason
            )
        )
        return CostCeilingError(
            f"Smoke guard: {reason}: spent ${base:.4f} + reserved ${self.reserved_usd:.4f} + "
            f"worst case ${estimate:.4f} for {self.task_tag} ({model}) vs ceiling "
            f"${self.ceiling_usd:.4f}."
        )

    def reserve(self, kwargs: dict[str, Any]) -> Attempt:
        """Book the attempt's worst case, or raise ``CostCeilingError`` before anything is sent."""
        model = str(kwargs.get("model", ""))
        if model != ALLOWED_MODEL:
            raise self.refuse(model, f"model not allowed: only {ALLOWED_MODEL} is sent")
        try:
            bound = request_bound(kwargs)
            estimate, tier = reservation_usd(model, bound)
        except Unboundable as exc:
            raise self.refuse(model, f"unboundable request ({exc})") from None
        with self._lock:
            if self.tripped is not None:
                raise self._refuse(model, f"guard tripped ({self.tripped})", estimate)
            if self._base() + self.reserved_usd + estimate >= self.ceiling_usd:
                raise self._refuse(model, "would reach the ceiling", estimate)
            ledger_id: str | None = None
            held: float | None = None
            if self.durable is not None:
                held = estimate * self.hold_factor
                try:
                    ledger_id = self.durable.reserve(
                        model, held, tag=f"{self.context}|{self.task_tag}"
                    )
                except (CapExceeded, ModelRefused, LedgerError) as exc:
                    raise self._refuse(
                        model, f"durable ledger refused the reservation ({exc})", estimate
                    ) from None
            self.reserved_usd += estimate
            attempt = Attempt(
                model,
                self.task_tag,
                estimate,
                tier,
                bound.input_tokens,
                bound.output_tokens,
                bound.images,
                ledger_id=ledger_id,
                held_usd=held,
            )
            self.attempts.append(attempt)
            return attempt

    def note_outcome(self, error: BaseException | None) -> None:
        """Count connection-level failures in a row; a burst of them trips the guard."""
        with self._lock:
            if error is None:
                self.connection_failures = 0
                return
            if isinstance(
                error,
                (
                    anthropic.APIConnectionError,
                    httpx2.TransportError,
                    ConnectionError,
                    TimeoutError,
                ),
            ):
                self.connection_failures += 1
                if self.connection_failures >= CONNECTION_BURST_LIMIT and self.tripped is None:
                    self.tripped = f"{self.connection_failures} connection errors in a row"
            else:
                self.connection_failures = 0

    def settle(self, attempt: Attempt, usage: object) -> None:
        """Turn the reservation into spend: the reply's cost, or all of it with no usage."""
        reading = read_usage(attempt.model, usage)
        actual = None if reading is None else reading.usd
        with self._lock:
            if attempt.settled:
                return
            if self.durable is not None and attempt.ledger_id is not None:
                # First, so a failed write leaves the hold in place (and raises).
                self.durable.settle(
                    attempt.ledger_id,
                    actual,
                    note="reply usage at guard rates" if actual is not None else "no usable usage",
                )
            attempt.settled = True
            self.reserved_usd -= attempt.reserved_usd
            attempt.actual_usd = actual
            if reading is not None:
                attempt.reported_input_tokens = reading.top_level_total
                attempt.production_input_tokens = reading.production_total
                attempt.usage_mismatch = reading.mismatch
                attempt.usage_raw = usage_fields(usage)
                attempt.reported_output_tokens = _int(usage, "output_tokens")
            if actual is None:
                attempt.charged_usd = attempt.reserved_usd
                # No reply to record: production books nothing, so the copy gets the reservation.
                self.ledger.add(attempt.reserved_usd, thresholds=[])
            else:
                attempt.charged_usd = actual
                if actual > attempt.reserved_usd:
                    self.tripped = (
                        f"a reply cost ${actual:.6f}, over its ${attempt.reserved_usd:.6f} bound"
                    )
            self.spent_usd += attempt.charged_usd


def _refused_request(path: str) -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(
        message="Smoke guard: not sent",
        request=httpx2.Request("POST", f"https://guard.invalid{path}"),
    )


# ``Any`` below (ANN401, noqa'd): the SDK client, its streams and replies are duck-typed here,
# because tests and the offline fake stand in for them, and the wrappers forward calls untouched.
class _GuardedStream:
    """``messages.stream(...)``'s context manager, settled exactly once on exit."""

    def __init__(
        self, manager: AbstractContextManager[Any], guard: SpendGuard, attempt: Attempt
    ) -> None:
        self._manager = manager
        self._guard = guard
        self._attempt = attempt
        self._stream: Any = None
        self._usage: Any = None

    def __enter__(self) -> _GuardedStream:
        try:
            self._stream = self._manager.__enter__()
        except BaseException as exc:
            self._guard.settle(self._attempt, None)
            self._guard.note_outcome(exc)
            raise
        return self

    def get_final_message(self) -> anthropic.types.Message:
        message = self._stream.get_final_message()
        self._usage = getattr(message, "usage", None)
        return message

    def __exit__(self, *exc: Any) -> Any:  # noqa: ANN401
        try:
            return self._manager.__exit__(*exc)
        finally:
            self._guard.settle(self._attempt, self._usage)
            self._guard.note_outcome(exc[1] if len(exc) > 1 else None)


def gateway_refusal(client: object) -> str | None:
    """Why ``client`` may not send (its effective endpoint is not the local gateway), else None.

    Read off the SDK client's ``base_url`` as it is NOW, so a client re-pointed after
    construction is caught on the next request. Anything that does not parse is refused.
    """
    raw = getattr(client, "base_url", None)
    if raw is None:
        return "the client has no base_url"
    try:
        url = httpx2.URL(str(raw))
    except Exception:
        return f"base_url {raw!r} does not parse"
    if url.scheme != "http" or url.host != GATEWAY_HOST or url.port != GATEWAY_PORT:
        return f"base_url {str(raw)!r} is not {GATEWAY_URL}"
    return None


class _GuardedMessages:
    def __init__(
        self,
        client: Any,  # noqa: ANN401
        guard: SpendGuard,
        *,
        check_endpoint: bool = True,
    ) -> None:
        self._client = client  # ``client.messages`` is looked up per request
        self._guard = guard
        self._check_endpoint = check_endpoint

    @property
    def _inner(self) -> Any:  # noqa: ANN401
        return self._client.messages

    def _reserve(self, kwargs: dict[str, object]) -> Attempt:
        if self._check_endpoint:
            problem = gateway_refusal(self._client)
            if problem is not None:
                raise self._guard.refuse(
                    str(kwargs.get("model", "")), f"endpoint not allowed ({problem})"
                )
        return self._guard.reserve(kwargs)

    def _wire(self, kwargs: dict[str, object]) -> dict[str, object]:
        """The request as sent: live, the model is the provider-pinned wire name."""
        return kwargs if not self._check_endpoint else {**kwargs, "model": GATEWAY_WIRE_MODEL}

    def create(self, **kwargs: object) -> anthropic.types.Message:
        attempt = self._reserve(kwargs)
        try:
            message = self._inner.create(**self._wire(kwargs))
        except BaseException as exc:
            self._guard.settle(attempt, None)
            self._guard.note_outcome(exc)
            raise
        self._guard.settle(attempt, getattr(message, "usage", None))
        self._guard.note_outcome(None)
        return message

    def stream(self, **kwargs: object) -> _GuardedStream:
        attempt = self._reserve(kwargs)
        try:
            manager = self._inner.stream(**self._wire(kwargs))
        except BaseException as exc:
            self._guard.settle(attempt, None)
            self._guard.note_outcome(exc)
            raise
        return _GuardedStream(manager, self._guard, attempt)

    def count_tokens(self, **_: object) -> NoReturn:
        raise _refused_request("/v1/messages/count_tokens")

    def __getattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"Smoke guard: messages.{name} is not allowed")


class _NoAnthropic:
    """The SDK slot when no key is configured: any request fails before it is sent."""

    max_retries = 0

    class _Messages:
        def __getattr__(self, name: str) -> NoReturn:
            raise ExternalServiceError("Smoke guard: no Anthropic key configured")

    messages = _Messages()
    files = _Messages()


class _NoFiles:
    """``client.files``: the smoke run uploads nothing, so every use is refused."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"Smoke guard: files.{name} is not allowed")


def build_gateway_client(transport: httpx2.BaseTransport | None = None) -> anthropic.Anthropic:
    """The only SDK client the live run uses: magpie on loopback, no retries, no ambient config.

    ``base_url`` and a dummy key are passed explicitly, so ``ANTHROPIC_BASE_URL`` and
    ``ANTHROPIC_API_KEY`` in the environment are never read. The HTTP client ignores proxy
    environment variables (``trust_env=False``). ``transport`` is for tests (a mock transport).
    """
    http = httpx2.Client(
        transport=transport,
        trust_env=False,
        timeout=httpx2.Timeout(600.0, connect=10.0),
    )
    return anthropic.Anthropic(
        base_url=GATEWAY_URL,
        api_key=GATEWAY_DUMMY_KEY,
        auth_token=None,
        max_retries=0,
        http_client=http,
    )


class GuardedAnthropic:
    """An Anthropic SDK client whose billable requests all pass ``SpendGuard.reserve`` first.

    Unless ``offline`` (tests and the fake dry run, which never touch a network), the wrapped
    client must point at the local gateway, now and at every request.
    """

    max_retries = 0

    def __init__(
        self,
        inner: Any,  # noqa: ANN401
        guard: SpendGuard,
        *,
        offline: bool = False,
    ) -> None:
        retries = getattr(inner, "max_retries", 0)
        if retries != 0:
            raise ValueError(
                f"Smoke guard: the SDK client has max_retries={retries}; its automatic retries "
                "would send requests the guard never reserved. Use max_retries=0."
            )
        if not offline:
            problem = gateway_refusal(inner)
            if problem is not None:
                raise ValueError(f"Smoke guard: {problem}; only {GATEWAY_URL} is allowed")
        self._inner = inner
        self.messages = _GuardedMessages(inner, guard, check_endpoint=not offline)
        self.files = _NoFiles()

    def __getattr__(self, name: str) -> NoReturn:
        """Refuse every attribute the wrapper does not define (nothing bypasses the guard)."""
        raise AttributeError(f"Smoke guard: client.{name} is not allowed")


class SmokeGuardClient(GeminiClient):
    """A ``GeminiClient`` whose every provider request is reserved against the ceiling first.

    Live (``offline=False``): the SDK client is always ``build_gateway_client()`` (an injected
    one must pass the same endpoint check) and the settings' Anthropic key is never used.
    ``offline`` is for tests and the fake dry run only.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ledger: CostLedger,
        ceiling_usd: float,
        start_usd: float | None = None,
        durable: DurableLedger | LaunchLedger | None = None,
        offline: bool = False,
        _anthropic_client: Any = None,  # noqa: ANN401
        **kwargs: Any,  # noqa: ANN401
    ) -> None:
        self.guard = SpendGuard(
            ledger=ledger,
            ceiling_usd=ceiling_usd,
            start_usd=ledger.total() if start_usd is None else start_usd,
            durable=durable,
        )
        if _anthropic_client is None:
            # Offline with no client: any request fails before it is sent. The settings'
            # Anthropic key is never used to build a client.
            _anthropic_client = _NoAnthropic() if offline else build_gateway_client()
        super().__init__(
            settings,
            ledger=ledger,
            _anthropic_client=GuardedAnthropic(_anthropic_client, self.guard, offline=offline),
            **kwargs,
        )

    @property
    def ceiling_usd(self) -> float:
        return self.guard.ceiling_usd

    @property
    def refusals(self) -> list[Refusal]:
        return self.guard.refusals

    @property
    def attempts(self) -> int:
        return len(self.guard.attempts)

    @property
    def _guard_reserved(self) -> float:
        return self.guard.reserved_usd

    def _call_once(self, model: str, *args: Any, **kwargs: Any) -> str:  # type: ignore[override]  # noqa: ANN401
        task_tag = kwargs.get("task_tag", args[5] if len(args) > 5 else None)
        self.guard.task_tag = task_tag
        if model != ALLOWED_MODEL:
            raise self.guard.refuse(
                model, f"model not allowed: the smoke run sends {ALLOWED_MODEL} only"
            )
        return str(super()._call_once(model, *args, **kwargs))

    def _call_code_execution_once(self, model: str, *args: Any, **kwargs: Any) -> str:  # type: ignore[override]  # noqa: ANN401
        raise self.guard.refuse(model, "code execution is not part of the smoke run")
