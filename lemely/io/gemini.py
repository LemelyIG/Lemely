"""Shared Gemini AI client: retry, persistent cache, cost guard, structured logging."""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import io
import json
import math
import random
import re
import struct
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, Literal, TypeVar, cast

import structlog
from pydantic import BaseModel, ValidationError
from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from lemely.io.cost_ledger import CostLedger
from lemely.io.llm import price_overrides, token_budget
from lemely.io.llm.cost_meter import record_llm_cost, usd_decimal
from lemely.io.llm.errors import CapTruncatedError as _CapTruncatedError
from lemely.io.llm.errors import SchemeDeadlineExceeded
from lemely.io.llm.errors import TransientCallError as _TransientError
from lemely.io.llm.gemini_provider import GeminiProvider
from lemely.io.llm.model_costs import record_model_cost
from lemely.io.llm.pricing import (
    CLAUDE_PRICING,
    CODE_EXECUTION_USD_PER_CONTAINER_HOUR,
    PriceRow,
    claude_row,
    code_claude_row,
    row_cost,
)
from lemely.io.llm.request import (
    LEGACY_CLAUDE_CACHE_PLAN,
    SCHEME_MAX_OUTPUT_TOKENS,
    SCHEME_TASK_TAG,
    CachePlan,
    CodeExecution,
    DocumentInput,
    ImageInput,
    LLMRequest,
    MarkSchemeRequest,
    provider_fingerprint,
    scheme_page_label,
)
from lemely.io.providers import ProviderError, is_anthropic_model
from lemely.io.retry_pause import SharedPause, sleep_in_slices
from lemely.runtime.config import Settings
from lemely.runtime.errors import (
    ConfigError,
    CostCeilingError,
    ExternalServiceError,
    PaidCallGuardError,
    ParseError,
    RunStopError,
)
from lemely.runtime.events import EventType, bus

if TYPE_CHECKING:
    from lemely.io.llm.claude_provider import ClaudeProvider
    from lemely.io.llm.claude_uploads import ClaudeImageUploads
    from lemely.io.llm.provider import Provider, ProviderReply
    from lemely.io.providers.anthropic_adapter import AnthropicAdapter

_T = TypeVar("_T", bound=BaseModel)

# Output-token cap sent on every call. A module constant rather than a literal
# because it feeds the cache-key fingerprint (spec 3.3): changing it changes what
# the model may return, so it must invalidate cached replies.
_MAX_OUTPUT_TOKENS: int = 65536
#: Output cap for a claude- binder read. Haiku at effort "low" still thinks 10k-16k tokens
#: on about half of full-script reads: 4 of 11 second reads hit 16,384, one on both
#: attempts (.superpowers/sdd/binding-investigation.md). Streaming starts above 21,333.
_CLAUDE_BINDER_OUTPUT_CAP: int = 32768
#: The tags that cap applies to: the binder's reads and the chunked reader's overview.
_CLAUDE_BINDER_CAP_TAGS: frozenset[str] = frozenset(
    {"extraction", "binding_second_read", "binding_overview"}
)

# I1: the SDK's `types.PartMediaResolutionLevel` enum members are named
# "MEDIA_RESOLUTION_MEDIUM" etc., not the short "medium"/"high" the plan
# (and every caller of `generate_structured`/`_call_once`) writes — passing
# the short form straight through hits `CaseInSensitiveEnum._missing_`'s
# fallback (it only tries `.upper()`/`.lower()` against the *member name*,
# so "MEDIUM" still doesn't match "MEDIA_RESOLUTION_MEDIUM"), which emits a
# UserWarning and silently sends the literal string "medium" as the level
# instead of a real enum value. Mapped here once so every call site can keep
# using the short, prompt-and-plan-matching form.
_MEDIA_RESOLUTION_LEVELS: dict[str, str] = {
    "low": "MEDIA_RESOLUTION_LOW",
    "medium": "MEDIA_RESOLUTION_MEDIUM",
    "high": "MEDIA_RESOLUTION_HIGH",
    "ultra_high": "MEDIA_RESOLUTION_ULTRA_HIGH",
}

# Built-in pricing table: model-name substring → (input_usd_per_1k, output_usd_per_1k).
# GA rates (M0.2 / #26) — the table previously carried the preview price sheet
# (flash: $0.150/$0.600 per 1M) while the configured model is GA gemini-2.5-flash
# ($0.30/$2.50 per 1M), which understated real spend against total_usd_ceiling by
# 2-4x. Matched by substring so "gemini-2.5-flash-preview-05-20" still maps to the
# flash row (a *model name* can legitimately say "preview" without the pricing
# tier being the old preview tier).
#
# F1 (Gemini 3.x migration, 2026-09-17): 3.x rows added below at the current
# promotional GA rate (re-verified against live docs 17 Sep). Corrected on
# review (2026-09-17): 3.8/3.6-flash bill $0.75/$3.75 per 1M through
# 2026-12-31 ONLY, then $1.50/$7.50 from 2027-01-01. `total_usd_ceiling`
# (enforced against a ledger computed from this table, see `_call_once`)
# would otherwise be enforced against a stale rate once it doubles — the
# $14 ceiling would then trip at roughly $28 of real spend.
#
# US-026: date-gated below. `gemini-3.8-flash`/`-3.6-flash` are
# NOT static keys in `_DEFAULT_PRICING` — `_resolve_pricing` merges a
# date-selected rate for them into a COPY of this table before running its one
# length-descending substring match, so a future maintainer adding a correctly
# priced `gemini-3.8-flash-<suffix>` row still wins on key length exactly as
# the existing sort intends (a promo model is never allowed a second, earlier
# matching path that could shadow it). `FLASH_3X_PROMO_END_DATE` is the single
# constant both that merge and `promo_pricing_status` (surfaced by `lemely
# doctor`) read, so a future price change is one edit. `_resolve_pricing`'s
# `today` clock defaults to the module-level `_today`, resolved by name at
# call time so `unittest.mock.patch("lemely.io.gemini._today", ...)` reaches
# it (as well as the explicit `today=` override tests use to pin either side
# of the boundary).
FLASH_3X_PROMO_END_DATE: date = date(2026, 12, 31)

_FLASH_3X_PROMO_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-3.6-flash",
)
_FLASH_3X_PROMO_RATE: tuple[float, float] = (0.000750, 0.003750)
_FLASH_3X_POST_PROMO_RATE: tuple[float, float] = (0.001500, 0.007500)
# Cached-input rate (USD per 1k) for the promo models, same date gate.
_FLASH_3X_PROMO_CACHED: float = 0.000075
_FLASH_3X_POST_PROMO_CACHED: float = 0.000150

# US-034: `gemini-3.5-flash` had no row here, so the length-descending
# substring match below fell through to the unrecognised-model fallback
# (`gemini-2.5-flash`'s rate) for it — the PRD's headline evidence for this
# story cited a model, `gemini-3.9-pro`, that does not exist on Google's
# published price list and must not be repeated as a real measurement; the
# one genuinely missing row was `gemini-3.5-flash`. No currently configured
# model resolved through the fallback (see `fallback_pricing_status` below),
# so this is a pre-emptive fix, not a correction of an active overrun.
# Source: https://ai.google.dev/gemini-api/docs/pricing, retrieved
# 2026-09-21: $1.50 / $9.00 per 1M tokens. That page was also checked for a
# 2027-01-01 scheduled increase on `gemini-3.5-flash` (the mechanism
# `gemini-3.8/3.6-flash` use, see `FLASH_3X_PROMO_END_DATE` below) —
# unlike those two, the page states no scheduled change for
# `gemini-3.5-flash`, so this is a plain static row rather than a
# date-gated one. Note `gemini-2.5-pro` below is priced <=200k context per
# the same page; if the real rate differs above that context window, this
# table does not yet account for it (out of scope for US-034).
_DEFAULT_PRICING: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.000100, 0.000400),
    "gemini-2.5-flash": (0.000300, 0.002500),
    "gemini-2.5-pro": (0.001250, 0.010000),
    "gemini-3.5-flash-lite": (0.000300, 0.002500),
    "gemini-3.5-flash": (0.001500, 0.009000),
    # Cost-ladder rung 0 (official pricing page, per 1M: $0.25 in / $0.025
    # cached / $1.50 out).
    "gemini-3.1-flash-lite": (0.000250, 0.001500),
}

# Cached-input rate (USD per 1k) by the same substring keys. A row absent here
# has no confirmed cached price, so its cached tokens bill at the full input
# rate: cost is conservatively overstated, never silently discounted.
# gemini-3.8/3.6-flash are date-gated and live in `_dated_cached_table`.
_CACHED_INPUT_PRICING: dict[str, float] = {
    "gemini-3.5-flash-lite": 0.000030,
    "gemini-2.5-flash": 0.000030,
    "gemini-3.1-flash-lite": 0.000025,
}

#: The first day the doubled 3.x-flash prices apply; `CallRecord.usd_2027` prices at it.
PRICE_DATE_2027: date = date(2027, 1, 1)


class UnpricedModelError(ExternalServiceError):
    """A model has no price row; cost-ladder code must not guess."""

    def __init__(self, model: str) -> None:
        super().__init__(f"no price row for model {model!r}")
        self.model = model


def _today() -> date:
    """The module clock.

    A plain function, looked up by name (never captured as a bound default)
    at every call site that needs "now" — `unittest.mock.patch
    ("lemely.io.gemini._today", ...)` therefore reaches every caller,
    `_resolve_pricing` included.
    """
    return datetime.now(UTC).date()


def promo_pricing_status(settings: Settings, today: date | None = None) -> tuple[bool, str]:
    """Advisory status for `lemely doctor`.

    Warns once the 3.8/3.6-flash promotional window
    (`FLASH_3X_PROMO_END_DATE`) is within 30 days of lapsing to the real,
    doubled rate — or has already lapsed — so a developer notices before the
    $14 ceiling silently starts guarding a stale price. Returns (ok, detail);
    never fatal (see `advisory_checks` in `lemely.app.cli.doctor_cmd`).

    A `settings.gemini.pricing` override pinned on any of the promo models
    bypasses the date gate entirely (`_resolve_pricing` checks overrides
    first) — that is pre-existing, intentional override-wins behaviour, not
    something this function changes. But it means "rates now bill at the
    post-promo rate" would be a FALSE claim once the window lapses, so that
    case is reported on its own rather than folded into the date check below.
    """
    overridden = sorted(m for m in _FLASH_3X_PROMO_MODELS if m in settings.gemini.pricing)
    if overridden:
        return (
            False,
            "lemely.toml pins a fixed price for "
            + ", ".join(overridden)
            + " under [gemini.pricing]; that configured price is used regardless of "
            f"FLASH_3X_PROMO_END_DATE ({FLASH_3X_PROMO_END_DATE}) — verify it still "
            "matches the real billed rate, promotional or not.",
        )
    resolved_today = today if today is not None else _today()
    days_left = (FLASH_3X_PROMO_END_DATE - resolved_today).days
    if days_left < 0:
        return (
            False,
            f"3.8/3.6-flash promotional pricing expired {-days_left} day(s) ago "
            f"(on {FLASH_3X_PROMO_END_DATE}); rates now bill at the post-promo rate.",
        )
    if days_left <= 30:
        return (
            False,
            f"3.8/3.6-flash promotional pricing expires in {days_left} day(s) "
            f"(on {FLASH_3X_PROMO_END_DATE}); verify the post-promo rate is still "
            "correct before it takes effect.",
        )
    return (True, f"promotional pricing valid through {FLASH_3X_PROMO_END_DATE}")


_GEMINI_UNSUPPORTED_KEYS = {
    "additionalProperties",
    "additional_properties",
    "$defs",
    "title",
    "default",
}

# F1: 3.x models reject the JSON-Schema `pattern` keyword outright (brief
# #15/B7; live docs re-verified 17 Sep 2026). Stripped only for 3.x models —
# 2.5 still accepts it — as defence-in-depth alongside moving the one
# remaining `pattern`-bearing field (`subject_code`) to a Pydantic validator
# (lemely.core.schemas / loose_schemas / question_papers).
_GEMINI_3X_UNSUPPORTED_KEYS = {"pattern"}

# Model-line detector (F1 approach (b)): matches "gemini-3.5-flash-lite",
# "gemini-3.6-flash", "gemini-3.8-flash", etc. Anything not matching this is
# treated as a 2.x-and-earlier model and keeps the temperature/top_p/seed/
# thinking_budget substrate.
_GEMINI_3X_RE = re.compile(r"^gemini-3\.\d")

# F1 approach (b) note ‡: `thinking_level="minimal"` is only honoured on
# 3.6-flash and 3.5-flash-lite (B7); every other 3.x model falls back to
# "low" if configured with "minimal".
_MINIMAL_THINKING_MODELS_RE = re.compile(r"^gemini-3\.(5-flash-lite|6-flash)\b")

# Ordered weakest → strongest, mirrors google.genai.types.ThinkingLevel. "none" is the
# Claude-only no-thinking effort, ranked lowest; it is not a Gemini ThinkingLevel.
_THINKING_LEVEL_ORDER = {
    "none": -1,
    "minimal": 0,
    "low": 1,
    "medium": 2,
    "high": 3,
    "xhigh": 4,
    "max": 5,
}


def thinking_rank(value: int | str) -> int:
    """Order a resolved thinking value so two can be compared across API lines.

    See :meth:`GeminiClient.resolved_thinking`, which produces the values this
    ranks. A 2.5 model's ``thinking_budget`` is already ordinal (a bigger int means
    more thinking), so it ranks as itself. A 3.x model's ``thinking_level`` is
    a name, so it ranks via ``_THINKING_LEVEL_ORDER``. Public (not
    underscore-prefixed) because callers outside this module — the
    ``AICorrector`` escalation gates in ``correction_ai.py`` — need it to
    decide "would this call actually think harder than the last one" without
    re-deriving the ordering themselves (F1 review MUST-FIX 2).
    """
    if isinstance(value, str):
        return _THINKING_LEVEL_ORDER.get(value, 0)
    return value


def _is_3x(model: str) -> bool:
    """True for a Gemini 3.x model line (``gemini-3.5-flash-lite``, ``gemini-3.8-flash``, ...).

    3.x removes temperature/top_p/top_k/candidate_count, replaces
    ``thinking_budget`` with ``thinking_level``, and rejects the JSON-Schema
    ``pattern`` keyword (brief #15/B7; live docs re-verified 2026-09-17).
    """
    return bool(_GEMINI_3X_RE.match(model))


def _resolve_thinking_level(model: str, requested: str) -> str:
    """Apply the "minimal" fallback rule (F1 approach (b) note ‡)."""
    if requested == "minimal" and not _MINIMAL_THINKING_MODELS_RE.match(model):
        return "low"
    return requested


_process_input_tokens: int = 0
_process_output_tokens: int = 0
_process_accumulated_usd: float = 0.0
_process_cost_by_task: dict[str, float] = {}
_process_call_records: list[CallRecord] = []
#: Open `record_calls` blocks; records are appended only while this is above 0.
_recording_depth: int = 0
_Attempt = Literal["first", "borderline", "escalation"]
#: The harness's current case (`set_call_context`); stamped on every `CallRecord`.
#: A ContextVar, so concurrent worker threads never see each other's case.
_call_case_key: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "gemini_call_case_key", default=None
)
#: Per-call labels set by `generate_structured` and read by `_record_spend`.
#: A ContextVar, so concurrent worker threads never see each other's labels.
_call_labels: contextvars.ContextVar[tuple[_Attempt | None, str | None]] = contextvars.ContextVar(
    "gemini_call_labels", default=(None, None)
)

#: The leaf kind of the structured call in progress (B3 effort lookup); None outside one.
_call_leaf_kind: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "lemely_call_leaf_kind", default=None
)
#: Monotonic deadline shared by every request, retry and correction in a structured call.
_call_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "lemely_call_deadline", default=None
)


#: A check run before every billed provider request (``_call_once``,
#: ``_call_code_execution_once``); None outside :func:`paid_call_guard`. Quiz marking sets one
#: that raises once its claim was taken over, so a superseded run stops before paying again.
#: A ContextVar, so it follows the run into threads started under ``copy_context().run``.
_paid_call_guard: contextvars.ContextVar[Callable[[], None] | None] = contextvars.ContextVar(
    "lemely_paid_call_guard", default=None
)

