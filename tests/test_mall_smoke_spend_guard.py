"""M-ALL smoke: the spend guard, proven on fake providers (no network, no spend).

Two layers are proven, each on the Claude Haiku path and the Gemini path:

* Production's ledger ceiling (``GeminiClient._check_cost_ceiling``): it refuses a call once
  the ledger is AT or ABOVE the ceiling. It has no estimate of the call it lets through, so
  one call can end above the ceiling. The tests pin that exact behaviour.
* The harness guard (``scripts.mall_smoke.guard``): every Anthropic request is reserved at a
  proven upper bound before it is sent, and refused when spent + in flight + this bound would
  reach the ceiling. Gemini requests are refused outright.

``test_refusal_assertions_go_red_when_the_production_guard_is_disabled`` shows that the
refusal assertions detect a disabled guard.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel

from lemely.core.schemas import AIMarkResponse
from lemely.io.cost_ledger import CostLedger
from lemely.io.gemini import (
    GeminiClient,
    _reset_process_counters,
    price_call,
    record_calls,
)
from lemely.io.llm.pricing import CLAUDE_PRICING, claude_row, row_cost
from lemely.io.providers.anthropic_adapter import _usage_of
from lemely.runtime.config import Settings
from lemely.runtime.errors import CostCeilingError
from scripts.mall_smoke.guard import (
    IMAGE_TOKEN_CAP,
    REQUEST_OVERHEAD_TOKENS,
    Bound,
    GuardedAnthropic,
    SmokeGuardClient,
    SpendGuard,
    model_rates,
    request_bound,
    reservation_usd,
    usage_usd,
)
from tests.gemini_fakes import fake_genai_client, make_settings, mock_response
from tests.test_anthropic_adapter import (
    _VALID_MARK,
    _FakeAnthropic,
    _FakeMessages,
    _message,
    _settings,
    _status_error,
)

_TODAY = date(2026, 12, 4)
_HAIKU = "claude-haiku-5-5"
_IN, _OUT = 1_000, 200  # tokens in each fake reply: a real, tiny, nonzero cost


class _Simple(BaseModel):
    value: str


@pytest.fixture(autouse=True)
def _offline() -> Any:
    """No sleeps, a fixed pricing date, a call recorder, clean process counters."""
    with (
        patch("lemely.io.gemini._today", lambda: _TODAY),
        patch("lemely.io.gemini.time.sleep"),
        record_calls(),
    ):
        _reset_process_counters()
        yield


@dataclass
class Rig:
    """One client wired to a fake provider, a throwaway ledger and a ceiling."""

    client: GeminiClient
    ledger: CostLedger
    settings: Settings
    kind: str
    fake: Any

    def make_call(self, user_prompt: str = "u") -> object:
        if self.kind == "claude":
            return self.client.generate_structured(
                system_prompt="s",
                user_prompt=user_prompt,
                response_schema=AIMarkResponse,
                prompt_version="1",
                model=_HAIKU,
                task_tag="binding_second_read",
            )
        return self.client.generate_structured(
            system_prompt="s", user_prompt=user_prompt, response_schema=_Simple, prompt_version="1"
        )

    @property
    def provider_calls(self) -> int:
        if self.kind == "claude":
            return len(self.fake.messages.calls)
        return int(self.fake.models.generate_content.call_count)

    @property
    def spent_by_one_reply(self) -> float:
        """USD one fake reply is priced at (what the ledger gains per call)."""
        model = _HAIKU if self.kind == "claude" else self.settings.gemini.model
        return price_call(
            model,
            self.settings,
            input_tokens=_IN,
            cached_tokens=0,
            output_tokens=_OUT,
            on=_TODAY,
        )


def _rig(
    kind: str,
    tmp_path: Path,
    *,
    ceiling: float,
    ledger_usd: float,
    guarded: bool,
    outcomes: list[object] | None = None,
) -> Rig:
    ledger = CostLedger(tmp_path / "ledger.json")
    if ledger_usd:
        ledger.add(ledger_usd, thresholds=[])
    if kind == "claude":
        base = _settings(str(tmp_path), total_usd_ceiling=ceiling)
        fake: Any = _FakeAnthropic(
            *(outcomes or [_message(_VALID_MARK, input_tokens=_IN, output_tokens=_OUT)] * 8)
        )
        clients: dict[str, Any] = {"_genai_client": MagicMock(), "_anthropic_client": fake}
    else:
        gem = make_settings(str(tmp_path))
        base = gem.model_copy(
            update={"gemini": gem.gemini.model_copy(update={"total_usd_ceiling": ceiling})}
        )
        fake = fake_genai_client()
        fake.models.generate_content.return_value = mock_response(
            '{"value": "x"}', prompt=_IN, candidates=_OUT
        )
        clients = {"_genai_client": fake}
    if guarded:
        client: GeminiClient = SmokeGuardClient(
            base,
            ledger=ledger,
            ceiling_usd=ceiling,
            default_cache_mode="bypass",
            offline=True,
            **clients,
        )
    else:
        client = GeminiClient(base, ledger=ledger, default_cache_mode="bypass", **clients)
    return Rig(client, ledger, base, kind, fake)


def _estimate(kind: str, tmp_path: Path) -> float:
    """The guard's worst case for ``Rig.make_call``'s request, read off a refusal.

    The ceiling is a hair above an empty ledger, so production's own check passes and
    only the harness guard can refuse.
    """
    probe = _rig(kind, tmp_path / "probe", ceiling=1e-9, ledger_usd=0.0, guarded=True)
    with pytest.raises(CostCeilingError):
        probe.make_call()
    assert isinstance(probe.client, SmokeGuardClient)
    (refusal,) = probe.client.refusals
    return refusal.estimate_usd


KINDS = pytest.mark.parametrize("kind", ["claude", "gemini"])
#: The harness guard is Claude only: a Gemini request is refused outright (test_p2_*).
CLAUDE = pytest.mark.parametrize("kind", ["claude"])


# --------------------------------------------------------------------------------------
# Production ceiling: ledger >= ceiling refuses; below it, anything is allowed.
# --------------------------------------------------------------------------------------


@KINDS
@pytest.mark.parametrize("over", [0.0, 0.25])
def test_production_refuses_at_or_above_the_ceiling_without_calling(
    kind: str, over: float, tmp_path: Path
) -> None:
    rig = _rig(kind, tmp_path, ceiling=4.30517607, ledger_usd=4.30517607 + over, guarded=False)
    with pytest.raises(CostCeilingError, match="USD ceiling"):
        rig.make_call()
    assert rig.provider_calls == 0
    assert rig.ledger.total() == pytest.approx(4.30517607 + over)


@KINDS
def test_production_has_no_estimate_so_one_call_can_overshoot(kind: str, tmp_path: Path) -> None:
    """Just below the ceiling the call goes through and ends above it; the next is refused."""
    ceiling = 4.30517607
    rig = _rig(kind, tmp_path, ceiling=ceiling, ledger_usd=ceiling - 0.00001, guarded=False)
    rig.make_call("first")
    assert rig.provider_calls == 1
    # The ledger holds the priced reply, and now sits above the ceiling.
    assert rig.ledger.total() == pytest.approx(ceiling - 0.00001 + rig.spent_by_one_reply)
    assert rig.ledger.total() > ceiling
    with pytest.raises(CostCeilingError):
        rig.make_call("second")
    assert rig.provider_calls == 1


@KINDS
def test_production_allows_a_call_when_headroom_is_far_below_its_cost(
    kind: str, tmp_path: Path
) -> None:
    """The contrast the harness guard exists for: same state, the plain client calls."""
    ceiling = 4.30517607
    rig = _rig(kind, tmp_path, ceiling=ceiling, ledger_usd=ceiling - 0.001, guarded=False)
    rig.make_call()
    assert rig.provider_calls == 1


def test_refusal_assertions_go_red_when_the_production_guard_is_disabled(
    tmp_path: Path,
) -> None:
    """With ``_check_cost_ceiling`` a no-op, the call the refusal tests forbid goes through."""
    rig = _rig("claude", tmp_path, ceiling=1.0, ledger_usd=5.0, guarded=False)
    with patch.object(GeminiClient, "_check_cost_ceiling", lambda self: None):
        rig.make_call()
    assert rig.provider_calls == 1  # the refusal tests assert 0 here and would fail


# --------------------------------------------------------------------------------------
# Harness guard: ledger + in flight + worst case of this attempt >= ceiling refuses.
# --------------------------------------------------------------------------------------


@CLAUDE
def test_harness_guard_refuses_when_the_worst_case_would_reach_the_ceiling(
    kind: str, tmp_path: Path
) -> None:
    """Same state as the production test above (0.001 of headroom), but now refused."""
    ceiling = 4.30517607
    estimate = _estimate(kind, tmp_path)
    assert estimate > 0.001
    rig = _rig(kind, tmp_path / "g", ceiling=ceiling, ledger_usd=ceiling - 0.001, guarded=True)
    with pytest.raises(CostCeilingError, match="Smoke guard"):
        rig.make_call()
    assert rig.provider_calls == 0
    assert isinstance(rig.client, SmokeGuardClient)
    (refusal,) = rig.client.refusals
    assert refusal.estimate_usd == pytest.approx(estimate)
    assert refusal.ledger_usd == pytest.approx(ceiling - 0.001)
    assert rig.ledger.total() == pytest.approx(ceiling - 0.001)  # nothing was spent


@CLAUDE
def test_harness_guard_boundary_is_ledger_plus_estimate_reaching_the_ceiling(
    kind: str, tmp_path: Path
) -> None:
    estimate = _estimate(kind, tmp_path)
    ledger_usd = 2.80517607
    at = _rig(
        kind, tmp_path / "at", ceiling=ledger_usd + estimate, ledger_usd=ledger_usd, guarded=True
    )
    with pytest.raises(CostCeilingError):
        at.make_call()
    assert at.provider_calls == 0
    above = _rig(
        kind,
        tmp_path / "above",
        ceiling=ledger_usd + estimate + 0.001,
        ledger_usd=ledger_usd,
        guarded=True,
    )
    above.make_call()
    assert above.provider_calls == 1
    assert isinstance(above.client, SmokeGuardClient)
    assert above.client.refusals == []


@CLAUDE
def test_harness_guard_stops_before_the_ledger_can_cross_the_ceiling(
    kind: str, tmp_path: Path
) -> None:
    """Headroom for one worst case plus 2.5 replies: exactly three calls, then a refusal."""
    estimate = _estimate(kind, tmp_path)
    reply = _rig(kind, tmp_path / "cost", ceiling=1.0, ledger_usd=0.0, guarded=False)
    cost = reply.spent_by_one_reply
    ledger_usd = 2.80517607
    ceiling = ledger_usd + estimate + 2.5 * cost
    rig = _rig(kind, tmp_path / "g", ceiling=ceiling, ledger_usd=ledger_usd, guarded=True)
    done = 0
    with pytest.raises(CostCeilingError, match="Smoke guard"):
        for i in range(10):
            rig.make_call(f"call {i}")
            done += 1
            assert rig.ledger.total() < ceiling
    assert done == 3
    assert rig.provider_calls == 3
    assert rig.ledger.total() == pytest.approx(ledger_usd + 3 * cost)
    assert rig.ledger.total() < ceiling


def test_harness_guard_rechecks_the_schema_correction_call(tmp_path: Path) -> None:
    """Production re-sends after a validation failure with no ceiling check; the guard checks."""
    estimate = _estimate("claude", tmp_path)
    ledger_usd = 2.80517607
    # Room for the first attempt's worst case, but not for a second one after the first is paid.
    ceiling = ledger_usd + estimate + 0.0001
    bad = _message("not json", input_tokens=_IN, output_tokens=_OUT)
    good = _message(_VALID_MARK, input_tokens=_IN, output_tokens=_OUT)

    plain = _rig(
        "claude",
        tmp_path / "plain",
        ceiling=ceiling,
        ledger_usd=ledger_usd,
        guarded=False,
        outcomes=[bad, good],
    )
    plain.make_call()
    assert plain.provider_calls == 2  # production sends the correction without re-checking

    guarded = _rig(
        "claude",
        tmp_path / "guarded",
        ceiling=ceiling,
        ledger_usd=ledger_usd,
        guarded=True,
        outcomes=[bad, good],
    )
    with pytest.raises(CostCeilingError, match="Smoke guard"):
        guarded.make_call()
    assert guarded.provider_calls == 1
    assert guarded.ledger.total() < ceiling


def test_harness_guard_releases_its_reservation_after_a_transient_failure(
    tmp_path: Path,
) -> None:
    good = _message(_VALID_MARK, input_tokens=_IN, output_tokens=_OUT)
    rig = _rig(
        "claude",
        tmp_path,
        ceiling=10.0,
        ledger_usd=0.0,
        guarded=True,
        outcomes=[_status_error(529), good],
    )
    rig.make_call()
    assert rig.provider_calls == 2  # one failed attempt, one retry
    assert isinstance(rig.client, SmokeGuardClient)
    assert rig.client.attempts == 2
    assert rig.client._guard_reserved == pytest.approx(0.0)


class _BlockingMessages(_FakeMessages):
    """A fake whose reply waits, so a second attempt can start while the first is in flight."""

    def __init__(self, outcomes: list[object]) -> None:
        super().__init__(outcomes)
        self.entered = threading.Event()
        self.release = threading.Event()

    def _next(self) -> object:
        self.entered.set()
        assert self.release.wait(timeout=10)
        return super()._next()


def test_harness_guard_counts_attempts_in_flight(tmp_path: Path) -> None:
    """Headroom for one worst case: a second attempt started mid-flight is refused."""
    estimate = _estimate("claude", tmp_path)
    ledger_usd = 2.80517607
    rig = _rig(
        "claude",
        tmp_path / "g",
        ceiling=ledger_usd + 1.5 * estimate,
        ledger_usd=ledger_usd,
        guarded=True,
    )
    blocking = _BlockingMessages([_message(_VALID_MARK, input_tokens=_IN, output_tokens=_OUT)] * 4)
    rig.fake.messages = blocking
    first_error: list[BaseException] = []

    def first() -> None:
        try:
            rig.make_call("first")
        except BaseException as exc:  # reported to the main thread below
            first_error.append(exc)

    thread = threading.Thread(target=first)
    thread.start()
    try:
        assert blocking.entered.wait(timeout=10)
        # The first attempt holds the headroom; nothing is in the ledger yet.
        assert rig.ledger.total() == pytest.approx(ledger_usd)
        with pytest.raises(CostCeilingError, match="Smoke guard"):
            rig.make_call("second")
    finally:
        blocking.release.set()
        thread.join(timeout=10)
    assert first_error == []
    assert len(blocking.calls) == 1
    assert isinstance(rig.client, SmokeGuardClient)
    assert rig.client._guard_reserved == pytest.approx(0.0)
    (refusal,) = rig.client.refusals
    assert refusal.reserved_usd == pytest.approx(estimate, abs=1e-5)


# --------------------------------------------------------------------------------------
# Required guard properties (2026-12-04 brief): each was seen red on the chars/3 guard.
# --------------------------------------------------------------------------------------

#: claude-haiku-5-5 USD per 1k tokens, from the claude-api skill and pricing.py (they agree).
_T1_WRITE_5M, _T1_OUT = 0.000125, 0.000500
_T2_WRITE_5M, _T2_OUT = 0.000625, 0.002500
_BINDER_CAP = 32_768


def _png(seed: int) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 90), (seed % 256, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _probe_estimate(tmp_path: Path, *, pages: int = 0, user_prompt: str = "u") -> float:
    """The guard's reservation for one binder attempt, read off a refusal (nothing sent)."""
    rig = _rig("claude", tmp_path, ceiling=1e-9, ledger_usd=0.0, guarded=True)
    with pytest.raises(CostCeilingError):
        rig.client.generate_structured(
            system_prompt="s",
            user_prompt=user_prompt,
            response_schema=AIMarkResponse,
            prompt_version="1",
            model=_HAIKU,
            task_tag="binding_second_read",
            image_parts=[_png(i) for i in range(pages)] or None,
        )
    assert rig.provider_calls == 0
    assert isinstance(rig.client, SmokeGuardClient)
    (refusal,) = rig.client.refusals
    return float(refusal.estimate_usd)