#: What a run in the web process may last, whole: the backend service's Cloud Run request timeout
#: (``--timeout=300`` in ``deploy.yml``), the tightest limit on that path (the student's claim
#: window is 30 minutes and the quiz's 45). It is what a run gets when nothing says otherwise: a
#: student's run (:func:`paid_call_guard`) and inline quiz marking. The Cloud Tasks worker is the
#: one place with more, its dispatch deadline (:func:`run_budget`, set by its route).
#: ``tests/test_marking_run_window.py`` pins it to the deploy flag.
WEB_RUN_BUDGET_SECONDS: Final = 300.0

#: What a call needs after a pause ends: one request at its whole client timeout (605 s) and the
#: seconds to store its result. A pause that would leave less than this fails the call instead.
#: More than the whole web budget, so a web run waits no more than the floor of
#: :func:`_pause_room_seconds`: no wait longer than that can be shown to fit in a 300 s request.
PAUSE_TAIL_RESERVE_SECONDS: Final = 650.0

#: The monotonic time the run must end by, fixed once when it began (:func:`run_budget`); None
#: outside a run that has a clock. A ContextVar, so it follows the run into threads started under
#: ``copy_context().run``.
_run_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "lemely_run_deadline", default=None
)

#: The stop flag of the group of marking calls this thread belongs to (``run_groups`` sets it when
#: another group fails); None outside one. A paused thread looks at it, see :func:`stop_waits_on`.
_pause_stop: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "lemely_pause_stop", default=None
)


@contextlib.contextmanager
def stop_waits_on(stop: threading.Event | None) -> Iterator[None]:
    """End any wait for a provider's rate limit made inside the block once ``stop`` is set.

    The wait raises :class:`~lemely.runtime.errors.PauseInterruptedError`, a ``RunStopError``, so
    nothing absorbs it and sends one more paid request. A call that is not waiting is not touched:
    marking checks the flag before each leaf, as it always did.
    """
    token = _pause_stop.set(stop)
    try:
        yield
    finally:
        _pause_stop.reset(token)


@contextlib.contextmanager
def run_budget(seconds: float) -> Iterator[None]:
    """Start the clock of a run that may last ``seconds`` in all; the outermost block wins.

    The clock follows the run into threads started under ``copy_context().run`` and is reset
    when the block ends, so a pooled thread never carries one run's clock into the next. A block
    inside another one starts nothing: a run has one end, fixed when it began.
    """
    token = _run_deadline.set(time.monotonic() + seconds) if _run_deadline.get() is None else None
    try:
        yield
    finally:
        if token is not None:
            _run_deadline.reset(token)


def _pause_room_seconds() -> float:
    """How long a pause may still hold a call: the time left in its run, less one request's worth.

    A run has one clock, fixed when it began (:func:`run_budget`; :func:`paid_call_guard` starts
    the web's when nothing has), so waits cannot add up past its end. The answer is never less
    than :data:`RETRY_WAIT_CAP_SECONDS`, what a call always waited. A call with no run clock behind
    it (a teacher's run, whose row nothing keeps fresh through a wait; the CLI), or in a run too
    short to hold a request after a longer one (every web run: 300 s against 650 s), waits no
    longer than that; a longer hint fails the call, as any call whose retries ran out.
    """
    deadline = _run_deadline.get()
    if deadline is None:
        return RETRY_WAIT_CAP_SECONDS
    return max(deadline - PAUSE_TAIL_RESERVE_SECONDS - time.monotonic(), RETRY_WAIT_CAP_SECONDS)


@contextlib.contextmanager
def paid_call_guard(check: Callable[[], None]) -> Iterator[None]:
    """Run ``check`` before each billed request made inside the block; its failure ends the block.

    The check runs after the response cache is consulted (a cache hit costs nothing) and before
    the provider is called, once per request, retries included. A request that makes an explicit
    prefix cache first checks again before the cache is created and before the generation after
    it. It is not a transient error, so the retry policy never swallows it.

    A failure always leaves as a :class:`~lemely.runtime.errors.RunStopError`: the check's own,
    or :class:`~lemely.runtime.errors.PaidCallGuardError` in place of anything else (a database
    error, whose text must not reach a review reason or an event). The first failure is kept:
    later requests re-raise it without running the check again, and the block raises it on exit
    even if code inside absorbed or replaced it, so no result computed around it can be used.

    The block is a run, so it also starts the run's clock if none is running: the web's
    (:data:`WEB_RUN_BUDGET_SECONDS`), the tightest limit a guarded run has. The worker starts a
    longer one before it gets here (:func:`run_budget`). The clock bounds how long a provider's
    rate limit may hold a call (:func:`_pause_room_seconds`). Every wait for that limit runs this
    check between slices, so the run's claim stays confirmed while it waits and a run taken over
    stops waiting.
    """
    stop: RunStopError | None = None

    def guarded() -> None:
        nonlocal stop
        if stop is None:
            try:
                check()
            except RunStopError as exc:
                stop = exc
            except Exception as exc:
                stop = PaidCallGuardError("The check before a paid model call failed")
                stop.__cause__ = exc
        if stop is not None:
            raise stop

    token = _paid_call_guard.set(guarded)
    try:
        with run_budget(WEB_RUN_BUDGET_SECONDS):
            yield
    except Exception:
        if stop is not None:
            raise stop from stop.__cause__
        raise
    finally:
        _paid_call_guard.reset(token)
    if stop is not None:
        raise stop


def run_paid_call_guard() -> None:
    """Run the active :func:`paid_call_guard` check, if any (a no-op outside one)."""
    check = _paid_call_guard.get()
    if check is not None:
        check()


def _remaining_call_seconds() -> float | None:
    deadline = _call_deadline.get()
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Structured generation deadline exceeded")
    return remaining


#: A mark-scheme call through the local Claude gateway is sent as ``claude/<model>``; the bare
#: model id stays the name for provider selection, ledger prices and the deployed route.
SCHEME_GATEWAY_ROUTE_PREFIX = "claude/"
#: The documented most a Claude Haiku/Sonnet reply can hold (platform models overview). The
#: gateway ignored ``max_tokens`` in the fin4 measurement (a probe capped at 1,500 returned
#: 17,098 output tokens), so a gateway call is bounded by this instead of by the cap it sent.
SCHEME_GATEWAY_OUTPUT_CEILING = 128_000
#: Framing the byte rule below does not see: per content block, and once per message.
_SCHEME_BLOCK_OVERHEAD_TOKENS = 16
_SCHEME_INPUT_SLACK_TOKENS = 1_000
#: What an image whose size cannot be read is bounded at (the most one image costs).
_SCHEME_UNREADABLE_IMAGE_TOKENS = 1_600
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _scheme_image_tokens_ub(data: bytes) -> int:
    """At most width x height / 750 tokens for one image; the cap when its size is unreadable."""
    if data[:8] == _PNG_SIGNATURE and data[12:16] == b"IHDR" and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return math.ceil(int(width) * int(height) / 750)
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            return math.ceil(image.width * image.height / 750)
    except Exception:  # an unreadable image: the bound stays conservative
        return _SCHEME_UNREADABLE_IMAGE_TOKENS


def _scheme_input_tokens_ub(request: MarkSchemeRequest) -> int:
    """An upper bound on the input tokens of ``request``.

    A token covers at least one UTF-8 byte of text, and an image at most width x height / 750
    tokens, so the sum is a bound that holds whatever the tokenizer does (a count endpoint
    undercounted the measured gateway by about 2x).
    """
    total = _SCHEME_INPUT_SLACK_TOKENS
    total += len(request.system.encode()) + _SCHEME_BLOCK_OVERHEAD_TOKENS
    total += len(request.user.encode()) + _SCHEME_BLOCK_OVERHEAD_TOKENS
    pages = len(request.pages)
    for page in request.pages:
        text = scheme_page_label(page.number, pages) + page.text
        total += len(text.encode()) + _SCHEME_BLOCK_OVERHEAD_TOKENS
        if request.with_images and page.png is not None:
            total += _scheme_image_tokens_ub(page.png) + _SCHEME_BLOCK_OVERHEAD_TOKENS
    return total


def _scheme_request_bytes(request: MarkSchemeRequest) -> int:
    """What the request body carries, near enough: the text plus the base64 images."""
    size = len(request.system.encode()) + len(request.user.encode())
    for page in request.pages:
        size += len(page.text.encode())
        if request.with_images and page.png is not None:
            size += 4 * math.ceil(len(page.png) / 3)
    return size


#: The pixel-box version of the structured call in progress (a Claude request that asks
#: for pixel boxes and has them converted); None outside one, and on every Gemini call.
_call_box_convention: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "lemely_call_box_convention", default=None
)
#: The per-script cost accumulator `script_cost_scope` opens; None outside one.
_script_cost: contextvars.ContextVar[dict[str, float] | None] = contextvars.ContextVar(
    "lemely_script_cost", default=None
)
#: The key of the open `script_cost_scope`, stamped on every `gemini_call` line so the
#: calls of one script (even from separate scopes with the same key) add up by key.
_script_key: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "lemely_script_key", default=None
)


#: `GeminiSettings.paper_cost_target_usd`'s default, used when settings carry a
#: non-numeric target (test doubles) so the scope's `finally` never raises.
_DEFAULT_SCRIPT_COST_TARGET_USD = 0.10


@contextlib.contextmanager
def script_cost_scope(settings: Settings, *, script_key: str) -> Iterator[dict[str, float]]:
    """Add up one script's paid calls by task tag; warn past ``paper_cost_target_usd``.

    Threads see the scope when started under ``contextvars.copy_context().run``
    (the binder's two reads and the uploads are). Never raises, never blocks.
    """
    costs: dict[str, float] = {}
    token = _script_cost.set(costs)
    key_token = _script_key.set(script_key)
    try:
        yield costs
    finally:
        _script_key.reset(key_token)
        _script_cost.reset(token)
        total = sum(costs.values())
        target = settings.gemini.paper_cost_target_usd
        if not isinstance(target, (int, float)) or isinstance(target, bool):
            target = _DEFAULT_SCRIPT_COST_TARGET_USD
        if total > target:
            structlog.get_logger().warning(
                "script_over_cost_target",
                script_key=script_key,
                total_usd=round(total, 6),
                target_usd=target,
                by_tag={tag: round(usd, 6) for tag, usd in sorted(costs.items())},
            )


#: The record this thread appended last (by identity, not list index), so a
#: structured-output failure marks exactly its own record even if a concurrent
#: reset has since replaced the list.
_thread_state = threading.local()

#: Spec 2026-09-26 §9. The four process counters above and `CostLedger.add`
#: are read-modify-write; the re-read stage and the Files API uploads run
#: them from worker threads. One module-level lock, because the state it
#: guards is module-level.
_SPEND_LOCK = threading.Lock()

#: The longest one exponential backoff sleeps (jitter, at most ``backoff_seconds``, comes on top),
#: and the longest a provider's ``Retry-After`` is waited out by a run that cannot be shown to
#: have room for more: the floor of :func:`_pause_room_seconds`, what every call did before the
#: shared pause existed. ``tests/test_marking_run_window.py`` reads it.
RETRY_WAIT_CAP_SECONDS: Final = 60.0

_TRANSIENT_MARKERS = ("500", "503", "rate limit", "resource exhausted", "connection")
_UPLOAD_ACTIVE_POLL_SECONDS = 0.5
_UPLOAD_ACTIVE_TIMEOUT_SECONDS = 30.0


def _is_transient(exc: BaseException) -> bool:
    """Whether an SDK exception is worth retrying (the `_call_once` rule, shared)."""
    msg = str(exc).lower()
    return any(t in msg for t in _TRANSIENT_MARKERS)


def _file_state_name(state: object) -> str:
    """``types.FileState.ACTIVE`` -> ``"ACTIVE"``; a bare string or mock -> ``str()`` of it."""
    return str(getattr(state, "name", None) or state)


def _reset_process_counters() -> None:
    global \
        _process_input_tokens, \
        _process_output_tokens, \
        _process_accumulated_usd, \
        _process_cost_by_task, \
        _process_call_records
    with _SPEND_LOCK:
        _process_input_tokens = 0
        _process_output_tokens = 0
        _process_accumulated_usd = 0.0
        _process_cost_by_task = {}
        _process_call_records = []


def reset_process_counters() -> None:
    """Reset the process-wide token/USD counters that back ``per_run_token_ceiling``.

    M0.2 / #26: until ``cache_mode="bypass"`` existed, a cache hit always
    returned before the check ran, so this ceiling was effectively dead. Bypassed
    calls reach the API every time, which is what arms it.

    The counters accumulate for the lifetime of the process **on purpose**: the
    ceiling is per *run*, and a run is allowed to drive many sweeps. Sizing it
    is therefore a budget decision, not a code one — ``lemely.toml`` sets the
    operative value (2,000,000, against ~115k tokens per golden sweep, so ~17
    sweeps fit). A multi-sweep run must NOT reset between its sweeps: that would
    convert a run-level budget guard into a per-sweep one and let a runaway
    script spend without limit.

    Call this only when a long-lived process genuinely begins a second,
    independent run. Previously exposed only as the private
    ``_reset_process_counters`` test helper.
    """
    _reset_process_counters()


def process_token_totals() -> tuple[int, int]:
    """Read-only accessor for tests / doctor: (input_tokens, output_tokens).

    Fix round 1: read under `_SPEND_LOCK` -- these counters are written
    from worker threads (Files API uploads, wave-2 re-reads), so an
    unlocked read could observe a torn update.
    """
    with _SPEND_LOCK:
        return _process_input_tokens, _process_output_tokens


def process_token_totals_by_task() -> dict[str, float]:
    """Return accumulated USD cost broken down by task_tag.

    Fix round 1: read under `_SPEND_LOCK`, same reasoning as
    :func:`process_token_totals`.
    """
    with _SPEND_LOCK:
        return dict(_process_cost_by_task)


def _resolve_pricing(
    model: str, settings: Settings, *, today: Callable[[], date] | None = None
) -> tuple[float, float]:
    """Return (input_usd_per_1k, output_usd_per_1k) for the given model.

    Checks user-configured overrides first. Then resolves the 3.8/3.6-flash promotional rate (US-026 — see `FLASH_3X_PROMO_END_DATE`) for
    "today" and merges it into a COPY of `_DEFAULT_PRICING` under those two
    exact keys, so the length-descending substring match below is the ONLY
    matching mechanism in this function — a promo model can never shadow, or
    be shadowed by, another row via a second matching path. Falls back to
    Flash rates with a warning if the model is unrecognised.

    ``today`` is injectable so tests can pin both sides of the promo
    boundary without depending on the real calendar; when omitted it is
    resolved from the module clock `_today` BY NAME at call time (not bound
    as a default), so `mock.patch("lemely.io.gemini._today", ...)` reaches
    this function too.
    """
    user = settings.gemini.pricing
    if model in user:
        p = user[model]
        return (float(p[0]), float(p[1]))
    pricing_table = _dated_pricing_table((today or _today)())
    # Substring match against built-in table (longest key wins to avoid flash matching flash-lite).
    for key in sorted(pricing_table, key=len, reverse=True):
        if key in model:
            return pricing_table[key]
    structlog.get_logger().warning("gemini_unknown_model_pricing", model=model)
    return _DEFAULT_PRICING["gemini-2.5-flash"]


def _dated_pricing_table(today: date) -> dict[str, tuple[float, float]]:
    """`_DEFAULT_PRICING` with the promo/post-promo rate merged in.

    Merged in for `_FLASH_3X_PROMO_MODELS` as of `today` (US-026). Shared by
    `_resolve_pricing` and `fallback_pricing_status` so the two can never
    disagree about which models have a real row versus fall through to the
    unrecognised-model fallback.
    """
    promo_rate = (
        _FLASH_3X_PROMO_RATE if today <= FLASH_3X_PROMO_END_DATE else _FLASH_3X_POST_PROMO_RATE
    )
    return {**_DEFAULT_PRICING, **dict.fromkeys(_FLASH_3X_PROMO_MODELS, promo_rate)}


def _dated_cached_table(today: date) -> dict[str, float]:
    """`_CACHED_INPUT_PRICING` with the date-gated promo models' cached rate merged in."""
    cached = (
        _FLASH_3X_PROMO_CACHED if today <= FLASH_3X_PROMO_END_DATE else _FLASH_3X_POST_PROMO_CACHED
    )
    return {**_CACHED_INPUT_PRICING, **dict.fromkeys(_FLASH_3X_PROMO_MODELS, cached)}