def test_p1_haiku_request_whose_bound_crosses_100k_is_reserved_at_tier_2(tmp_path: Path) -> None:
    """21 pages can bill 21 x 4,784 image tokens: over 100k, so every token at tier-2 rates."""
    estimate = _probe_estimate(tmp_path, pages=21)
    floor = 100_001 / 1000 * _T2_WRITE_5M + _BINDER_CAP / 1000 * _T2_OUT
    assert estimate >= floor


def test_p1_small_haiku_request_stays_at_tier_1(tmp_path: Path) -> None:
    """One page and a short prompt: the bound is well under 100k, so tier-1 rates."""
    estimate = _probe_estimate(tmp_path, pages=1)
    assert estimate < _BINDER_CAP / 1000 * _T2_OUT  # tier-2 output alone would exceed this
    assert estimate >= _BINDER_CAP / 1000 * _T1_OUT


def test_p1_text_is_bounded_by_utf8_bytes_not_chars_over_3(tmp_path: Path) -> None:
    """A token is at least one byte, so bytes bound tokens; chars/3 does not (here 6x under)."""
    text = "é" * 30_000  # 30k chars, 60k UTF-8 bytes
    estimate = _probe_estimate(tmp_path, user_prompt=text)
    assert estimate >= 60_000 / 1000 * _T1_WRITE_5M + _BINDER_CAP / 1000 * _T1_OUT