def price_row(
    model: str,
    settings: Settings,
    *,
    on: date,
    snapshot: price_overrides.Snapshot | None = None,
) -> PriceRow:
    """The USD-per-1k price row for ``model`` as of ``on``.

    The same user-override-then-longest-substring match as `_resolve_pricing`,
    but an unknown model raises :class:`UnpricedModelError` instead of
    silently borrowing another model's rate. A user override carries no cached
    rate, so its cached tokens bill at its input rate. An admin price override
    (UD13-D) wins over both; it comes from ``snapshot`` when given, else from the
    installed registry.
    """
    user = settings.gemini.pricing
    config_row: PriceRow | None = None
    if model in user:
        p = user[model]
        config_row = PriceRow(float(p[0]), float(p[0]), float(p[1]))
    row = price_overrides.resolve_in(
        snapshot if snapshot is not None else price_overrides.current(),
        model,
        code_price_row(model, on),
        config_row,
    )
    if row is None:
        raise UnpricedModelError(model)
    return row


def code_price_models(on: date) -> list[str]:
    """Every model id the built-in tables price as of ``on`` (Claude rows, Gemini rows)."""
    return sorted({*CLAUDE_PRICING, *_dated_pricing_table(on)})


def code_price_row(model: str, on: date) -> PriceRow | None:
    """The built-in table's row for ``model`` as of ``on`` (no override, no config), or None."""
    if is_anthropic_model(model):
        return code_claude_row(model)
    table = _dated_pricing_table(on)
    cached_table = _dated_cached_table(on)
    for key in sorted(table, key=len, reverse=True):
        if key in model:
            in_price, out_price = table[key]
            return PriceRow(in_price, cached_table.get(key, in_price), out_price)
    return None


def _row_cost(row: PriceRow, *, input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    return row_cost(
        row, input_tokens=input_tokens, cached_tokens=cached_tokens, output_tokens=output_tokens
    )


def _usage_number(meta: Any, name: str) -> float:
    """A usage field as a number; a missing field or a mock attribute reads as 0."""
    raw = getattr(meta, name, 0)
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return 0
    return max(raw, 0)


def price_call(
    model: str,
    settings: Settings,
    *,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    on: date,
    cache_write_5m_tokens: int = 0,
    cache_write_1h_tokens: int = 0,
    container_seconds: float = 0.0,
) -> float:
    """USD for one call as of ``on``.

    Uncached input is ``input_tokens - cached_tokens`` at the input rate, cached
    input is at the cached rate, and ``output_tokens`` must already include
    thinking tokens (they bill as output).
    """
    # One snapshot prices the whole call: the token row and the container hour never mix two.
    snapshot = price_overrides.current()
    hour = price_overrides.code_execution_hour_in(snapshot)
    return row_cost(
        price_row(model, settings, on=on, snapshot=snapshot),
        input_tokens=input_tokens,
        cached_tokens=cached_tokens,
        output_tokens=output_tokens,
        cache_write_5m_tokens=cache_write_5m_tokens,
        cache_write_1h_tokens=cache_write_1h_tokens,
        container_seconds=container_seconds,
        container_usd_per_hour=CODE_EXECUTION_USD_PER_CONTAINER_HOUR if hour is None else hour,
    )


@dataclass(frozen=True)
class CallRecord:
    """One paid model call: tokens, both price points, and who asked for it."""

    provider: str
    task_tag: str | None
    model: str
    thinking: str | int | None
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    thinking_tokens: int
    usd_now: float
    usd_2027: float
    latency_ms: int
    attempt: _Attempt | None
    question_id: str | None
    case_key: str | None
    #: False when the response failed structured-output validation; the record
    #: is still appended before the error propagates.
    parse_ok: bool
    #: Claude prompt-cache writes (5-minute and 1-hour), part of ``input_tokens``.
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    #: Billed code-execution container time.
    container_seconds: float = 0.0
    #: Which generation of a multi-call task this was (a mark-scheme parse's ``full``,
    #: ``resend``, ``fixq3``, ``redo``, ``retry`` or ``verify``); None for every other call.
    phase: str | None = None


def process_call_records() -> list[CallRecord]:
    """A copy of every `CallRecord` appended since the last reset.

    Empty unless a :func:`record_calls` block is (or was, until its outermost
    exit) active: the default path records nothing.
    """
    with _SPEND_LOCK:
        return list(_process_call_records)


@contextlib.contextmanager
def record_calls() -> Iterator[None]:
    """Append a `CallRecord` for every paid call made while this block is open.

    Off by default, so a long-lived process (the web app) never accumulates
    records. Process-wide, not per-thread, because the harness marks from
    worker threads. Blocks nest; when the outermost one exits the records are
    cleared, so read them (:func:`process_call_records`) inside the block.
    """
    global _recording_depth, _process_call_records
    with _SPEND_LOCK:
        _recording_depth += 1
    try:
        yield
    finally:
        with _SPEND_LOCK:
            _recording_depth -= 1
            if _recording_depth == 0:
                _process_call_records = []


def set_call_context(*, case_key: str | None) -> None:
    """Name the case the harness is running; later records carry it as `case_key`."""
    _call_case_key.set(case_key)


#: Lifetime of an explicit prefix cache (cost-ladder lever A3): long enough for
#: one paper's scripts marked back to back, short enough that storage stays small.
PREFIX_CACHE_TTL_SECONDS: int = 600
#: A cache within this many seconds of expiry is not reused: a call that starts
#: on it could reach the API after it has gone.
_PREFIX_CACHE_EXPIRY_MARGIN_SECONDS: int = 30
#: The ``task_tag`` of the `CallRecord` that carries an explicit cache's cost.
PREFIX_CACHE_TASK_TAG = "correction_prefix_cache"
#: Explicit context-cache storage, USD per 1M tokens per hour, by the same
#: longest-substring match as the price tables. Rows given by the cost-ladder
#: controller (2026-10-19): gemini-3.8/3.6-flash store at $0.50 through
#: ``FLASH_3X_PROMO_END_DATE`` and $1.00 after it (the same date gate as their
#: token prices); gemini-3.5-flash-lite stores at $1.00 on both sides. Any other
#: model has no storage row and :func:`prefix_cache_storage_usd` raises
#: :class:`UnpricedModelError` rather than guess.
_CACHE_STORAGE_PROMO_USD_PER_MTOK_HOUR: float = 0.50
_CACHE_STORAGE_POST_PROMO_USD_PER_MTOK_HOUR: float = 1.00
_CACHE_STORAGE_STATIC_USD_PER_MTOK_HOUR: dict[str, float] = {"gemini-3.5-flash-lite": 1.00}


def _cache_storage_rate(model: str, *, on: date) -> float:
    """USD per 1M tokens per hour of explicit-cache storage for ``model`` as of ``on``."""
    promo = (
        _CACHE_STORAGE_PROMO_USD_PER_MTOK_HOUR
        if on <= FLASH_3X_PROMO_END_DATE
        else _CACHE_STORAGE_POST_PROMO_USD_PER_MTOK_HOUR
    )
    table = {
        **_CACHE_STORAGE_STATIC_USD_PER_MTOK_HOUR,
        **dict.fromkeys(_FLASH_3X_PROMO_MODELS, promo),
    }
    for key in sorted(table, key=len, reverse=True):
        if key in model:
            return table[key]
    raise UnpricedModelError(model)


def prefix_cache_storage_usd(model: str, tokens: int, ttl_seconds: int, *, on: date) -> float:
    """USD to keep ``tokens`` in an explicit cache for ``ttl_seconds``, priced as of ``on``.

    Raises:
        UnpricedModelError: ``model`` has no storage row.
    """
    return max(tokens, 0) / 1_000_000 * _cache_storage_rate(model, on=on) * ttl_seconds / 3600


@dataclass(frozen=True)
class SharedPrefix:
    """A system prompt that is the same for every call on one paper (lever A3).

    ``text`` is what is sent as the system prompt and what the reply cache key is
    built from; it is ``instructions`` followed by ``paper``. A Gemini call sends
    ``text`` as the system instruction, or, with ``cache="explicit"`` on a 3.x
    model, as an explicit cache it creates once per (model, ``version``, text).
    A ``claude-`` call sends ``instructions`` as the system prompt and ``paper``
    as the adapter's ``cache_prefix``.
    """

    instructions: str
    paper: str
    text: str
    cache: Literal["implicit", "explicit"]
    version: str

    def __post_init__(self) -> None:
        """Refuse a ``text`` that is not ``instructions`` followed by ``paper``."""
        if not (self.text.startswith(self.instructions) and self.text.endswith(self.paper)):
            raise ValueError("SharedPrefix.text must be instructions followed by paper")


def _mark_last_record_unparsed() -> None:
    """Flip `parse_ok` off on the record this thread appended last."""
    last: CallRecord | None = getattr(_thread_state, "last_record", None)
    if last is None:
        return
    with _SPEND_LOCK:
        for i in range(len(_process_call_records) - 1, -1, -1):
            if _process_call_records[i] is last:
                _process_call_records[i] = replace(last, parse_ok=False)
                _thread_state.last_record = _process_call_records[i]
                return


@contextlib.contextmanager
def _call_labelled(attempt: _Attempt | None, question_id: str | None) -> Iterator[None]:
    """Scope the `attempt`/`question_id` labels `_record_spend` stamps on records."""
    token = _call_labels.set((attempt, question_id))
    try:
        yield
    finally:
        _call_labels.reset(token)


def _provider_for(model: str) -> str:
    return "anthropic" if is_anthropic_model(model) else "gemini"


def fallback_pricing_status(
    settings: Settings,
    configured_models: dict[str, str],
    *,
    today: Callable[[], date] | None = None,
) -> tuple[bool, str]:
    """Advisory status for `lemely doctor` (US-034).

    Names any task tag whose configured model would resolve, via
    `_resolve_pricing`, through the unrecognised-model fallback (silently
    billed at the `gemini-2.5-flash` rate) rather than a user override, an
    exact row, or a promo-dated row. Silent fallback is what let a stale or
    unpriced model understate the `total_usd_ceiling` ledger unnoticed — this
    makes that visible instead.

    `configured_models` maps task tag -> resolved model name, exactly as
    `lemely doctor`'s `gemini_model_table` check already builds it via
    `settings.gemini.model_for(tag)` for each task tag; this function has no
    opinion of its own about which task tags exist.

    Currently a no-op guard: none of the three models this repo ships
    configured today (`gemini-3.8-flash`, `gemini-3.5-flash-lite`,
    `gemini-2.5-flash`) resolves through the fallback. It starts earning the
    moment someone configures a model this table does not recognise —
    exactly the scenario that made a wrong ledger possible in the first
    place. Advisory, never fatal (see `advisory_checks` in
    `lemely.app.cli.doctor_cmd`).
    """
    user_pricing = settings.gemini.pricing
    pricing_table = _dated_pricing_table((today or _today)())
    hits = sorted(
        f"{tag}={model}"
        for tag, model in configured_models.items()
        if model not in user_pricing
        and not price_overrides.has_override(model)
        and not any(key in model for key in pricing_table)
        and claude_row(model) is None
    )
    if hits:
        return (
            False,
            "these configured models resolve via the unrecognised-model pricing "
            "fallback (silently billed at the gemini-2.5-flash rate rather than "
            "their real rate): " + ", ".join(hits),
        )
    return (True, "all configured models resolve to an exact, overridden, or promo-dated row")


def _resolve_refs(
    schema: Any,
    defs: dict[str, Any],
    _resolving: frozenset[str] = frozenset(),
    *,
    drop_keys: frozenset[str] = frozenset(),
) -> Any:
    if isinstance(schema, dict):
        if "$ref" in schema:
            name = schema["$ref"].split("/")[-1]
            if name in _resolving:
                # Circular reference — Gemini can't handle recursive schemas;
                # emit a generic object to break the cycle.
                return {"type": "object"}
            return _resolve_refs(defs[name], defs, _resolving | {name}, drop_keys=drop_keys)
        return {
            k: _resolve_refs(v, defs, _resolving, drop_keys=drop_keys)
            for k, v in schema.items()
            if k not in _GEMINI_UNSUPPORTED_KEYS and k not in drop_keys
        }
    if isinstance(schema, list):
        return [_resolve_refs(i, defs, _resolving, drop_keys=drop_keys) for i in schema]
    return schema


def _strip_schema(schema: Any, *, is_3x: bool = False) -> Any:
    """Resolve ``$ref``s and drop keys Gemini's structured-output rejects.

    ``is_3x`` additionally drops ``pattern`` (F1): 3.x models reject the
    JSON-Schema ``pattern`` keyword outright, unlike 2.5.
    """
    defs = schema.get("$defs", {}) if isinstance(schema, dict) else {}
    drop_keys = _GEMINI_3X_UNSUPPORTED_KEYS if is_3x else frozenset()
    return _resolve_refs(schema, defs, drop_keys=frozenset(drop_keys))


class _DefaultLedger:
    """Sentinel: build the file ledger under ``paths.output_dir`` (CLI, Gradio, eval)."""


#: Default for :paramref:`GeminiClient.ledger` — build the persistent file
#: ledger at ``settings.paths.output_dir / "gemini_spend.json"``, exactly as
#: today (CLI, Gradio, eval and scripts are untouched by DS3). Pass an
#: explicit ``ledger=None`` to run with no ceiling check, no ledger file and
#: no budget events (the web process; spec DS3).
DEFAULT_LEDGER = _DefaultLedger()


class ImageUploads:
    """Lazy, shared, bounded-parallel Files API uploads for one paper's pages.

    Spec 2026-09-26 §7. Built by :meth:`GeminiClient.image_uploads`; passed
    to every whole-paper :meth:`GeminiClient.generate_structured` call for
    the paper (the extraction and the optional second read) so each page is
    uploaded once. :meth:`ensure` uploads on its first call only -- and
    `generate_structured` calls it only after its cache check misses and the
    cost ceiling passes, so a cache hit uploads nothing. :meth:`delete`
    removes every uploaded file, best effort; ``__exit__`` calls it on the
    success and the failure path alike. The 48 h server-side expiry is the
    backstop for a delete that fails.
    """

    def __init__(
        self,
        client: GeminiClient,
        images: list[bytes],
        *,
        concurrency: int,
        mime_type: str = "image/png",
    ) -> None:
        self._client = client
        self._images = images
        self._concurrency = max(1, concurrency)
        self._mime_type = mime_type
        self._lock = threading.Lock()
        self.files: list[Any] | None = None
        # Fix round 1, Important 1: every raw file handle `raw.files.upload`
        # returns, recorded the instant that call succeeds -- independently
        # of whether it later reaches ACTIVE or `ensure()` fails on some
        # OTHER page. `delete()` drains this, not `self.files`, so a page
        # that uploaded but never reached ACTIVE (or a sibling page that
        # failed) is still cleaned up.
        self._uploaded: dict[int, Any] = {}
        self._uploaded_lock = threading.Lock()
        self._claude: ClaudeImageUploads | None = None
        self._claude_lock = threading.Lock()
        # Set by the first page to fail, inside the SAME worker thread that
        # is about to move on to the next queued page (deterministic for
        # `concurrency=1`; best effort above it) -- so a page queued behind
        # an already-failed one is never even attempted.
        self._stop_event = threading.Event()
        # Fix round 3, Minor 2: the FIRST real exception any page raised,
        # set (under `_error_lock`, and always before `_stop_event`) by
        # whichever `_upload_one` call gets there first. Every later
        # "skipped" page re-raises THIS, not a generic placeholder message
        # -- and a second `ensure()` call after a failed first one
        # re-raises it too, instead of resubmitting every page only to
        # have each one immediately report "skipped" with no real cause.
        self._first_error: BaseException | None = None
        self._error_lock = threading.Lock()
        self._log = structlog.get_logger().bind(component="gemini_client", tool="files_api")

    def matches(self, image_parts: list[bytes]) -> bool:
        """Whether ``image_parts`` is the exact page sequence this uploads."""
        return list(image_parts) == self._images

    def __enter__(self) -> ImageUploads:
        """Context-manager entry: no-op, returns ``self``."""
        return self

    def __exit__(self, *_: object) -> None:
        """Context-manager exit: :meth:`delete` on success and on failure alike."""
        self.delete()

    def ensure(self) -> list[Any]:
        """Upload every image once, in page order; idempotent and thread-safe.

        Fix round 1, Important 1: a page's result is recorded as its future
        completes, not via a plain ``[f.result() for f in futures]`` (which
        raises -- and abandons every already-uploaded page -- on the FIRST
        failure). On the first failure, every future not yet started is
        cancelled; futures already running still finish (so they, too, are
        recorded) but nothing new begins.

        Fix round 3, Minor 2: the exception raised at the end is always
        `self._first_error` (never a per-call local variable) -- at
        `concurrency` above 1, `as_completed` can yield a sibling's generic
        "skipped" exception before the real failure that caused it, and a
        SECOND `ensure()` call after a failed first one hits `_stop_event`
        on every page without attempting any of them; either way, the
        exception actually raised must be the ONE real cause, not
        whichever exception object happened to surface first.
        """
        with self._lock:
            if self.files is not None:
                return self.files
            with self._error_lock:
                first = self._first_error
            if first is not None:
                # Fix round 5, Minor 2: a SECOND `ensure()` call re-raises
                # the stored error -- `raise` mutates `__traceback__`/
                # `__context__` on whatever it raises, so re-raising the
                # SAME stored instance here would corrupt what the FIRST
                # (failing) call's own raise, below, recorded on it. A
                # fresh exception chained `from` the original keeps that
                # original untouched.
                raise ExternalServiceError(str(first)) from first
            if not self._images:
                self.files = []
                return self.files
            # Final review M2: `GeminiClient._client` creates the SDK client
            # lazily and without a lock. Touch it here, on the calling
            # thread, so the workers below share one client instead of up
            # to `workers` of them racing to build their own.
            _ = self._client._client
            workers = min(self._concurrency, len(self._images))
            results: dict[int, Any] = {}
            cancelled = False
            pool = ThreadPoolExecutor(max_workers=workers)
            try:
                future_to_index = {
                    pool.submit(
                        contextvars.copy_context().run, self._upload_one, index, data
                    ): index
                    for index, data in enumerate(self._images)
                }
                for future in as_completed(future_to_index):
                    index = future_to_index[future]
                    try:
                        results[index] = future.result()
                    except BaseException:
                        if not cancelled:
                            cancelled = True
                            for pending in future_to_index:
                                pending.cancel()
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
            with self._error_lock:
                if self._first_error is not None:
                    # This is the FIRST raise of this instance out of a
                    # public method (fix round 5, Minor 2) -- unlike the
                    # guard above and `_upload_one`'s below, there is no
                    # earlier raise of it to protect, so it is raised as
                    # is, keeping its own original traceback.
                    raise self._first_error
            self.files = [results[i] for i in sorted(results)]
            return self.files

    def _upload_one(self, index: int, data: bytes) -> Any:
        if self._stop_event.is_set():
            with self._error_lock:
                first = self._first_error
            if first is not None:
                # Fix round 5, Minor 2: a sibling worker's raise, from
                # ANOTHER thread -- same reasoning as `ensure()`'s guard
                # above, a fresh exception `from` the original rather than
                # re-raising the stored instance itself.
                raise ExternalServiceError(str(first)) from first
            # `_first_error` is always set BEFORE `_stop_event` (see
            # `_record_first_error`), so no other thread can observe the
            # event set with `_first_error` still `None` -- this is an
            # unreachable defensive fallback, not a real path.
            raise ExternalServiceError(  # pragma: no cover
                f"Files API upload for page {index} skipped: an earlier page failed"
            )
        try:
            return self._upload_and_wait(index, data)
        except BaseException as exc:
            self._record_first_error(exc)
            raise

    def _record_first_error(self, exc: BaseException) -> None:
        """Keep only the FIRST real exception.

        Every later one is discarded (its page still failed, but this is
        the cause the caller sees).
        """
        with self._error_lock:
            if self._first_error is None:
                self._first_error = exc
        self._stop_event.set()

    def _upload_and_wait(self, index: int, data: bytes) -> Any:
        uploaded = self._upload_with_retry(index, data)
        with self._uploaded_lock:
            self._uploaded[index] = uploaded
        return self._wait_until_active(uploaded)

    def _upload_with_retry(self, index: int, data: bytes) -> Any:
        """Create the Files API entry, retrying transient failures."""
        raw = self._client._client
        try:
            for attempt in self._client._retry_policy(self._log, task_tag="upload", model="files"):
                with attempt:
                    try:
                        return raw.files.upload(
                            file=io.BytesIO(data),
                            config={"mime_type": self._mime_type, "display_name": f"page-{index}"},
                        )
                    except Exception as exc:
                        if _is_transient(exc):
                            raise _TransientError(str(exc)) from exc
                        raise ExternalServiceError(str(exc)) from exc
        except _TransientError as exc:
            raise ExternalServiceError(str(exc)) from exc
        raise ExternalServiceError("Unreachable")  # pragma: no cover

    def _wait_until_active(self, uploaded: Any) -> Any:
        """Images come back ACTIVE at once; the poll is a guard, not the path.

        Fix round 1, Minor 1: polls on anything that is not ACTIVE or FAILED
        (not only PROCESSING), so an unrecognised/STATE_UNSPECIFIED state is
        poll-worthy too, bounded by the same timeout.
        """
        deadline = time.monotonic() + _UPLOAD_ACTIVE_TIMEOUT_SECONDS
        current = uploaded
        while _file_state_name(current.state) not in ("ACTIVE", "FAILED"):
            if time.monotonic() >= deadline:
                raise ExternalServiceError(
                    f"Files API upload {current.name} still {_file_state_name(current.state)} "
                    f"after {_UPLOAD_ACTIVE_TIMEOUT_SECONDS:.0f}s"
                )
            time.sleep(_UPLOAD_ACTIVE_POLL_SECONDS)
            current = self._poll_state(current.name)
        if _file_state_name(current.state) == "FAILED":
            raise ExternalServiceError(f"Files API upload {current.name} FAILED")
        return current

    def _poll_state(self, name: str) -> Any:
        """`files.get`, classified and retried exactly like an upload call.

        Fix round 1, Important 2: it previously escaped raw, so a transient
        503 during the ACTIVE poll surfaced as an unclassified SDK
        exception instead of being retried.
        """
        raw = self._client._client
        try:
            for attempt in self._client._retry_policy(self._log, task_tag="upload", model="files"):
                with attempt:
                    try:
                        return raw.files.get(name=name)
                    except Exception as exc:
                        if _is_transient(exc):
                            raise _TransientError(str(exc)) from exc
                        raise ExternalServiceError(str(exc)) from exc
        except _TransientError as exc:
            raise ExternalServiceError(str(exc)) from exc
        raise ExternalServiceError("Unreachable")  # pragma: no cover

    def for_claude(self, client: GeminiClient) -> ClaudeImageUploads:
        """The same pages for the Claude Files API; made once, deleted with this object."""
        with self._claude_lock:
            if self._claude is None:
                from lemely.io.llm.claude_uploads import ClaudeImageUploads

                g = client._settings.gemini
                self._claude = ClaudeImageUploads(
                    lambda: client._anthropic.raw,
                    self._images,
                    # Fitted once for every call of the job, so under the ceiling with the
                    # text the job's calls add (flow C1), not under the image budget alone.
                    token_budget=min(
                        g.claude_image_token_budget,
                        token_budget.job_image_budget(
                            g.claude_request_token_ceiling, images=len(self._images)
                        ),
                    ),
                    floor_px=g.claude_image_floor_px,
                    enhance=g.claude_image_enhance is True,
                    concurrency=self._concurrency,
                    max_edge=g.claude_image_max_px,
                )
            return self._claude

    def delete(self) -> None:
        """Best effort: a delete that fails is logged and never fails the paper.

        Drains :attr:`_uploaded` (every page that was actually created on
        Google's side), not :attr:`files` (only set on a fully successful
        :meth:`ensure`) -- see Fix round 1, Important 1.

        Fix round 3, Minor 1: takes `_lock` FIRST, the same lock
        :meth:`ensure` holds for its ENTIRE upload pass -- so a `delete()`
        racing an in-flight `ensure()` call (from another thread) blocks
        until that pass finishes (successfully or not) before draining
        `_uploaded`, rather than snapshotting whatever had been recorded so
        far and missing every page `ensure()` still went on to upload.
        Lock order is always `_lock` -> `_uploaded_lock`, the same order a
        worker thread never needs to invert (a worker only ever takes
        `_uploaded_lock` on its own, briefly, in `_upload_and_wait`).
        """
        with self._claude_lock:
            claude, self._claude = self._claude, None
        if claude is not None:
            claude.delete()
        with self._lock:
            with self._uploaded_lock:
                uploaded_files, self._uploaded = list(self._uploaded.values()), {}
            self.files = None
        if not uploaded_files:
            return
        raw = self._client._client

        def _delete_one(uploaded: Any) -> None:
            try:
                raw.files.delete(name=uploaded.name)
            except Exception as exc:
                self._log.warning("gemini_file_delete_failed", name=uploaded.name, error=str(exc))

        with ThreadPoolExecutor(max_workers=min(self._concurrency, len(uploaded_files))) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, _delete_one, f) for f in uploaded_files
            ]
            for future in futures:
                future.result()


def _raw_log_fields(log_raw: bool, exc: Exception, raw_text: str) -> dict[str, str]:
    """Debug-log fields for a failed validation; empty when the reply must not be logged."""
    if not log_raw:
        return {}
    return {
        "validation_error": str(exc)[:500],
        "raw_response": raw_text[:2000] + ("…" if len(raw_text) > 2000 else ""),
    }


def _validation_error_text(log_raw: bool, exc: Exception) -> str:
    """The error text sent back in the correction prompt; no quoted input when ``log_raw`` is off."""
    if log_raw or not isinstance(exc, ValidationError):
        return str(exc) if log_raw else "the reply was not valid JSON for the schema"
    return "; ".join(
        f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in exc.errors()
    )


class GeminiClient:
    def __init__(
        self,
        settings: Settings,
        *,
        _genai_client: Any = None,
        _anthropic_client: Any = None,
        default_cache_mode: Literal["read_write", "bypass", "refresh"] = "read_write",
        ledger: CostLedger | _DefaultLedger | None = DEFAULT_LEDGER,
    ) -> None:
        self._settings = settings
        self._raw_client: Any = _genai_client
        #: The Anthropic SDK client for ``claude-`` models; built lazily from
        #: ``settings.anthropic_api_key`` unless a test injects one.
        self._raw_anthropic_client: Any = _anthropic_client
        self._anthropic_adapter: AnthropicAdapter | None = None
        #: USD and tokens promised to requests that are in flight and not yet recorded
        #: (:meth:`_reserved_spend`); read and written under ``_SPEND_LOCK``.
        self._inflight_usd = 0.0
        self._inflight_tokens = 0
        #: The provider's ``Retry-After``, held until its end for every thread of this client and
        #: the model that was refused (:meth:`_retry_policy`).
        self._pause = SharedPause()
        self._ledger: CostLedger | None = (
            CostLedger(settings.paths.output_dir / "gemini_spend.json")
            if isinstance(ledger, _DefaultLedger)
            else ledger
        )
        #: Single source of truth for this client's cache behaviour when a
        #: call site does not pass an explicit ``cache_mode`` (spec §3.3):
        #: ``_build_run_manifest`` reads this attribute rather than assuming
        #: the ``"read_write"`` literal (#73).
        #:
        #: Explicitly annotated, not left to inference: pyright widens an
        #: un-annotated ``self.attr = param`` assignment to ``str`` even when
        #: ``param`` is already typed ``Literal[...]`` (confirmed by isolated
        #: repro), which is what let ``cache_mode = self.default_cache_mode``
        #: below (:meth:`generate_structured`, :meth:`generate_with_code_execution`)
        #: silently widen back to ``str`` under pyright while mypy stayed
        #: precise. An explicit annotation pins the attribute's type instead
        #: of leaving it to that widening.
        self.default_cache_mode: Literal["read_write", "bypass", "refresh"] = default_cache_mode
        #: Explicit prefix caches this client made (lever A3), keyed by
        #: (model, prompt version, sha256 of the prefix): the cache name and its
        #: expiry on the monotonic clock, or None when creation failed and the
        #: prefix is sent as a plain system instruction for the rest of the run.
        self._prefix_caches: dict[tuple[str, str, str], tuple[str, float] | None] = {}
        self._prefix_cache_lock = threading.Lock()
        self._gemini_provider = GeminiProvider(self)
        self._claude_provider: ClaudeProvider | None = None

    def _effective_cache_mode(
        self, cache_mode: Literal["read_write", "bypass", "refresh"] | None, task_tag: str | None
    ) -> Literal["read_write", "bypass", "refresh"]:
        """Resolve a call's cache mode.

        Order: explicit call-site mode, else the per-task-tag override in
        ``settings.gemini.cache_mode_for``, else :attr:`default_cache_mode`.
        The tag override lets a screen of a correction-only lever replay
        extraction and binding from the frozen-upstream cache while correction
        calls go live. Unvalidated values pass through so the callers' own
        ``cache_mode`` check still rejects them.
        """
        if cache_mode is not None:
            return cache_mode
        if task_tag is not None:
            override = self._settings.gemini.cache_mode_for.get(task_tag)
            if override is not None:
                return override
        return self.default_cache_mode

    @property
    def _client(self) -> Any:
        if self._raw_client is None:
            from google import genai

            api_key = (
                self._settings.gemini_api_key.get_secret_value()
                if self._settings.gemini_api_key
                else None
            )
            self._raw_client = genai.Client(api_key=api_key)
        return self._raw_client

    @property
    def _anthropic(self) -> AnthropicAdapter:
        """The adapter every ``claude-`` call goes through (see :mod:`lemely.io.providers`)."""
        if self._anthropic_adapter is None:
            from lemely.io.providers.anthropic_adapter import AnthropicAdapter

            if self._raw_anthropic_client is not None:
                self._anthropic_adapter = AnthropicAdapter(self._raw_anthropic_client)
            else:
                key = self._settings.anthropic_api_key
                if key is None:
                    raise ExternalServiceError(
                        "No Anthropic API key configured (ANTHROPIC_API_KEY); "
                        "cannot call a claude- model."
                    )
                self._anthropic_adapter = AnthropicAdapter.from_api_key(
                    key.get_secret_value(), self._settings.anthropic_base_url
                )
        return self._anthropic_adapter

    def start_new_run(self) -> None:
        """Reset the token/USD counters at the start of a new logical RUN.

        A *run*, not a sweep. ``per_run_token_ceiling`` budgets one whole run —
        every sweep it drives — and that is the point of it: it is the guard
        that stops a runaway multi-sweep script from spending the §10 budget.
        Resetting between sweeps would mean a script doing 100 sweeps never
        trips a ceiling sized for one, which is not a fix but the removal of
        the guard. See :func:`reset_process_counters`.

        A multi-sweep run must therefore NOT call this between its sweeps. It
        exists for a long-lived process that genuinely starts a second,
        independent run — and for tests.
        """
        reset_process_counters()

    def _resolved_gen_params(self, task_tag: str | None, model: str) -> dict[str, Any]:
        """Resolve the generation parameters that affect output determinism.

        Single source of truth for both the actual API call config
        (:meth:`_call_once`) and the cache-key fingerprint (:meth:`_cache_key`) —
        keeping them in sync is what makes the fingerprint meaningful.

        F1: the two API lines are disjoint knobs. A 3.x ``model`` resolves
        ``thinking_level`` (from ``thinking_level_for``, "low" if the task tag
        has no entry, "minimal" demoted to "low" off the two models that
        support it) and leaves temperature/top_p/seed/thinking_budget at their
        inert defaults — 3.x removes those parameters outright, so reading
        ``temperature_for`` here would make a config knob that has no effect
        on the actual call still perturb the cache key. A 2.5-and-earlier
        ``model`` keeps the original temperature/top_p/seed/thinking_budget
        substrate and never reads ``thinking_level_for``.
        """
        g = self._settings.gemini
        key = task_tag or ""
        if is_anthropic_model(model):
            # A claude- model takes one knob, Anthropic's effort: claude_effort_for
            # (tag:kind, then tag), else thinking_level_for ("minimal" maps to "low").
            from lemely.io.providers.anthropic_adapter import resolve_effort

            return {
                "thinking_budget": None,
                "temperature": None,
                "top_p": None,
                "seed": None,
                "thinking_level": resolve_effort(
                    g.claude_effort_for, g.thinking_level_for, key, _call_leaf_kind.get()
                ),
            }
        if _is_3x(model):
            requested_level = g.thinking_level_for.get(key, "low")
            return {
                "thinking_budget": None,
                "temperature": None,
                "top_p": None,
                "seed": None,
                "thinking_level": _resolve_thinking_level(model, requested_level),
            }
        return {
            "thinking_budget": g.thinking_budget_for.get(key, 0),
            "temperature": g.temperature_for.get(key, g.temperature),
            "top_p": g.top_p_for.get(key, g.top_p),
            "seed": g.seed_for.get(key, g.seed),
            "thinking_level": None,
        }

    def resolved_thinking(
        self, task_tag: str, model: str, leaf_kind: str | None = None
    ) -> int | str:
        """The ONE thinking knob that actually affects ``model``'s output for ``task_tag``.

        F1 review MUST-FIX 2 (2026-09-17): this is the single source of truth
        for "how hard is this call thinking", used both to build the actual
        API request (:meth:`_call_once`, via :meth:`_resolved_gen_params`) and
        by callers outside this class — ``AICorrector.mark_question``'s
        Step-1/Step-2 escalation gates — that need to compare "would this call
        actually differ from the previous one" without re-deriving the
        defaults themselves. Before this existed, ``correction_ai.py`` had its
        own copy of this resolution with its own (different) defaults for a
        missing ``thinking_level_for`` tag, which silently disagreed with the
        actual resolved value here: a partial TOML override
        (``thinking_level_for = {"correction": "low"}``, which REPLACES the
        default dict rather than merging into it) demonstrated the drift by
        making a Step-1 retry run at a different level than the gate that
        decided to fire it believed it would.

        Returns the resolved ``thinking_level`` (a string, already demoted by
        the "minimal" fallback rule) on a 3.x model, or the resolved
        ``thinking_budget`` (an int) on a 2.5-and-earlier model — exactly the
        two disjoint substrates :meth:`_resolved_gen_params` already computes.
        """
        # ``leaf_kind`` picks the claude_effort_for["tag:kind"] entry, as the real call
        # does inside generate_structured; without it a gate sees the tag-only effort.
        token = _call_leaf_kind.set(leaf_kind)
        try:
            params = self._resolved_gen_params(task_tag, model)
        finally:
            _call_leaf_kind.reset(token)
        if _is_3x(model) or is_anthropic_model(model):
            return cast(str, params["thinking_level"])
        return cast(int, params["thinking_budget"])

    def _output_cap(self, task_tag: str | None) -> tuple[int, bool]:
        """The Gemini output-token cap for ``task_tag`` and whether a per-tag cap set it.

        ``max_output_tokens`` counts thinking tokens too (Gemini thinking docs,
        https://ai.google.dev/gemini-api/docs/thinking: "sets the maximum number of
        tokens a response can generate, including thought tokens"), so a per-tag
        cap bounds reasoning as well as the reply.
        """
        override = self._settings.gemini.max_output_tokens_for.get(task_tag or "")
        if override is None:
            return _MAX_OUTPUT_TOKENS, False
        return override, True

    def _params_fingerprint(
        self,
        model: str,
        task_tag: str | None,
        response_schema: type[BaseModel] | None = None,
        *,
        media_resolution: str | None = None,
        tool: str | None = None,
        n_images: int = 0,
    ) -> str:
        """Hash every input that can change the model's output.

        Includes the response schema and ``max_output_tokens`` per spec §3.3.
        The schema matters for correctness, not just completeness: the cache key
        is ``model:prompt_hash:files_hash:params_fingerprint`` and ``prompt_hash``
        covers only the system/user prompts, so without the schema here two calls
        with identical prompts but different response schemas collide and the
        second silently receives the first one's differently-shaped reply.

        F1: also folds in the API line (``2x``/``3x``) and ``thinking_level``.
        Because ``_resolved_gen_params`` zeroes out the knobs each line does not
        use, a temperature/top_p/seed change is inert (and therefore leaves this
        fingerprint unchanged) on a 3.x model, and a ``thinking_level_for``
        change is inert on a 2.5 model — exactly the two directions F1's
        acceptance test (4) checks.

        I1: ``media_resolution`` folds in too. It is a per-call knob (the
        image-part resolution passed to :meth:`generate_structured`, not a
        ``settings.gemini`` field), so it is not covered by
        ``_resolved_gen_params`` — it must still change this fingerprint, or
        a per-page-image extraction call (``media_resolution="medium"``)
        would collide in the on-disk cache with a pre-I1 call that set no
        media resolution at all, silently serving a stale cached reply.

        N3: ``tool`` folds in too, but *only when set* — ``"code_execution"``
        for :meth:`generate_with_code_execution`, and nothing at all
        appended for every plain :meth:`generate_structured` call
        (``tool=None``). Per docs/plans/ai-improvements-plan.md:615 ("cache
        key includes tool flag"), a code-execution call and a plain call
        sharing the same prompt and model must never share a cache entry:
        the two ask Gemini to do different things (verify an answer by
        running code vs. just answer), so a cache hit across them would
        silently serve one call's reply for the other's request — in the
        dangerous direction, a verification that never actually ran being
        satisfied by a cached plain reply. The conditional form matters
        just as much as the fold-in itself: appending an unconditional
        ``|none`` segment for every plain call (the shape this method
        shipped with) would move EVERY plain call's fingerprint, not just
        separate the two tool states, silently orphaning the entire
        on-disk cache the moment it ran against a populated one.
        """
        params = self._resolved_gen_params(task_tag, model)
        schema_hash = ""
        if response_schema is not None:
            schema_json = json.dumps(response_schema.model_json_schema(), sort_keys=True)
            schema_hash = hashlib.sha256(schema_json.encode()).hexdigest()[:12]
        api_line = "3x" if _is_3x(model) else "2x"
        # The Gemini cap below is Gemini's; a claude- model carries its own cap in
        # the provider segment at the end.
        output_cap = (
            _MAX_OUTPUT_TOKENS if is_anthropic_model(model) else self._output_cap(task_tag)[0]
        )
        raw = (
            f"{model}|{api_line}|{params['temperature']}|{params['top_p']}"
            f"|{params['seed']}|{params['thinking_budget']}|{params['thinking_level']}"
            f"|{output_cap}"
            f"|{schema_hash}|{media_resolution or 'none'}"
        )
        # N3 review MUST-FIX 1: `tool` folds in ONLY when set, not as a
        # `|none` segment appended unconditionally. Every plain
        # generate_structured call has tool=None, so an unconditional
        # append moved EVERY plain call's fingerprint the moment this
        # method shipped, orphaning the entire on-disk cache — not just
        # separating code-execution calls from plain ones, which is all
        # N3 (plan:615) actually requires.
        if tool is not None:
            raw += f"|{tool}"
        # The provider component, appended only for claude- models for the
        # same reason as `tool` above: every Gemini key stays byte-identical.
        # It carries the call's reply cap, the image-fit version, budget and floor.
        if is_anthropic_model(model):
            raw += provider_fingerprint(
                model,
                max_output_tokens=self._claude_output_cap(task_tag),
                image_token_budget=self._settings.gemini.claude_image_token_budget,
                image_floor_px=self._settings.gemini.claude_image_floor_px,
                image_enhance=self._settings.gemini.claude_image_enhance is True,
                image_max_px=self._settings.gemini.claude_image_max_px,
                request_ceiling=self._settings.gemini.claude_request_token_ceiling,
                response_schema=response_schema,
                image_count=n_images,
                box_convention=_call_box_convention.get(),
            )
        return hashlib.sha256(raw.encode()).hexdigest()[:12]

    def check_reachable(self) -> None:
        """Verify the Gemini API is reachable with the configured credentials.

        Performs a lightweight ``models.list()`` request (no content generation,
        so no token/USD cost) and forces it to execute. Used by ``lemely doctor``
        to report real reachability rather than a stub.

        Raises:
            ExternalServiceError: no key is configured, the key is rejected, or
                the API/network is unreachable.
        """
        if self._settings.gemini_api_key is None:
            raise ExternalServiceError("No Gemini API key configured; cannot reach the API.")
        try:
            # models.list() returns a lazy pager; consume one item to force the
            # HTTP round-trip that actually validates auth + connectivity.
            next(iter(self._client.models.list()), None)
        except Exception as exc:
            raise ExternalServiceError(f"Gemini API not reachable: {exc}") from exc

    def _cache_key(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        prompt_version: str,
        file_paths: list[Path] | None,
        extra_key: str,
        params_fingerprint: str,
        image_parts: list[bytes] | None = None,
        documents: Sequence[DocumentInput] | None = None,
    ) -> str:
        prompt_hash = hashlib.sha256(
            (system_prompt + user_prompt + prompt_version + extra_key).encode()
        ).hexdigest()[:12]
        # I1: image_parts (in-memory rasterised page PNGs) take precedence
        # over file_paths for hashing — the two are mutually exclusive at the
        # call site, and hashing the actual bytes sent (rather than reading
        # back off disk, which image_parts has no path for) is what keeps
        # `files_hash` meaning "the files_hash of what was actually sent".
        if image_parts:
            h = hashlib.sha256()
            for data in image_parts:
                # Length-prefixed so [b"ab"] and [b"a", b"b"] cannot hash
                # identically (I1 review nit: unreachable with real
                # self-delimiting PNGs today, but a one-line guard against a
                # future non-PNG image_parts caller costs nothing here).
                h.update(len(data).to_bytes(8, "big"))
                h.update(data)
            files_hash = h.hexdigest()[:12]
        elif file_paths:
            h = hashlib.sha256()
            for fp in sorted(file_paths):
                h.update(fp.read_bytes())
            files_hash = h.hexdigest()[:12]
        elif documents:
            # One document hashes exactly as today's one-file `file_paths` does, so a
            # caller moved from file_paths to documents keeps its cache keys.
            h = hashlib.sha256()
            for doc in documents:
                h.update(doc.data)
            files_hash = h.hexdigest()[:12]
        else:
            files_hash = "none"
        # M0.2 / #26: params_fingerprint (temperature/top_p/seed/thinking_budget)
        # folded in so two calls with identical generation params hit the cache
        # and two with differing params (a real A/B) do not silently collide.
        combined = f"{model}:{prompt_hash}:{files_hash}:{params_fingerprint}"
        return hashlib.sha256(combined.encode()).hexdigest()[:16]

    def _cache_path(self, key: str) -> Path:
        d = self._settings.paths.cache_dir / "gemini"
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{key}.json"

    def _require_price(self, model: str) -> None:
        """Fail closed: a claude- model with no price row is never called (spec §6)."""
        if is_anthropic_model(model):
            price_row(model, self._settings, on=_today())

    def _project_spend(self, model: str, req: LLMRequest) -> tuple[float, int]:
        """The most one request can cost, in USD and tokens, worked out from what it sends.

        Input is estimated at 3 characters a token (2,000 tokens a page or document) and priced
        as a 1-hour cache write, the dearest way input is billed; output is the request's own
        output cap, which the provider enforces. A model with no price projects 0 USD (the call
        is refused earlier by :meth:`_require_price`).
        """
        pages = len(req.images) + len(req.documents)
        chars = len(req.system) + len(req.prompt) + len(req.cache_prefix or "")
        in_tokens = chars // 3 + 1 + 2_000 * pages
        try:
            usd = price_call(
                model,
                self._settings,
                input_tokens=in_tokens,
                cached_tokens=0,
                output_tokens=req.max_output_tokens,
                on=_today(),
                cache_write_1h_tokens=in_tokens,
            )
        except (ConfigError, ExternalServiceError):
            usd = 0.0
        return usd, in_tokens + req.max_output_tokens

    @contextlib.contextmanager
    def _reserved_spend(self, model: str, req: LLMRequest) -> Iterator[None]:
        """Hold one request's projected cost against the run's ceilings while it is in flight.

        :meth:`_check_cost_ceiling` only sees spend already recorded, so with several requests
        in flight (parallel marking) each would pass it and all would be paid. Here a request
        first promises its projected cost (:meth:`_project_spend`). When recorded spend, the
        promises of the requests in flight and this one would pass a ceiling, no new request
        starts and :class:`CostCeilingError` (a stop for the whole run) is raised; requests
        already in flight finish. The promise is dropped when the block ends, after the spend
        was recorded, so a request is never not counted; for the moment between the two it is
        counted twice, which can only refuse a request early, never let one through.

        The ceilings it guards exist only where there is a cost ledger or a per-run token
        ceiling (the CLI and the eval harness). A client without either, as the web app builds
        it, passes straight through; there the usage hold bounds a run's spend.
        """
        g = self._settings.gemini
        token_ceiling = g.per_run_token_ceiling
        usd_ceiling = g.total_usd_ceiling if self._ledger is not None else None
        if token_ceiling is None and usd_ceiling is None:
            yield
            return
        usd, tokens = self._project_spend(model, req)
        with _SPEND_LOCK:
            if token_ceiling is not None:
                promised_tokens = (
                    _process_input_tokens + _process_output_tokens + self._inflight_tokens + tokens
                )
                if promised_tokens > token_ceiling:
                    raise CostCeilingError(
                        f"Token ceiling ({token_ceiling}) would be exceeded: {promised_tokens} "
                        "tokens recorded or promised to requests in flight and this one."
                    )
            if usd_ceiling is not None and self._ledger is not None:
                promised_usd = self._ledger.total() + self._inflight_usd + usd
                if promised_usd > usd_ceiling:
                    raise CostCeilingError(
                        f"USD ceiling (${usd_ceiling:.4f}) would be exceeded: ${promised_usd:.4f} "
                        "recorded or promised to requests in flight and this one."
                    )
            self._inflight_usd += usd
            self._inflight_tokens += tokens
        try:
            yield
        finally:
            with _SPEND_LOCK:
                self._inflight_usd = max(0.0, self._inflight_usd - usd)
                self._inflight_tokens = max(0, self._inflight_tokens - tokens)

    def _check_cost_ceiling(self) -> None:
        g = self._settings.gemini
        if g.per_run_token_ceiling is not None:
            with _SPEND_LOCK:
                total = _process_input_tokens + _process_output_tokens
            if total >= g.per_run_token_ceiling:
                # CostCeilingError (not plain ExternalServiceError): a budget
                # stop is a signal for the whole run, not a per-call failure
                # a caller may legitimately absorb (I1 review round 2,
                # MUST-FIX 1).
                raise CostCeilingError(
                    f"Token ceiling ({g.per_run_token_ceiling}) exceeded; accumulated {total}."
                )
        if g.total_usd_ceiling is not None and self._ledger is not None:
            # US-035: not adding a second surfacing here on top of `doctor`'s
            # `gemini_cost_ledger` check (lemely/app/cli.py). `total()` ->
            # `_read()` already logs `cost_ledger_corrupt` on every call that
            # hits a corrupt file, including this one, so a corrupt ledger is
            # not silent at runtime either. Duplicating that as a second
            # runtime log/metric here would just be a second producer for a
            # condition `doctor` already reports on demand, for a dev-only
            # ledger that does not gate production billing (see
            # cost_ledger.py's ruling). If this ever needs to raise instead
            # of merely logging, that is the fail-closed option the product
            # owner explicitly rejected for this story.
            with _SPEND_LOCK:
                ledger_total = self._ledger.total()
            if ledger_total >= g.total_usd_ceiling:
                raise CostCeilingError(
                    f"USD ceiling (${g.total_usd_ceiling:.4f}) exceeded; persistent "
                    f"cumulative spend is ${ledger_total:.4f} (across all runs)."
                )

    def _active_model(self, model: str | None, task_tag: str | None) -> str:
        """The model a call runs on: explicit, else the task tag's, else the default."""
        g = self._settings.gemini
        if model is not None:
            return model
        if task_tag is not None:
            return g.model_for(task_tag)
        return g.model

    def model_for_tag(self, task_tag: str) -> str:
        """The model a call under ``task_tag`` runs on when it names none."""
        return self._active_model(None, task_tag)

    def _structured_cache_key(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        file_paths: list[Path] | None,
        documents: Sequence[DocumentInput] | None,
        image_parts: list[bytes] | None,
        media_resolution: str | None,
        response_schema: type[BaseModel],
        prompt_version: str,
        model: str | None,
        extra_cache_key: str,
        task_tag: str | None,
    ) -> tuple[str, str]:
        """The model a structured call resolves to, and the key its reply is cached under.

        The one computation for :meth:`generate_structured`, which reads and writes the
        entry, and :meth:`structured_cache_key`, which names it for a caller that may
        have to remove it: the two cannot name different entries for the same call.
        """
        active_model = self._active_model(model, task_tag)
        params_fingerprint = self._params_fingerprint(
            active_model,
            task_tag,
            response_schema,
            media_resolution=media_resolution,
            n_images=len(image_parts or ()),
        )
        cache_key = self._cache_key(
            active_model,
            system_prompt,
            user_prompt,
            prompt_version,
            file_paths,
            extra_cache_key,
            params_fingerprint,
            image_parts=image_parts,
            documents=documents,
        )
        return active_model, cache_key

    def structured_cache_key(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        file_paths: list[Path] | None = None,
        documents: Sequence[DocumentInput] | None = None,
        image_parts: list[bytes] | None = None,
        media_resolution: str | None = None,
        response_schema: type[BaseModel],
        prompt_version: str,
        model: str | None = None,
        extra_cache_key: str = "",
        task_tag: str | None = None,
        leaf_kind: str | None = None,
        box_convention: str | None = None,
    ) -> str:
        """The key the reply of the structured call these arguments make is cached under.

        Takes the arguments of :meth:`generate_structured` that decide the key. For a
        caller that may decide the reply must not be reused, perhaps when the pages it
        was made from are no longer at hand: it keeps this short string, not the
        images, and gives it to :meth:`forget_cached`.
        """
        token = _call_leaf_kind.set(leaf_kind)
        box_token = _call_box_convention.set(box_convention)
        try:
            _model, cache_key = self._structured_cache_key(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                file_paths=file_paths,
                documents=documents,
                image_parts=image_parts,
                media_resolution=media_resolution,
                response_schema=response_schema,
                prompt_version=prompt_version,
                model=model,
                extra_cache_key=extra_cache_key,
                task_tag=task_tag,
            )
        finally:
            _call_box_convention.reset(box_token)
            _call_leaf_kind.reset(token)
        return cache_key

    def forget_cached(self, cache_keys: Iterable[str]) -> int:
        """Remove the cached replies under these keys; return how many were there.

        The keys are :meth:`structured_cache_key`'s. The binding step does this for a
        paper it held, so that the next run on the same scan reads it afresh instead
        of replaying the same hold. A key with no entry (a bypassed call, or one that
        failed) is passed over.

        Only a client that writes the cache removes from it. When
        ``default_cache_mode`` is ``"bypass"`` nothing is removed and 0 is returned: a
        bypassing client leaves the shared cache as it found it, so a measurement run
        beside a baseline cannot delete the entries another run wrote. Under
        ``"read_write"`` and ``"refresh"`` the entries go. That means a scan that is
        held is read afresh on every ``read_write`` run, harness sweeps included, and
        is paid for each time; that is intended, because a held paper replayed from
        the cache is held for ever.

        ``GeminiSettings.cache_forget_enabled = False`` turns this into a no-op (0)
        for measurement runs, so every screen reads the same frozen upstream entries.
        """
        if not self._settings.gemini.cache_forget_enabled:
            return 0
        if self.default_cache_mode not in ("read_write", "refresh"):
            return 0
        forgotten = 0
        for cache_key in cache_keys:
            cache_path = self._cache_path(cache_key)
            if cache_path.exists():
                forgotten += 1
            cache_path.unlink(missing_ok=True)
        return forgotten

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        file_paths: list[Path] | None = None,
        documents: Sequence[DocumentInput] | None = None,
        image_parts: list[bytes] | None = None,
        media_resolution: str | None = None,
        image_uploads: ImageUploads | None = None,
        response_schema: type[_T],
        prompt_version: str,
        model: str | None = None,
        extra_cache_key: str = "",
        task_tag: str | None = None,
        cache_mode: Literal["read_write", "bypass", "refresh"] | None = None,
        attempt: _Attempt | None = None,
        question_id: str | None = None,
        shared_prefix: SharedPrefix | None = None,
        leaf_kind: str | None = None,
        box_convention: str | None = None,
        timeout_seconds: float | None = None,
        log_raw: bool = True,
    ) -> _T:
        """I1: send per-page images instead of uploading a whole file.

        See :meth:`_generate_structured` for the arguments. ``timeout_seconds`` bounds the
        entire call; each HTTP request and retry backoff uses the remaining budget.
        ``leaf_kind`` (B3) picks a
        ``claude_effort_for["tag:kind"]`` effort on a claude- model; Gemini ignores
        it. It reaches the cache key only through the effort it selects.
        ``box_convention`` is the version of the pixel-box contract the caller put in a
        Claude request's system prompt (``prompts.label_binding.with_claude_boxes``): the
        pages are labelled with their sizes, the reply's boxes are converted to the 0-1000
        convention, and the version joins the cache key. Only a ``claude-`` call passes it.
        """
        token = _call_leaf_kind.set(leaf_kind)
        box_token = _call_box_convention.set(box_convention)
        deadline_token = _call_deadline.set(
            None if timeout_seconds is None else time.monotonic() + timeout_seconds
        )
        try:
            _remaining_call_seconds()
            result = self._generate_structured(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                file_paths=file_paths,
                documents=documents,
                image_parts=image_parts,
                media_resolution=media_resolution,
                image_uploads=image_uploads,
                response_schema=response_schema,
                prompt_version=prompt_version,
                model=model,
                extra_cache_key=extra_cache_key,
                task_tag=task_tag,
                cache_mode=cache_mode,
                attempt=attempt,
                question_id=question_id,
                shared_prefix=shared_prefix,
                log_raw=log_raw,
            )
            _remaining_call_seconds()
            return result
        finally:
            _call_deadline.reset(deadline_token)
            _call_box_convention.reset(box_token)
            _call_leaf_kind.reset(token)

    def _generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        file_paths: list[Path] | None = None,
        documents: Sequence[DocumentInput] | None = None,
        image_parts: list[bytes] | None = None,
        media_resolution: str | None = None,
        image_uploads: ImageUploads | None = None,
        response_schema: type[_T],
        prompt_version: str,
        model: str | None = None,
        extra_cache_key: str = "",
        task_tag: str | None = None,
        cache_mode: Literal["read_write", "bypass", "refresh"] | None = None,
        attempt: _Attempt | None = None,
        question_id: str | None = None,
        shared_prefix: SharedPrefix | None = None,
        log_raw: bool = True,
    ) -> _T:
        """I1: send per-page images instead of uploading a whole file.

        ``log_raw=False`` keeps the reply text and the validation error out of the debug
        logs (a reply that holds a person's name).

        ``image_parts`` is in-memory PNG bytes, one per rasterised page, sent
        as individual ``types.Part`` objects instead of uploading ``file_paths``
        through the Files API — this is what lets each part carry its own
        ``media_resolution`` (Gemini's bounding-box output is documented for
        image inputs, not PDF inputs). Mutually exclusive with ``file_paths``;
        when both are given, ``image_parts`` wins (see :meth:`_call_once`).
        ``media_resolution`` (e.g. ``"medium"``/``"high"``) is applied to every
        part in ``image_parts`` and is folded into the cache-key fingerprint
        (:meth:`_params_fingerprint`) so it never collides with a call that set
        no media resolution. ``image_uploads`` (spec 2026-09-26 §7) sends the
        same images as Files API URIs instead of inline bytes; the cache key
        still comes from ``image_parts``.

        On a ``claude-`` model ``image_parts`` are fitted, then sent as Files API
        references when ``image_uploads`` is a ``ClaudeImageUploads`` (uploaded once
        per job), falling back to inline base64 image blocks if the upload fails or
        no uploads handle is given; a Gemini ``ImageUploads`` handle is ignored.
        ``media_resolution`` is not sent, though it stays in the cache key as for
        any call.
        ``file_paths`` is refused; ``documents`` go as ``document`` blocks, first.
        ``documents`` and ``file_paths`` together raise ``ValueError``; on Gemini
        a document is uploaded from its ``source_path``.

        ``attempt`` and ``question_id`` only label the `CallRecord` this call
        appends; they are never part of the cache key.

        ``shared_prefix`` (lever A3) says ``system_prompt`` is a per-paper prefix and
        how to have the provider cache it (see :class:`SharedPrefix`). Its ``text``
        must be ``system_prompt``; it is not part of the reply cache key, which is
        built from ``system_prompt`` as for any call. None sends what it always did.
        """
        if shared_prefix is not None and shared_prefix.text != system_prompt:
            raise ValueError("shared_prefix.text must be the system_prompt it is sent as")
        cache_mode = self._effective_cache_mode(cache_mode, task_tag)
        if cache_mode not in ("read_write", "bypass", "refresh"):
            raise ValueError(
                f"cache_mode must be one of 'read_write', 'bypass', 'refresh'; got {cache_mode!r}"
            )
        if image_uploads is not None:
            if not image_parts:
                raise ValueError(
                    "image_uploads requires image_parts (the bytes the cache key is derived from)"
                )
            # Fix round 1, Minor 2: the cache key comes from `image_parts`,
            # so a caller passing an `ImageUploads` built from a DIFFERENT
            # set of pages would send one paper's images under another
            # paper's cache key.
            if not image_uploads.matches(image_parts):
                raise ValueError("image_uploads must carry the same page images as image_parts")
        on_claude = is_anthropic_model(self._active_model(model, task_tag))
        if file_paths and documents:
            raise ValueError("pass file_paths or documents, not both")
        if documents and any(not doc.data for doc in documents):
            # Data-less documents would all hash to sha256(b"") in the cache key.
            raise ValueError(f"documents must carry their bytes (task_tag={task_tag!r})")
        if on_claude and file_paths:
            raise ValueError(
                f"claude- models take no file_paths (task_tag={task_tag!r}); send typed PDFs "
                "as documents and scans as rasterised image_parts"
            )
        claude_uploads: ClaudeImageUploads | None = None
        if on_claude:
            # Spec §2a: the same pages go to Claude's own Files API, once per job.
            if image_uploads is not None and self._settings.gemini.claude_files_api is True:
                claude_uploads = image_uploads.for_claude(self)
            image_uploads = None
        active_model, cache_key = self._structured_cache_key(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            file_paths=file_paths,
            documents=documents,
            image_parts=image_parts,
            media_resolution=media_resolution,
            response_schema=response_schema,
            prompt_version=prompt_version,
            model=model,
            extra_cache_key=extra_cache_key,
            task_tag=task_tag,
        )

        log = structlog.get_logger().bind(
            component="gemini_client",
            model=active_model,
            task=task_tag or "untagged",
        )

        cache_path = self._cache_path(cache_key)

        # cache_mode="read_write" (default): read-then-write, current behaviour.
        # cache_mode="bypass": skip the read (always call the API); does NOT
        #   write either, so a bypassed call — used for A/B churn measurement —
        #   is fully side-effect-free with respect to the shared cache.
        # cache_mode="refresh": skip the read (always call the API) and DOES
        #   write, overwriting any existing entry — used to force-regenerate a
        #   specific known-stale response so later read_write calls see it.
        if cache_mode == "read_write" and cache_path.exists():
            log.info("gemini_cache_hit", cache_key=cache_key)
            bus.publish(
                EventType.GEMINI_CACHE_HIT,
                task=task_tag or "untagged",
                model=active_model,
                cache_key=cache_key,
            )
            return response_schema.model_validate_json(cache_path.read_text(encoding="utf-8"))

        self._require_price(active_model)
        self._check_cost_ceiling()

        if image_uploads is not None:
            # Spec §7: upload lazily, only on a cache miss, and OUTSIDE the
            # retry loop so a retried generate call never re-uploads.
            image_uploads.ensure()

        bus.publish(
            EventType.GEMINI_CALL_START,
            task=task_tag or "untagged",
            model=active_model,
        )
        t0 = time.monotonic()
        with _call_labelled(attempt, question_id):
            raw_text = self._call_with_retry(
                active_model,
                system_prompt,
                user_prompt,
                file_paths,
                response_schema,
                log,
                task_tag,
                documents=documents,
                image_parts=image_parts,
                media_resolution=media_resolution,
                image_uploads=claude_uploads if on_claude else image_uploads,
                shared_prefix=shared_prefix,
            )
        latency_ms = int((time.monotonic() - t0) * 1000)
        log.debug("gemini_latency_ms", latency_ms=latency_ms)

        # The failures are handled outside the ``except`` blocks: a ``ParseError`` raised
        # inside one would carry the ValidationError as ``__context__``, whose text quotes
        # the reply. With ``log_raw=False`` that must never reach an exception chain.
        result: _T | None = None
        first_error: Exception | None = None
        try:
            result = response_schema.model_validate_json(raw_text)
        except Exception as exc:
            first_error = exc
        if first_error is not None:
            _mark_last_record_unparsed()
            log.debug(
                "gemini_validation_failure",
                schema=response_schema.__name__,
                **_raw_log_fields(log_raw, first_error, raw_text),
            )
            corrected = (
                user_prompt + f"\n\nYour previous response failed validation for "
                f"{response_schema.__name__} with the following error:\n"
                f"{_validation_error_text(log_raw, first_error)}\n\n"
                "Fix only the fields mentioned in the error above and return valid JSON "
                "matching the schema exactly. Do not change any other fields."
            )
            first_error = None
            with _call_labelled(attempt, question_id):
                raw_text = self._call_with_retry(
                    active_model,
                    system_prompt,
                    corrected,
                    file_paths,
                    response_schema,
                    log,
                    task_tag,
                    documents=documents,
                    image_parts=image_parts,
                    media_resolution=media_resolution,
                    image_uploads=claude_uploads if on_claude else image_uploads,
                    shared_prefix=shared_prefix,
                )
            retry_error: Exception | None = None
            try:
                result = response_schema.model_validate_json(raw_text)
            except Exception as exc:
                retry_error = exc
            if retry_error is not None:
                _mark_last_record_unparsed()
                log.debug(
                    "gemini_validation_failure_retry",
                    schema=response_schema.__name__,
                    **_raw_log_fields(log_raw, retry_error, raw_text),
                )
                message = (
                    f"Gemini response did not validate against {response_schema.__name__} "
                    "even after schema-correction retry."
                )
                if not log_raw:
                    raise ParseError(message) from None
                raise ParseError(message) from retry_error

        if result is None:  # unreachable: both failures above raise
            raise ParseError(f"No {response_schema.__name__} was produced.")
        if cache_mode in ("read_write", "refresh"):
            cache_path.write_text(raw_text, encoding="utf-8")
        return result

    def generate_with_code_execution(
        self,
        *,
        prompt: str,
        prompt_version: str,
        model: str | None = None,
        extra_cache_key: str = "",
        task_tag: str | None = None,
        cache_mode: Literal["read_write", "bypass", "refresh"] | None = None,
    ) -> str:
        """N3 step 3: ask the model's own ``code_execution`` tool to run code.

        Gemini's built-in tool (``docs/plans/ai-improvements-plan.md`` :615) or
        Claude's server-side code-execution tool, by ``model`` -- NOT a
        locally-built sandbox. No subprocess, no local process isolation; the
        code runs on the provider's side and this method only reads back what it
        printed (Gemini's ``code_execution_result`` part; for Claude, the stdout
        of the last successful run, the final text only when code did run).

        Unlike :meth:`generate_structured`, this is a plain-text call (no
        ``response_schema`` — the ``code_execution`` tool and structured JSON
        output are not combined here) and returns the raw text of whatever
        the executed code printed, for the caller
        (:mod:`lemely.io.question_gates`) to compare against a stated answer
        itself.

        The cache key folds in ``tool="code_execution"``
        (:meth:`_params_fingerprint`) so this can never share a cache entry
        with a plain :meth:`generate_structured` call over the same prompt
        and model — see that method's docstring for why a collision there
        would be dangerous, not merely wasteful.
        """
        cache_mode = self._effective_cache_mode(cache_mode, task_tag)
        if cache_mode not in ("read_write", "bypass", "refresh"):
            raise ValueError(
                f"cache_mode must be one of 'read_write', 'bypass', 'refresh'; got {cache_mode!r}"
            )
        g = self._settings.gemini
        if model is not None:
            active_model = model
        elif task_tag is not None:
            active_model = g.model_for(task_tag)
        else:
            active_model = g.model

        log = structlog.get_logger().bind(
            component="gemini_client",
            model=active_model,
            task=task_tag or "untagged",
            tool="code_execution",
        )

        params_fingerprint = self._params_fingerprint(
            active_model, task_tag, None, tool="code_execution"
        )
        cache_key = self._cache_key(
            active_model,
            prompt,
            "",
            prompt_version,
            None,
            extra_cache_key,
            params_fingerprint,
        )
        cache_path = self._cache_path(cache_key)

        if cache_mode == "read_write" and cache_path.exists():
            log.info("gemini_cache_hit", cache_key=cache_key)
            bus.publish(
                EventType.GEMINI_CACHE_HIT,
                task=task_tag or "untagged",
                model=active_model,
                cache_key=cache_key,
            )
            return cache_path.read_text(encoding="utf-8")

        self._require_price(active_model)
        self._check_cost_ceiling()

        bus.publish(
            EventType.GEMINI_CALL_START,
            task=task_tag or "untagged",
            model=active_model,
        )
        if is_anthropic_model(active_model):
            # Claude's transients (429/529/5xx) retry under the client's policy; a
            # final one is an ExternalServiceError, as every Gemini failure already is.
            try:
                raw_text = self._retry_policy(log, task_tag=task_tag, model=active_model)(
                    self._call_code_execution_once,
                    active_model,
                    prompt,
                    log,
                    task_tag,
                    params_fingerprint=params_fingerprint,
                )
            except _TransientError as exc:
                raise ExternalServiceError(str(exc)) from exc
        else:
            raw_text = self._call_code_execution_once(
                active_model, prompt, log, task_tag, params_fingerprint=params_fingerprint
            )

        if cache_mode in ("read_write", "refresh"):
            cache_path.write_text(raw_text, encoding="utf-8")
        return raw_text

    def _record_spend(
        self,
        *,
        response: Any,
        model: str,
        task_tag: str | None,
        latency_ms: int,
        log: Any,
        params_fingerprint: str,
        extra_log_fields: dict[str, Any] | None = None,
        sends_thinking: bool = True,
        extra_usd_now: float = 0.0,
        extra_usd_2027: float = 0.0,
        phase: str | None = None,
    ) -> None:
        """Account for one paid response: counters, ledger, log line, events.

        Spec 2026-09-26 §9 (#7): the ONE accounting path for both
        `_call_once` and `_call_code_execution_once`. The code-execution
        copy used to skip `_process_cost_by_task`, discard the thresholds
        `CostLedger.add` returned (which the ledger had already recorded as
        sent, so the warning was lost permanently) and never publish
        `BUDGET_EXCEEDED`. The read-modify-write section runs under
        `_SPEND_LOCK`; the log line and the bus publishes run after it is
        released so the bus is never serialised behind the ledger file.

        `extra_log_fields` is what a caller adds to the ``gemini_call`` line
        beyond the shared fields -- the code-execution path's
        ``latency_ms`` and ``tool``. The structured path passes none, so its
        line keeps exactly the fields M0.4 reads today.

        `extra_usd_now` / `extra_usd_2027` are a charge that is not priced per
        token, priced today and at `PRICE_DATE_2027`: an explicit prefix cache's
        storage (:meth:`cached_prefix_handle`). Today's figure is also added to
        the ledger and the counters. Every other caller leaves both at 0.
        """
        global \
            _process_input_tokens, \
            _process_output_tokens, \
            _process_accumulated_usd, \
            _process_cost_by_task
        in_tok = int(getattr(response.usage_metadata, "prompt_token_count", 0) or 0)
        candidates_tok = int(getattr(response.usage_metadata, "candidates_token_count", 0) or 0)
        # M0.2 / #26: thoughts_token_count was previously never counted, silently
        # understating both the ledgered output-token count and its USD cost for
        # any call made with a non-zero thinking budget.
        thoughts_tok = int(getattr(response.usage_metadata, "thoughts_token_count", 0) or 0)
        out_tok = candidates_tok + thoughts_tok
        # A bare MagicMock attribute would read as 1 via int(); only a real number counts.
        cached_raw = getattr(response.usage_metadata, "cached_content_token_count", 0)
        cached_tok = (
            min(max(int(cached_raw), 0), in_tok)
            if isinstance(cached_raw, int) and not isinstance(cached_raw, bool)
            else 0
        )
        write_5m = int(_usage_number(response.usage_metadata, "cache_write_5m_tokens"))
        write_1h = int(_usage_number(response.usage_metadata, "cache_write_1h_tokens"))
        container_s = float(_usage_number(response.usage_metadata, "container_seconds"))
        extra_usage = {
            k: v
            for k, v in (
                ("cache_write_5m_tokens", write_5m),
                ("cache_write_1h_tokens", write_1h),
                ("container_seconds", container_s),
            )
            if v
        }
        try:
            usd = price_call(
                model,
                self._settings,
                input_tokens=in_tok,
                cached_tokens=cached_tok,
                output_tokens=out_tok,
                on=_today(),
                cache_write_5m_tokens=write_5m,
                cache_write_1h_tokens=write_1h,
                container_seconds=container_s,
            )
            usd_now = usd
            usd_2027 = price_call(
                model,
                self._settings,
                input_tokens=in_tok,
                cached_tokens=cached_tok,
                output_tokens=out_tok,
                on=PRICE_DATE_2027,
                cache_write_5m_tokens=write_5m,
                cache_write_1h_tokens=write_1h,
                container_seconds=container_s,
            )
        except UnpricedModelError:
            # The ledger must keep accounting for a model with no row: the
            # existing warn-and-fall-back path, billed with no cache discount.
            in_price, out_price = _resolve_pricing(model, self._settings)
            fallback = PriceRow(in_price, in_price, out_price)
            usd = _row_cost(
                fallback, input_tokens=in_tok, cached_tokens=cached_tok, output_tokens=out_tok
            )
            # Fallback USD feeds the ledger/log only; the record carries NaN so
            # an unpriced model can never be silently summed into cost metrics.
            usd_now = usd_2027 = math.nan
        if extra_usd_now or extra_usd_2027:
            usd += extra_usd_now
            usd_now += extra_usd_now
            usd_2027 += extra_usd_2027
        usd_rounded = round(usd, 6)
        attempt, question_id = _call_labels.get()
        thinking = (
            self.resolved_thinking(task_tag, model, _call_leaf_kind.get())
            if task_tag and sends_thinking
            else None
        )
        g = self._settings.gemini
        new_total: float | None = None
        crossed: list[float] = []
        with _SPEND_LOCK:
            _process_input_tokens += in_tok
            _process_output_tokens += out_tok
            _process_accumulated_usd += usd
            if task_tag:
                _process_cost_by_task[task_tag] = _process_cost_by_task.get(task_tag, 0.0) + usd
            scope = _script_cost.get()
            if scope is not None:
                bucket = task_tag or "untagged"
                scope[bucket] = scope.get(bucket, 0.0) + usd
            # Persist cumulative spend to the cross-run ledger; this is the
            # source of truth for the hard USD ceiling. DS3: a ledgerless
            # client (the web process) skips the ledger and the budget
            # events below. Spend is still observable via the log line.
            if self._ledger is not None:
                new_total, crossed = self._ledger.add(usd, thresholds=g.usd_warning_thresholds)
            record = CallRecord(
                provider=_provider_for(model),
                task_tag=task_tag,
                model=model,
                thinking=thinking,
                input_tokens=in_tok,
                cached_tokens=cached_tok,
                output_tokens=out_tok,
                thinking_tokens=thoughts_tok,
                usd_now=usd_now,
                usd_2027=usd_2027,
                latency_ms=latency_ms,
                attempt=attempt,
                question_id=question_id,
                case_key=_call_case_key.get(),
                parse_ok=True,
                cache_write_5m_tokens=write_5m,
                cache_write_1h_tokens=write_1h,
                container_seconds=container_s,
                phase=phase,
            )
            if _recording_depth > 0:
                _process_call_records.append(record)
                _thread_state.last_record = record
            else:
                _thread_state.last_record = None
        # Billing spec §5.7 step 4: the open usage job (if any) is charged this call. `usd`
        # is today's price, including an explicit cache's storage, and the warn-and-fall-back
        # price for an unpriced model, never the NaN record value. This runs after the
        # counters, the ledger and the call record so that a price the accumulator refuses
        # (a NaN or negative override that slipped past config) skips only this feed: the
        # money is already spent, so the call must not fail (spec §2.4). The per-model split
        # takes the same rounded figure, so it always sums to the job total.
        try:
            charged = usd_decimal(usd)
            record_llm_cost(charged)
            record_model_cost(model, charged)
        except ValueError:
            log.error("usage_cost_unrecordable", model=model, task_tag=task_tag, usd=usd)
        if new_total is not None:
            for threshold in crossed:
                bus.publish(
                    EventType.BUDGET_WARNING,
                    threshold=threshold,
                    total_usd=round(new_total, 6),
                    ceiling=g.total_usd_ceiling,
                )
            if g.total_usd_ceiling is not None and new_total >= g.total_usd_ceiling:
                bus.publish(
                    EventType.BUDGET_EXCEEDED,
                    total_usd=round(new_total, 6),
                    ceiling=g.total_usd_ceiling,
                )
        log.info(
            "gemini_call",
            input_tokens=in_tok,
            output_tokens=out_tok,
            # Broken out separately from output_tokens (which now includes
            # them) so a thinking-budget change is visible in the logs
            # rather than showing up as unexplained output-token drift.
            thoughts_tokens=thoughts_tok,
            cached_tokens=cached_tok,
            usd_cost=usd_rounded,
            cache_hit=False,
            # M0.4 reads this off the log to record which generation parameters
            # a sweep actually ran under.
            params_fingerprint=params_fingerprint,
            # The open script_cost_scope's key (None outside one), so the detection
            # and marking lines of one upload sum by key.
            script_key=_script_key.get(),
            **extra_usage,
            **({"phase": phase} if phase else {}),
            **(extra_log_fields or {}),
        )
        bus.publish(
            EventType.GEMINI_CALL_END,
            task=task_tag or "untagged",
            model=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            usd_cost=usd_rounded,
            latency_ms=latency_ms,
        )

    def cached_prefix_handle(self, model: str, prefix: SharedPrefix, *, log: Any) -> str | None:
        """The name of an explicit cache holding ``prefix.text`` on ``model``, or None.

        Made on the first call for a (model, prompt version, prefix) and reused
        until :data:`PREFIX_CACHE_TTL_SECONDS` is nearly up, then made again.
        Entries past that point are pruned from the in-process store on every
        access. Its cost is recorded as a `CallRecord` tagged
        :data:`PREFIX_CACHE_TASK_TAG`: the cached tokens at the full input rate
        (the creation, conservatively not discounted) plus their storage for
        the whole TTL (:func:`prefix_cache_storage_usd`), priced today and at
        `PRICE_DATE_2027`. That record carries no attempt or question id, so it
        is not charged to the leaf that happened to make it.

        None, and the caller sends the prefix as a plain system instruction
        (where implicit caching may still apply), when:

        - ``model`` has no storage price: no cache is made, so no cost goes
          unrecorded; remembered for the rest of this client's life;
        - the API refuses the creation (a prefix below its minimum size, a model
          without explicit caching): logged and remembered the same way;
        - the creation fails transiently (:func:`_is_transient`): logged and NOT
          remembered, so the next call tries again.
        """
        digest = hashlib.sha256(prefix.text.encode()).hexdigest()
        key = (model, prefix.version, digest)
        with self._prefix_cache_lock:
            now = time.monotonic()
            for stale in [
                k
                for k, held in self._prefix_caches.items()
                if held is not None and now >= held[1] - _PREFIX_CACHE_EXPIRY_MARGIN_SECONDS
            ]:
                del self._prefix_caches[stale]
            if key in self._prefix_caches:
                held = self._prefix_caches[key]
                return None if held is None else held[0]
            try:
                _cache_storage_rate(model, on=_today())
            except UnpricedModelError:
                log.warning("prefix_cache_storage_unpriced", model=model)
                self._prefix_caches[key] = None
                return None
            from google.genai import types

            self._check_cost_ceiling()
            # A cache is billed on creation and may be made well after the request's own check
            # (another call can hold this lock for the length of its creation). Outside the try
            # below on purpose: a stop is the run's, never "the creation failed".
            run_paid_call_guard()
            try:
                cache = self._client.caches.create(
                    model=model,
                    config=types.CreateCachedContentConfig(
                        system_instruction=prefix.text,
                        ttl=f"{PREFIX_CACHE_TTL_SECONDS}s",
                        display_name=f"lemely-prefix-{prefix.version}-{digest[:12]}",
                    ),
                )
            except Exception as exc:
                transient = _is_transient(exc)
                log.warning(
                    "prefix_cache_create_failed",
                    model=model,
                    transient=transient,
                    error=str(exc)[:200],
                )
                if not transient:
                    self._prefix_caches[key] = None
                return None
            latency_ms = int((time.monotonic() - now) * 1000)
            tokens_raw = getattr(getattr(cache, "usage_metadata", None), "total_token_count", 0)
            tokens = tokens_raw if isinstance(tokens_raw, int) else 0
            self._prefix_caches[key] = (str(cache.name), now + PREFIX_CACHE_TTL_SECONDS)
        storage_now = prefix_cache_storage_usd(model, tokens, PREFIX_CACHE_TTL_SECONDS, on=_today())
        storage_2027 = prefix_cache_storage_usd(
            model, tokens, PREFIX_CACHE_TTL_SECONDS, on=PRICE_DATE_2027
        )
        with _call_labelled(None, None):
            self._record_spend(
                response=SimpleNamespace(
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=tokens,
                        candidates_token_count=0,
                        thoughts_token_count=0,
                        cached_content_token_count=0,
                    )
                ),
                model=model,
                task_tag=PREFIX_CACHE_TASK_TAG,
                latency_ms=latency_ms,
                log=log,
                params_fingerprint=digest[:12],
                extra_log_fields={
                    "prefix_cache": str(cache.name),
                    "storage_usd": round(storage_now, 6),
                    "storage_usd_2027": round(storage_2027, 6),
                    "ttl_seconds": PREFIX_CACHE_TTL_SECONDS,
                },
                sends_thinking=False,
                extra_usd_now=storage_now,
                extra_usd_2027=storage_2027,
            )
        return str(cache.name)

    def image_uploads(
        self, images: list[bytes], *, concurrency: int, mime_type: str = "image/png"
    ) -> ImageUploads:
        """One paper's page images as lazy, shared Files API uploads (spec §7)."""
        return ImageUploads(self, images, concurrency=concurrency, mime_type=mime_type)

    def _retry_policy(self, log: Any, *, task_tag: str | None, model: str) -> Retrying:
        """The tenacity policy every paid or upload call runs under."""

        def _before_sleep(state: RetryCallState) -> None:
            exc = state.outcome.exception() if state.outcome else None
            err = str(exc) if exc else ""
            hint = _hint(exc)
            if hint is not None:
                # Every thread of this client waits for it, this one's next attempt included;
                # `_retryable` only lets a hint through that the run has room for.
                self._pause.hold(model, hint)
            remaining = _remaining_call_seconds()
            if remaining is not None and max(state.upcoming_sleep, hint or 0.0) >= remaining:
                raise TimeoutError("Structured generation deadline leaves no time to retry")
            log.warning("gemini_retry", attempt=state.attempt_number, error=err)
            bus.publish(
                EventType.GEMINI_RETRY,
                task=task_tag or "untagged",
                model=model,
                attempt=state.attempt_number,
                error=err[:80],
            )

        g = self._settings.gemini
        exponential = wait_exponential(
            multiplier=g.backoff_seconds, min=1, max=RETRY_WAIT_CAP_SECONDS
        )

        def _hint(exc: BaseException | None) -> float | None:
            """The seconds the provider asked callers to wait (a 429's ``Retry-After``), if any."""
            hint = getattr(exc, "retry_after", None)
            if isinstance(hint, int | float) and not isinstance(hint, bool) and hint > 0:
                return float(hint)
            return None

        def _retryable(exc: BaseException) -> bool:
            """A transient failure, unless the provider asked for a wait the run has no room for.

            A call is never sent again before the delay the provider named, so a delay longer than
            the time the run has left (:func:`_pause_room_seconds`) cannot be waited out: the
            failure is raised and leaves by the same path as any call whose retries ran out.
            """
            if not isinstance(exc, _TransientError):
                return False
            hint = _hint(exc)
            return hint is None or hint <= _pause_room_seconds()

        def _wait(state: RetryCallState) -> float:
            """The exponential backoff plus jitter; a ``Retry-After`` is waited out by the pause.

            Marking runs several calls at once, so one rate limit reaches all of them together:
            the jitter (up to ``backoff_seconds``) keeps them from returning in lockstep.
            """
            delay = float(exponential(state))
            return delay + random.uniform(0.0, g.backoff_seconds)  # noqa: S311 -- jitter

        def _before_attempt(_state: RetryCallState) -> None:
            self._wait_out_pause(model, log)

        return Retrying(
            stop=stop_after_attempt(g.max_retries + 1),
            wait=_wait,
            retry=retry_if_exception(_retryable),
            before=_before_attempt,
            before_sleep=_before_sleep,
            sleep=self._sleep_between_attempts,
            reraise=True,
        )

    @staticmethod
    def _sleep_between_attempts(seconds: float) -> None:
        """A backoff, cut into slices when a run's claim or stop flag is there to look at."""
        sleep_in_slices(seconds, stop=_pause_stop.get(), check=_paid_call_guard.get())

    def _wait_out_pause(self, model: str, log: Any) -> None:
        """Hold an attempt back until the provider's ``Retry-After`` for ``model`` has passed.

        Runs before every attempt, the first included, so a call that was never refused waits
        for a limit another thread met. Nothing is sent before the time the provider named; the
        wait is sliced (the run's claim is confirmed and its stop flag read between slices) and
        looks again when it ends, because another call may have been refused for longer meanwhile.
        A wait that does not fit in what is left of the call's own deadline ends the call with the
        deadline error; one that does not fit in the run fails it as a transient failure with
        the wait as its hint, which :meth:`_retry_policy` does not retry.
        """
        jitter = random.uniform(0.0, self._settings.gemini.backoff_seconds)  # noqa: S311 -- jitter
        while True:
            end = self._pause.not_before(model)
            left = end - time.monotonic()
            if left <= 0:
                return
            remaining = _remaining_call_seconds()
            if remaining is not None and left >= remaining:
                raise TimeoutError("Structured generation deadline leaves no time to retry")
            if left > _pause_room_seconds():
                raise _TransientError(
                    f"Rate limited for another {left:.0f} s; the run has no room to wait",
                    retry_after=left,
                )
            log.info("gemini_pause_wait", model=model, seconds=round(left, 1))
            # The jitter keeps the threads released by one pause from all returning at once.
            sleep_in_slices(left + jitter, stop=_pause_stop.get(), check=_paid_call_guard.get())
            jitter = 0.0
            if self._pause.not_before(model) <= end:
                return

    def _claude_output_cap(self, task_tag: str | None) -> int:
        """A claude- call's max_tokens.

        The tag's ``max_output_tokens_for`` when the settings name one, else the adapter's.
        The binder tags (``_CLAUDE_BINDER_CAP_TAGS``) default to
        ``_CLAUDE_BINDER_OUTPUT_CAP`` instead of the Gemini-tuned default map, which is
        used only when the settings leave ``max_output_tokens_for`` unset or leave this
        tag out of it.
        """
        from lemely.io.providers.anthropic_adapter import MAX_OUTPUT_TOKENS

        g = self._settings.gemini
        tag = task_tag or ""
        named = "max_output_tokens_for" in g.model_fields_set and tag in g.max_output_tokens_for
        if tag in _CLAUDE_BINDER_CAP_TAGS and not named:
            return _CLAUDE_BINDER_OUTPUT_CAP
        return g.max_output_tokens_for.get(tag, MAX_OUTPUT_TOKENS)

    def _provider_for_model(self, model: str) -> Provider:
        """The provider for ``model``'s prefix; the Claude one is built on first use."""
        if is_anthropic_model(model):
            if self._claude_provider is None:
                from lemely.io.llm.claude_provider import ClaudeProvider

                self._claude_provider = ClaudeProvider(self._anthropic, self._settings)
            return self._claude_provider
        return self._gemini_provider

    def _build_request(
        self,
        *,
        model: str,
        task_tag: str | None,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[BaseModel] | None,
        file_paths: list[Path] | None = None,
        documents: Sequence[DocumentInput] | None = None,
        image_parts: list[bytes] | None = None,
        media_resolution: str | None = None,
        image_uploads: Any = None,
        shared_prefix: SharedPrefix | None = None,
        tool: CodeExecution | None = None,
    ) -> LLMRequest:
        """The one request an attempt sends (spec §1)."""
        on_claude = is_anthropic_model(model)
        if on_claude:
            cap = self._claude_output_cap(task_tag)
            effort: str | None = self._resolved_gen_params(task_tag, model)["thinking_level"]
            spots = self._settings.gemini.claude_cache_for.get(task_tag or "")
            cache_plan = LEGACY_CLAUDE_CACHE_PLAN if spots is None else CachePlan(tuple(spots))
        else:
            cap = self._output_cap(task_tag)[0]
            effort = None
            cache_plan = CachePlan()
        split = on_claude and shared_prefix is not None
        return LLMRequest(
            model=model,
            task_tag=task_tag,
            system=shared_prefix.instructions if split and shared_prefix else system_prompt,
            prompt=user_prompt,
            response_schema=response_schema,
            images=tuple(ImageInput(data) for data in (image_parts or ())),
            documents=tuple(documents)
            if documents
            else tuple(DocumentInput(data=b"", source_path=fp) for fp in (file_paths or ())),
            tool=tool,
            cache_plan=cache_plan,
            effort=effort,
            max_output_tokens=cap,
            cache_prefix=shared_prefix.paper if split and shared_prefix else None,
            media_resolution=media_resolution,
            uploads=image_uploads,
            shared_prefix=None if on_claude else shared_prefix,
            box_convention=_call_box_convention.get() if on_claude else None,
            timeout_seconds=_remaining_call_seconds(),
        )

    def _check_stop(self, reply: ProviderReply, req: LLMRequest) -> None:
        """The stop rules each provider had, applied after the spend is recorded."""
        model, task_tag = req.model, req.task_tag
        if is_anthropic_model(model):
            if reply.stop_reason == "max_tokens":
                # Billed (recorded already), marked unparsed, not transient: one
                # fresh retry in _call_with_retry, then this raises.
                _mark_last_record_unparsed()
                raise _CapTruncatedError(
                    f"Anthropic hit the {req.max_output_tokens}-token max_tokens "
                    f"for {task_tag} ({model})"
                )
            if reply.stop_reason == "refusal":
                raise ProviderError(f"Anthropic refused the request ({model})")
            return
        output_cap, cap_is_per_tag = self._output_cap(task_tag)
        if cap_is_per_tag:
            if reply.stop_reason == "max_tokens":
                _mark_last_record_unparsed()
                raise _CapTruncatedError(
                    f"Gemini hit the {output_cap}-token output cap for {task_tag} ({model})"
                )
        elif reply.stop_detail == "MAX_TOKENS":
            # Inert against the real SDK (str() of the enum is
            # "FinishReason.MAX_TOKENS"); kept as it was, see the history of _call_once.
            raise _TransientError(f"Gemini hit max_output_tokens ({model})")

    def _call_with_retry(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        file_paths: list[Path] | None,
        response_schema: type[_T],
        log: Any,
        task_tag: str | None = None,
        *,
        documents: Sequence[DocumentInput] | None = None,
        image_parts: list[bytes] | None = None,
        media_resolution: str | None = None,
        image_uploads: ImageUploads | ClaudeImageUploads | None = None,
        shared_prefix: SharedPrefix | None = None,
    ) -> str:
        def _attempt() -> str:
            return self._retry_policy(log, task_tag=task_tag, model=model)(
                self._call_once,
                model,
                system_prompt,
                user_prompt,
                file_paths,
                response_schema,
                log,
                task_tag,
                documents=documents,
                image_parts=image_parts,
                media_resolution=media_resolution,
                image_uploads=image_uploads,
                shared_prefix=shared_prefix,
            )

        try:
            try:
                return _attempt()
            except _CapTruncatedError as first:
                # Runaways are stochastic (the same call came back under 1.6k
                # tokens on a rerun), so a reply cut off at a per-tag cap gets
                # exactly one fresh generation of the same request at the same
                # cap. It is not a schema-correction call. The truncated attempt
                # is already billed and recorded; the ceiling is checked before
                # paying again, and a second truncation raises.
                log.warning("gemini_cap_truncated_retry", error=str(first))
                self._check_cost_ceiling()
                return _attempt()
        except _TransientError as exc:
            raise ExternalServiceError(str(exc)) from exc
        raise ParseError("Unreachable")  # pragma: no cover

    def _call_once(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        file_paths: list[Path] | None,
        response_schema: type[_T],
        log: Any,
        task_tag: str | None = None,
        *,
        documents: Sequence[DocumentInput] | None = None,
        image_parts: list[bytes] | None = None,
        media_resolution: str | None = None,
        image_uploads: ImageUploads | ClaudeImageUploads | None = None,
        shared_prefix: SharedPrefix | None = None,
    ) -> str:
        req = self._build_request(
            model=model,
            task_tag=task_tag,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=response_schema,
            file_paths=file_paths,
            documents=documents,
            image_parts=image_parts,
            media_resolution=media_resolution,
            image_uploads=image_uploads,
            shared_prefix=shared_prefix,
        )
        run_paid_call_guard()
        with self._reserved_spend(model, req):
            reply = self._provider_for_model(model).complete(req, log=log)
            self._record_spend(
                response=reply.usage_response,
                model=model,
                task_tag=task_tag,
                latency_ms=reply.latency_ms,
                log=log,
                params_fingerprint=self._params_fingerprint(
                    model,
                    task_tag,
                    response_schema,
                    media_resolution=media_resolution,
                    n_images=len(req.images),
                ),
            )
        self._check_stop(reply, req)
        return reply.text

    def _scheme_model(self) -> str:
        """The mark-scheme model, refusing anything that is not a Claude model."""
        model = self._settings.gemini.model_for(SCHEME_TASK_TAG)
        if not is_anthropic_model(model):
            raise ExternalServiceError(
                f"The mark-scheme parse runs on Claude only, but [gemini] mark_scheme_model "
                f"resolves to {model!r}. Update mark_scheme_model "
                "(LEMELY_GEMINI__MARK_SCHEME_MODEL) to claude-haiku-5-5."
            )
        return model

    def _scheme_wire_model(self, model: str) -> str:
        """The model id on the wire for a mark-scheme call.

        Deployed (staging, production) the bare model goes to the API directly. Locally, with
        no environment set, the call goes through the gateway the local wrapper supplies as
        ``claude/<model>``; a missing gateway URL or key fails here, before anything is sent,
        so a local run can never fall through to a direct call.
        """
        settings = self._settings
        if settings.environment is not None:
            return model
        key = settings.anthropic_api_key
        if not settings.anthropic_base_url:
            raise ExternalServiceError(
                "A local mark-scheme call goes through the Claude gateway the local wrapper "
                "provides, and ANTHROPIC_BASE_URL (or LEMELY_ANTHROPIC_BASE_URL) is not set; "
                "a direct local call is refused."
            )
        if key is None or not key.get_secret_value():
            raise ExternalServiceError(
                "A local mark-scheme call goes through the Claude gateway, and its key "
                "(ANTHROPIC_API_KEY or LEMELY_ANTHROPIC_API_KEY) is not set."
            )
        return f"{SCHEME_GATEWAY_ROUTE_PREFIX}{model}"

    @staticmethod
    def _scheme_seconds_left(deadline: float) -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SchemeDeadlineExceeded("The mark-scheme deadline passed before the call was sent")
        return remaining

    def mark_scheme_call_bound_usd(self, request: MarkSchemeRequest) -> float:
        """A conservative USD bound on one mark-scheme call, for admission before it is sent.

        Every input token is priced at the 1-hour cache-write rate, the highest input rate (a
        read or plain input costs less), in the model's upper tier when the bound crosses its
        threshold; the output is the cap the call is sent with, or on the gateway route the
        documented maximum, which the gateway does not honour the cap below. Fails closed,
        as a call does, for a model with no price. Makes no call and records nothing.
        """
        model = self._scheme_model()
        input_tokens = _scheme_input_tokens_ub(request)
        output_tokens = SCHEME_MAX_OUTPUT_TOKENS
        if self._settings.environment is None:
            output_tokens = max(output_tokens, SCHEME_GATEWAY_OUTPUT_CEILING)
        return price_call(
            model,
            self._settings,
            input_tokens=input_tokens,
            cached_tokens=0,
            output_tokens=output_tokens,
            on=_today(),
            cache_write_5m_tokens=0,
            cache_write_1h_tokens=input_tokens,
        )

    def mark_scheme_reply_usd(self, reply: ProviderReply) -> float:
        """The USD the call that made ``reply`` cost, priced as ``_record_spend`` books it.

        The scheme parser sums these against its aggregate budget. A reply with no usage costs
        0 here: the call that made it was already recorded at its real cost.
        """
        usage = reply.usage
        if usage is None:
            return 0.0
        return price_call(
            self._scheme_model(),
            self._settings,
            input_tokens=usage.input_tokens,
            cached_tokens=usage.cached_tokens,
            output_tokens=usage.output_tokens,
            on=_today(),
            cache_write_5m_tokens=usage.cache_write_5m_tokens,
            cache_write_1h_tokens=usage.cache_write_1h_tokens,
        )

    def complete_mark_scheme(self, request: MarkSchemeRequest, *, deadline: float) -> ProviderReply:
        """Send one mark-scheme generation once, and account for it.

        The metered surface the fin4 parser drives: one attempt, no retry, no reply cache. The
        refusal, the cap stop and a reply the parser later rejects are all billed and recorded
        here; a refusal or cap stop is returned in ``stop_reason``, not raised. ``deadline`` is
        an absolute ``time.monotonic()`` value; the attempt's HTTP timeout is what remains of it.

        Order, each step before anything is sent: the model must be Claude, the deadline must
        not have passed, the local gateway must be configured, the content must fit the API,
        the model must be priced, the cost ceiling and the paid-call guard must pass, and the
        deadline must still not have passed.

        Raises:
            SchemeDeadlineExceeded: the deadline passed (nothing was sent).
            ExternalServiceError: the model is not Claude, or the transport is not configured.
            CostCeilingError, RunStopError: the ceiling or the paid-call guard refused.
            ProviderError: the request does not fit the API, or the API refused it.
            ProviderTransientError: 429, 529, a 5xx or a connection failure.
        """
        from lemely.io.llm.claude_provider import MAX_REQUEST_BYTES, usage_as_gemini_response
        from lemely.io.llm.provider import ProviderReply
        from lemely.io.providers.anthropic_adapter import scheme_content_blocks

        model = self._scheme_model()
        self._scheme_seconds_left(deadline)
        wire_model = self._scheme_wire_model(model)
        content = scheme_content_blocks(
            request.pages, with_images=request.with_images, user=request.user
        )
        size = _scheme_request_bytes(request)
        if size > MAX_REQUEST_BYTES:
            raise ProviderError(
                f"the request is {size} bytes; one Claude request takes at most {MAX_REQUEST_BYTES}"
            )
        adapter = self._anthropic
        self._require_price(model)
        self._check_cost_ceiling()
        run_paid_call_guard()
        timeout = self._scheme_seconds_left(deadline)
        started = time.monotonic()
        reply = adapter.complete_scheme(
            wire_model=wire_model,
            system_prompt=request.system,
            content=content,
            timeout_seconds=timeout,
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        response = usage_as_gemini_response(reply.usage)
        log = structlog.get_logger().bind(
            component="gemini_client", task_tag=SCHEME_TASK_TAG, phase=request.phase
        )
        self._record_spend(
            response=response,
            model=model,
            task_tag=SCHEME_TASK_TAG,
            latency_ms=latency_ms,
            log=log,
            params_fingerprint=f"scheme|model={model}|max_tokens={SCHEME_MAX_OUTPUT_TOKENS}|effort=low",
            extra_log_fields={"pages": len(request.pages), "with_images": request.with_images},
            phase=request.phase,
        )
        return ProviderReply(
            text=reply.text,
            usage_response=response,
            stop_reason=reply.stop_reason,
            stop_detail=str(reply.stop_reason),
            latency_ms=latency_ms,
            usage=reply.usage,
        )

    def _call_code_execution_once(
        self, model: str, prompt: str, log: Any, task_tag: str | None, *, params_fingerprint: str
    ) -> str:
        """Send ``prompt`` with the provider's ``code_execution`` tool enabled.

        Returns the ``output`` of the response's ``code_execution_result``
        part (Claude: the executed code's stdout; a ``pause_turn`` is continued
        inside the provider, ``max_tokens`` / ``refusal`` give no text). No retry loop here (unlike :meth:`_call_with_retry`;
        :meth:`generate_with_code_execution` retries Claude's transients around it) — a
        code-execution call is only ever made from
        :mod:`lemely.io.question_gates`' fallback path, where a transient
        failure is just one more reason the gate could not verify this
        question, not a case that needs its own retry policy layered on top
        of the caller's own regenerate-on-reject loop.

        Raises:
            ParseError: the response has no code-execution output
                (the model answered in prose instead of running code, the
                execution itself errored, or the reply was cut off or refused) — never returned as an empty
                string, so a caller cannot mistake "nothing to compare" for
                "the sandbox found no output".
        """
        req = self._build_request(
            model=model,
            task_tag=task_tag,
            system_prompt="",
            user_prompt=prompt,
            response_schema=None,
            tool=CodeExecution(),
        )
        run_paid_call_guard()
        reply = self._provider_for_model(model).complete(req, log=log)
        self._record_spend(
            response=reply.usage_response,
            model=model,
            task_tag=task_tag,
            latency_ms=reply.latency_ms,
            log=log,
            params_fingerprint=params_fingerprint,
            extra_log_fields={"latency_ms": reply.latency_ms, "tool": "code_execution"},
            # Claude sends adaptive thinking with the effort; Gemini's tool call sends none.
            sends_thinking=is_anthropic_model(model),
        )
        if reply.text:
            return reply.text
        provider = "Anthropic" if is_anthropic_model(model) else "Gemini"
        raise ParseError(
            f"{provider} code_execution call ({model}) returned no code_execution_result part."
        )