def test_p3_an_attempt_with_no_usage_is_charged_its_full_reservation(tmp_path: Path) -> None:
    """A timeout returns no usage: the guard books the reservation, so the retry is refused."""
    import anthropic
    import httpx2

    estimate = _estimate("claude", tmp_path)
    ledger_usd = 2.80517607
    timeout = anthropic.APITimeoutError(
        request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    good = _message(_VALID_MARK, input_tokens=_IN, output_tokens=_OUT)
    rig = _rig(
        "claude",
        tmp_path / "g",
        ceiling=ledger_usd + 1.5 * estimate,
        ledger_usd=ledger_usd,
        guarded=True,
        outcomes=[timeout, good, good, good],
    )
    with pytest.raises(CostCeilingError, match="Smoke guard"):
        rig.make_call()
    assert rig.provider_calls == 1  # the transient retry was refused, never sent
    assert rig.ledger.total() == pytest.approx(ledger_usd + estimate)
    assert rig.ledger.total() < rig.client.ceiling_usd  # type: ignore[attr-defined]


def test_p2_a_client_with_sdk_retries_is_refused(tmp_path: Path) -> None:
    """SDK automatic retries would bypass every reservation: such a client is never used."""
    import anthropic

    ledger = CostLedger(tmp_path / "ledger.json")
    sdk = anthropic.Anthropic(api_key="test-key-not-real", max_retries=2)
    with pytest.raises(ValueError, match="max_retries"):
        SmokeGuardClient(
            _settings(str(tmp_path)),
            ledger=ledger,
            ceiling_usd=1.0,
            _genai_client=MagicMock(),
            _anthropic_client=sdk,
        )


def test_p2_gemini_models_are_refused_outright(tmp_path: Path) -> None:
    """The smoke run is Claude only; a Gemini request is refused however much room is left."""
    rig = _rig("gemini", tmp_path, ceiling=100.0, ledger_usd=0.0, guarded=True)
    with pytest.raises(CostCeilingError, match="Smoke guard"):
        rig.make_call()
    assert rig.provider_calls == 0


# --------------------------------------------------------------------------------------
# The bound, the rates and the request-level wrapper, unit by unit.
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("model", [_HAIKU, "claude-sonnet-5-5"])
def test_guard_rates_are_never_below_the_repo_table(model: str) -> None:
    row, mine = CLAUDE_PRICING[model], model_rates(model)
    assert mine.tier1.input >= row.input and mine.tier1.output >= row.output
    assert mine.tier1.write_5m >= (row.cache_write_5m or 0)
    assert mine.tier1.write_1h >= (row.cache_write_1h or 0)
    if row.tier2 is not None:
        assert mine.tier2 is not None and mine.tier_threshold_tokens is not None
        assert mine.tier_threshold_tokens <= (row.tier_threshold_tokens or 0)
        assert mine.tier2.input >= row.tier2.input and mine.tier2.output >= row.tier2.output
        assert mine.tier2.write_1h >= (row.tier2.cache_write_1h or 0)


def test_haiku_tier_line_is_exactly_100k_of_production_s_worst_reading() -> None:
    """Production can total a prompt twice (read + write): tier 2 once 2 x the bound passes 100k."""
    at = reservation_usd(_HAIKU, Bound(50_000, 1_000, 0, False))
    over = reservation_usd(_HAIKU, Bound(50_001, 1_000, 0, False))
    # Tier 1: B at max(input, read) + B at the dearest (1-hour) write.
    assert at == (pytest.approx(50_000 / 1000 * (0.0001 + 0.0002) + 1_000 / 1000 * _T1_OUT), 1)
    assert over == (pytest.approx(50_001 / 1000 * (0.0005 + 0.001) + 1_000 / 1000 * _T2_OUT), 2)
    # The TTL the request asked for does not matter: the 1-hour write is always priced.
    assert reservation_usd(_HAIKU, Bound(50_001, 1_000, 0, True)) == over


def test_a_real_reply_over_100k_is_priced_at_tier_2_and_stays_under_its_bound() -> None:
    """Usage over the line (reads and writes count toward it) costs tier 2; the bound covers it."""
    kwargs = {
        "model": _HAIKU,
        "max_tokens": _BINDER_CAP,
        "system": [{"type": "text", "text": "s" * 1_000}],
        "messages": [
            {
                "role": "user",
                "content": [{"type": "image", "source": {"type": "file", "file_id": "f"}}] * 20,
            }
        ],
    }
    bound = request_bound(kwargs)
    assert bound.images == 20 and bound.input_tokens > 20 * IMAGE_TOKEN_CAP
    reserved, tier = reservation_usd(_HAIKU, bound)
    assert tier == 2
    worst_reply = _message(
        "{}",
        input_tokens=1,
        cache_read=50_000,
        cache_write=bound.input_tokens - 50_001,
        output_tokens=_BINDER_CAP,
    ).usage
    cost = usage_usd(_HAIKU, worst_reply)
    assert cost is not None
    assert cost > (bound.input_tokens / 1000) * 0.0005  # tier-2 pricing applied
    assert cost <= reserved


def test_bound_refuses_what_it_cannot_size() -> None:
    from scripts.mall_smoke.guard import Unboundable

    base = {"model": _HAIKU, "max_tokens": 10, "messages": [{"role": "user", "content": "x"}]}
    request_bound(base)
    with pytest.raises(Unboundable):
        request_bound({**base, "tools": [{"type": "code_execution_20250825"}]})
    with pytest.raises(Unboundable):
        request_bound({**base, "max_tokens": None})
    doc = {"type": "document", "source": {"type": "base64", "data": "x"}}
    with pytest.raises(Unboundable):
        request_bound({**base, "messages": [{"role": "user", "content": [doc]}]})
    assert request_bound(base).input_tokens >= REQUEST_OVERHEAD_TOKENS


def _wrap(inner: Any, guard: SpendGuard) -> GuardedAnthropic:
    """The wrapper on an in-memory fake: offline, since nothing here touches a network."""
    return GuardedAnthropic(inner, guard, offline=True)


def _guard(tmp_path: Path, ceiling: float) -> SpendGuard:
    return SpendGuard(ledger=CostLedger(tmp_path / "l.json"), ceiling_usd=ceiling, start_usd=0.0)


_KW = {"model": _HAIKU, "max_tokens": 1_000, "messages": [{"role": "user", "content": "hi"}]}


def test_streamed_attempt_without_a_final_message_is_charged_in_full(tmp_path: Path) -> None:
    guard = _guard(tmp_path, 10.0)
    fake = _FakeAnthropic(_message("{}"))
    client = _wrap(fake, guard)
    with client.messages.stream(**_KW):
        pass  # the stream ended without get_final_message: no usage seen
    (attempt,) = guard.attempts
    assert attempt.actual_usd is None
    assert attempt.charged_usd == pytest.approx(attempt.reserved_usd)
    assert guard.ledger.total() == pytest.approx(attempt.reserved_usd)
    assert guard.reserved_usd == pytest.approx(0.0)


def test_streamed_attempt_with_usage_is_charged_its_cost(tmp_path: Path) -> None:
    guard = _guard(tmp_path, 10.0)
    client = _wrap(_FakeAnthropic(_message("{}", input_tokens=10, output_tokens=5)), guard)
    with client.messages.stream(**_KW) as stream:
        stream.get_final_message()
    (attempt,) = guard.attempts
    assert attempt.charged_usd == pytest.approx((10 * 0.0001 + 5 * 0.0005) / 1000)
    assert guard.ledger.total() == 0.0  # production records a reply's cost, not the guard


def test_count_tokens_and_unknown_endpoints_never_reach_the_sdk(tmp_path: Path) -> None:
    import anthropic

    fake = _FakeAnthropic()
    client = _wrap(fake, _guard(tmp_path, 10.0))
    with pytest.raises(anthropic.APIConnectionError):
        client.messages.count_tokens(**_KW)
    assert fake.messages.count_calls == []
    with pytest.raises(AttributeError):
        _ = client.beta
    with pytest.raises(AttributeError):
        _ = client.messages.batches


def test_refusal_happens_before_the_sdk_is_called(tmp_path: Path) -> None:
    fake = _FakeAnthropic(_message("{}"))
    guard = _guard(tmp_path, 1e-6)
    client = _wrap(fake, guard)
    with pytest.raises(CostCeilingError, match="Smoke guard"):
        client.messages.create(**_KW)
    assert fake.messages.calls == []
    assert guard.reserved_usd == 0.0


def test_a_reply_over_its_bound_trips_the_guard(tmp_path: Path) -> None:
    guard = _guard(tmp_path, 10.0)
    huge = _message("{}", input_tokens=10, output_tokens=50_000)  # far over max_tokens=1000
    client = _wrap(_FakeAnthropic(huge, _message("{}")), guard)
    client.messages.create(**_KW)
    assert guard.tripped is not None
    with pytest.raises(CostCeilingError, match="tripped"):
        client.messages.create(**_KW)


# --------------------------------------------------------------------------------------
# Guard vs production pricing (live run 2026-12-04, paper 0625_s19_21, first legacy call).
#
# One reply, two prices: production recorded input 132,284 (2 uncached + 66,141 cache read
# + 66,141 1-hour write, read off ``usage.cache_creation``) = $0.0901 at tier 2; the guard
# summed the top-level fields (74,521 tokens, tier 1) = $0.0065 and did not trip. The guard
# must never price a reply below production does, whichever fields are right.
# --------------------------------------------------------------------------------------

#: What ``gemini_call`` logged for that reply: usd_cost=0.090092.
_OBSERVED_PRODUCTION_USD = 0.090092
#: The request it answered: 16 pages, the binder cap, the bound the guard computed for it.
_OBSERVED_BOUND = Bound(96_002, _BINDER_CAP, 16, False)


def _observed_reply(created_top_level: int | None = 8_378) -> Any:
    """The live usage: production's fields exactly; top-level creation is not logged anywhere.

    8,378 is what makes the guard's logged 74,521 add up (2 + 66,141 + 8,378); 0 and 66,141 are
    the other readings the evidence allows.
    """
    return _message(
        "{}",
        input_tokens=2,
        cache_read=66_141,
        cache_write=created_top_level if created_top_level is not None else 0,
        output_tokens=8_257,
        thinking_tokens=4_792,
        cache_write_5m=0,
        cache_write_1h=66_141,
    )


def _production_usd(message: Any) -> float:
    """Production's price for ``message``: ``_usage_of`` into ``row_cost``, as ``_record_spend``."""
    u = _usage_of(message)
    row = claude_row(_HAIKU)
    assert row is not None
    return row_cost(
        row,
        input_tokens=u.input_tokens,
        cached_tokens=u.cached_tokens,
        output_tokens=u.output_tokens,
        cache_write_5m_tokens=u.cache_write_5m_tokens,
        cache_write_1h_tokens=u.cache_write_1h_tokens,
    )


def test_the_observed_reply_reproduces_production_s_logged_price() -> None:
    assert _production_usd(_observed_reply()) == pytest.approx(_OBSERVED_PRODUCTION_USD, abs=1e-6)


@pytest.mark.parametrize("created_top_level", [8_378, 0, 66_141])
def test_the_observed_reply_is_charged_at_least_what_production_prices_it(
    created_top_level: int,
) -> None:
    reply = _observed_reply(created_top_level)
    cost = usage_usd(_HAIKU, reply.usage)
    assert cost is not None
    assert cost >= _production_usd(reply)
    assert cost >= 0.0900


def test_the_observed_reply_trips_a_guard_that_reserved_less_and_is_booked_in_full(
    tmp_path: Path,
) -> None:
    """Streamed like production (max_tokens > 21,333); a small reservation is exceeded."""
    guard = _guard(tmp_path, 10.0)
    client = _wrap(_FakeAnthropic(_observed_reply(), _message("{}")), guard)
    with client.messages.stream(**_KW) as stream:
        stream.get_final_message()
    (attempt,) = guard.attempts
    assert attempt.charged_usd is not None and attempt.charged_usd >= 0.0900
    assert guard.spent_usd >= 0.0900
    assert guard.tripped is not None
    with pytest.raises(CostCeilingError, match="tripped"):
        client.messages.create(**_KW)


@pytest.mark.parametrize("created_top_level", [8_378, 0, 66_141])
def test_the_reservation_for_the_observed_request_covers_the_observed_reply(
    tmp_path: Path, created_top_level: int
) -> None:
    """16 pages / 32,768 output: the reservation must be tier 2 and at least production's price."""
    reserved, tier = reservation_usd(_HAIKU, _OBSERVED_BOUND)
    assert tier == 2
    assert reserved >= _production_usd(_observed_reply(created_top_level))
    # So settling that reply under that reservation neither trips the guard nor under-charges.
    guard = _guard(tmp_path, 10.0)
    kwargs = {
        "model": _HAIKU,
        "max_tokens": _BINDER_CAP,
        "messages": [
            {
                "role": "user",
                "content": [{"type": "image", "source": {"type": "file", "file_id": "f"}}] * 16,
            }
        ],
    }
    attempt = guard.reserve(kwargs)
    assert attempt.tier == 2 and attempt.images == 16
    guard.settle(attempt, _observed_reply(created_top_level).usage)
    assert attempt.charged_usd is not None and attempt.charged_usd >= 0.0900
    assert guard.tripped is None


def test_a_prompt_counted_once_as_read_and_once_as_written_is_reserved_for() -> None:
    """Worst case production can compute: the whole bounded prompt read AND written (2x)."""
    bound = Bound(60_000, 1_000, 0, False)  # under the tier line alone, over it counted twice
    reply = _message(
        "{}",
        input_tokens=1,
        cache_read=bound.input_tokens - 1,
        cache_write=0,
        output_tokens=bound.output_tokens,
        cache_write_5m=0,
        cache_write_1h=bound.input_tokens,
    )
    reserved, tier = reservation_usd(_HAIKU, bound)
    assert _production_usd(reply) > 0.05  # tier 2 on 120,000 tokens
    assert tier == 2
    assert reserved >= _production_usd(reply)


@pytest.mark.parametrize(
    ("fresh", "read", "top_created", "w5", "w1"),
    [
        (2, 66_141, 8_378, 0, 66_141),  # the observed shape: detail dearer than top level
        (2, 66_141, 66_141, 0, 66_141),  # consistent detail
        (2, 0, 74_519, 74_519, 0),  # a first request: all written, 5 minutes
        (2, 0, 74_519, 0, 74_519),  # a first request: all written, 1 hour
        (2, 70_000, 74_519, 0, 0),  # top level says written, detail says none
        (2, 5_000, 0, 60_000, 60_000),  # detail only, top level silent
        (100_000, 0, 0, 0, 0),  # all uncached
    ],
)
def test_the_charge_is_never_below_either_reading(
    fresh: int, read: int, top_created: int, w5: int, w1: int
) -> None:
    """Production's reading (detail writes) and the top-level reading, whichever is dearer."""
    reply = _message(
        "{}",
        input_tokens=fresh,
        cache_read=read,
        cache_write=top_created,
        output_tokens=3_000,
        cache_write_5m=w5,
        cache_write_1h=w1,
    )
    cost = usage_usd(_HAIKU, reply.usage)
    assert cost is not None
    assert cost >= _production_usd(reply) - 1e-12
    # Top-level reading: the tier its own total falls in; writes by the detail when it adds up
    # to the top-level count, else at the dearest write rate.
    total = fresh + read + top_created
    in_r, cr_r, out_r, w5_r, w1_r = (
        (0.0005, 0.00005, 0.0025, 0.000625, 0.001)
        if total > 100_000
        else (0.0001, 0.00001, 0.0005, 0.000125, 0.0002)
    )
    writes = (
        w5 / 1000 * w5_r + w1 / 1000 * w1_r
        if w5 + w1 == top_created
        else top_created / 1000 * max(w5_r, w1_r)
    )
    top_level = fresh / 1000 * in_r + read / 1000 * cr_r + writes + 3 * out_r
    assert cost >= top_level - 1e-12


def test_a_settled_attempt_keeps_the_raw_usage_fields_and_flags_a_mismatch(tmp_path: Path) -> None:
    """The next live run records both readings, so one reply settles which count is right."""
    guard = _guard(tmp_path, 10.0)
    attempt = guard.reserve(_KW)
    guard.settle(attempt, _observed_reply().usage)
    assert attempt.usage_mismatch is True  # detail writes 66,141 vs top-level creation 8,378
    assert attempt.reported_input_tokens == 2 + 66_141 + 8_378
    assert attempt.production_input_tokens == 132_284
    assert attempt.usage_raw == {
        "input_tokens": 2,
        "cache_read_input_tokens": 66_141,
        "cache_creation_input_tokens": 8_378,
        "output_tokens": 8_257,
        "cache_creation.ephemeral_5m_input_tokens": 0,
        "cache_creation.ephemeral_1h_input_tokens": 66_141,
    }
