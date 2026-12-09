"""B10 spend control: the $15 cap and the four step stops. Free: no network, no database.

Owner decision 116 (2026-12-08), Q3: B10 may spend $15 in total, on its own ledger, through
Claude Haiku on the local magpie gateway only. The lead's stops are cumulative: S1 $1.00,
S2 $4.50, S3 $8.60, S4 $14.20. The run halts at each and goes on only when started again with
that stop's own ``--confirm-step``.

Every guard here has a test that goes red when the guard is broken (shown by the mutation runs
in the commit message, not by these tests alone).
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import anthropic
import pytest

from lemely.io.cost_ledger import CostLedger
from lemely.runtime.errors import CostCeilingError
from scripts.synthcap.mall.guard import GuardedAnthropic, SpendGuard
from scripts.synthcap.mall.spend_ledger import (
    ALLOWED_MODEL,
    LEDGER_PATH,
    PROGRAM_CAP_USD,
    STEP_STOPS,
    CapExceeded,
    DurableLedger,
    LedgerError,
    ModelRefused,
    StepStop,
)
from tests.test_anthropic_adapter import _FakeAnthropic, _message, _status_error

#: The first line of the real ledger (``synthcap/ledger.jsonl``), as the lead initialised it.
REAL_INIT_LINE = {
    "kind": "init",
    "caps": {"claude-haiku-5-5": 15.0},
    "total_cap": 15.0,
    "authority": "owner decision 116 (2026-12-08), Q3: B10 gets new money, a separate $15 cap",
    "ts": "2026-12-08T18:01:49",
}
_KW: dict[str, Any] = {
    "model": ALLOWED_MODEL,
    "max_tokens": 1_000,
    "messages": [{"role": "user", "content": "hi"}],
}


def _ledger(
    tmp_path: Path,
    *,
    stops: tuple[tuple[str, float], ...] = STEP_STOPS,
    cap: float = PROGRAM_CAP_USD,
) -> DurableLedger:
    ledger = DurableLedger(tmp_path / "ledger.jsonl", cap, stops)
    ledger.init()
    return ledger


def _lines(ledger: DurableLedger) -> list[dict[str, Any]]:
    return [json.loads(x) for x in ledger.path.read_text(encoding="utf-8").splitlines()]


def _spend_to(ledger: DurableLedger, usd: float) -> None:
    """Commit exactly ``usd`` in total with reservations that settle at their reserved amount."""
    gap = usd - ledger.committed_usd()
    assert gap >= -1e-9
    if gap > 1e-9:
        rid = ledger.reserve(ALLOWED_MODEL, gap, tag="walk")
        ledger.settle(rid, gap, note="walk")


# --------------------------------------------------------------------------------------
# The $15 cap
# --------------------------------------------------------------------------------------


def test_the_stops_are_the_leads_cumulative_figures() -> None:
    assert STEP_STOPS == (("S1", 1.00), ("S2", 4.50), ("S3", 8.60), ("S4", 14.20))
    assert PROGRAM_CAP_USD == 15.0
    assert ALLOWED_MODEL == "claude-haiku-5-5"
    assert str(LEDGER_PATH) == "/home/sico/.cache/lemely-synth/scratch/synthcap/ledger.jsonl"


def test_the_cap_cannot_be_set_above_fifteen(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="approved"):
        DurableLedger(tmp_path / "l.jsonl", 15.01)
    with pytest.raises(ValueError, match="stops"):
        DurableLedger(tmp_path / "l.jsonl", 15.0, (("S1", 16.0),))  # a stop over the cap


def test_the_ledger_refuses_any_reservation_past_the_cap(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, stops=())  # no stops: the cap alone
    size = ledger.path.stat().st_size
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, 15.001)  # one tenth of a cent over, in one reservation
    assert ledger.path.stat().st_size == size  # a refusal writes nothing
    ledger.reserve(ALLOWED_MODEL, 10.0)
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, 5.001)  # two reservations together pass the cap
    ledger.reserve(ALLOWED_MODEL, 5.0)  # exactly to the cap is allowed
    assert ledger.committed_usd() == pytest.approx(15.0, abs=1e-9)
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, 0.0001)  # nothing more fits


def test_a_hold_counts_against_the_cap_until_it_settles_lower(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, stops=())
    first = ledger.reserve(ALLOWED_MODEL, 14.0)
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, 2.0)  # the in-flight hold is committed
    ledger.settle(first, 0.25)  # the reply proved a small charge
    ledger.reserve(ALLOWED_MODEL, 2.0)


def test_a_crash_between_reserve_and_settle_keeps_the_hold(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, stops=())
    ledger.reserve(ALLOWED_MODEL, 14.5)  # the process dies here: no settle line
    again = DurableLedger(ledger.path, 15.0, ())  # a later process
    assert again.committed_usd() == pytest.approx(14.5)
    with pytest.raises(CapExceeded):
        again.reserve(ALLOWED_MODEL, 1.0)


def test_the_cap_holds_under_concurrent_reservations(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, stops=())
    barrier = threading.Barrier(12)

    def one(_: int) -> bool:
        barrier.wait()
        try:
            DurableLedger(ledger.path, 15.0, ()).reserve(ALLOWED_MODEL, 2.0)
        except CapExceeded:
            return False
        return True

    with ThreadPoolExecutor(12) as pool:
        won = sum(pool.map(one, range(12)))
    assert won == 7  # 7 x $2 = $14; an eighth would pass $15
    assert ledger.committed_usd() == pytest.approx(14.0)


@pytest.mark.parametrize(
    "model", ["claude-sonnet-5-5", "gemini-3.8-flash", "claude/claude-haiku-5-5"]
)
def test_the_ledger_refuses_any_model_but_haiku(tmp_path: Path, model: str) -> None:
    ledger = _ledger(tmp_path)
    size = ledger.path.stat().st_size
    with pytest.raises(ModelRefused):
        ledger.reserve(model, 0.1)
    assert ledger.path.stat().st_size == size


@pytest.mark.parametrize("amount", [0.0, -1.0, float("nan"), float("inf")])
def test_a_reservation_must_be_a_positive_finite_amount(tmp_path: Path, amount: float) -> None:
    with pytest.raises(CapExceeded):
        _ledger(tmp_path).reserve(ALLOWED_MODEL, amount)


@pytest.mark.parametrize("bad_tail", ["{not json}\n", '{"kind": "reserve"', '{"no_kind": 1}\n'])
def test_an_unreadable_ledger_fails_closed(tmp_path: Path, bad_tail: str) -> None:
    ledger = _ledger(tmp_path)
    with ledger.path.open("a", encoding="utf-8") as fh:
        fh.write(bad_tail)
    with pytest.raises(LedgerError):
        ledger.reserve(ALLOWED_MODEL, 0.1)


def test_a_missing_or_headless_ledger_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(LedgerError):
        DurableLedger(tmp_path / "none.jsonl").reserve(ALLOWED_MODEL, 0.1)
    headless = tmp_path / "headless.jsonl"
    headless.write_text(json.dumps({"kind": "reserve", "id": "x", "model": "m", "usd": 1}) + "\n")
    with pytest.raises(LedgerError):
        DurableLedger(headless).reserve(ALLOWED_MODEL, 0.1)


def test_the_real_ledgers_first_line_is_accepted_and_its_cap_binds(tmp_path: Path) -> None:
    path = tmp_path / "real.jsonl"
    path.write_text(json.dumps(REAL_INIT_LINE) + "\n", encoding="utf-8")
    ledger = DurableLedger(path)
    ledger.init()  # idempotent: the existing first line is kept as it is
    assert _lines(ledger) == [REAL_INIT_LINE]
    assert ledger.committed_usd() == 0.0
    assert ledger.status()["cap_usd"] == 15.0
    # A file whose own first line caps lower wins over the constructor's $15.
    lower = {**REAL_INIT_LINE, "total_cap": 3.0}
    path.write_text(json.dumps(lower) + "\n", encoding="utf-8")
    low = DurableLedger(path, 15.0, ())
    with pytest.raises(CapExceeded):
        low.reserve(ALLOWED_MODEL, 3.01)


# --------------------------------------------------------------------------------------
# The four step stops
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("step", "stop"), STEP_STOPS)
def test_the_run_halts_at_each_stop_and_goes_on_only_with_its_own_confirmation(
    tmp_path: Path, step: str, stop: float
) -> None:
    ledger = _ledger(tmp_path)
    index = [name for name, _ in STEP_STOPS].index(step)
    for name, earlier in STEP_STOPS[:index]:  # walk through every earlier stop, confirming each
        _spend_to(ledger, earlier)
        with pytest.raises(StepStop) as halted:
            ledger.reserve(ALLOWED_MODEL, 0.01)
        assert halted.value.step == name
        assert ledger.confirm(name) is True
    _spend_to(ledger, stop - 0.01)
    ledger.reserve(ALLOWED_MODEL, 0.01)  # up to the stop itself is allowed
    assert ledger.committed_usd() == pytest.approx(stop)
    with pytest.raises(StepStop, match=f"--confirm-step {step}") as halted:
        ledger.reserve(ALLOWED_MODEL, 0.01)  # one cent past it halts
    assert halted.value.step == step
    assert [e["kind"] for e in _lines(ledger) if e.get("step") == step] == ["halt"]
    size = ledger.path.stat().st_size
    with pytest.raises(StepStop):  # a second try still halts, and writes nothing more
        ledger.reserve(ALLOWED_MODEL, 0.01)
    assert ledger.path.stat().st_size == size
    assert ledger.current_stop() == (step, stop)
    assert ledger.confirm(step) is True  # the flag lifts it ...
    next_stop = STEP_STOPS[index + 1][1] if index + 1 < len(STEP_STOPS) else PROGRAM_CAP_USD
    assert ledger.current_stop()[1] == next_stop
    ledger.reserve(ALLOWED_MODEL, 0.01)  # ... and the run goes on


def test_a_confirmation_lifts_one_stop_not_the_next(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _spend_to(ledger, 1.0)
    with pytest.raises(StepStop):
        ledger.reserve(ALLOWED_MODEL, 0.01)
    ledger.confirm("S1")
    _spend_to(ledger, 4.5)  # the run goes on up to S2 ...
    with pytest.raises(StepStop) as halted:
        ledger.reserve(ALLOWED_MODEL, 0.01)
    assert halted.value.step == "S2"  # ... where S1's flag no longer helps
    assert ledger.confirm("S1") is False  # repeating it grants nothing new
    with pytest.raises(StepStop):
        ledger.reserve(ALLOWED_MODEL, 0.01)


def test_a_stop_cannot_be_confirmed_before_the_run_halts_there(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    with pytest.raises(LedgerError, match="not halted"):
        ledger.confirm("S1")  # nothing spent: nothing to confirm
    _spend_to(ledger, 1.0)
    with pytest.raises(StepStop):
        ledger.reserve(ALLOWED_MODEL, 0.01)
    with pytest.raises(LedgerError, match="before S1"):
        ledger.confirm("S2")  # cannot skip S1
    with pytest.raises(LedgerError, match="unknown step"):
        ledger.confirm("S9")
    assert [e["kind"] for e in _lines(ledger)].count("confirm") == 0


def test_after_the_last_stop_only_the_cap_remains(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    for name, stop in STEP_STOPS:
        _spend_to(ledger, stop)
        with pytest.raises(StepStop):
            ledger.reserve(ALLOWED_MODEL, 0.01)
        ledger.confirm(name)
    assert ledger.current_stop() == (None, 15.0)
    _spend_to(ledger, 14.99)
    ledger.reserve(ALLOWED_MODEL, 0.01)  # exactly the $15 cap
    with pytest.raises(CapExceeded) as over:
        ledger.reserve(ALLOWED_MODEL, 0.01)
    assert not isinstance(over.value, StepStop)  # it is the hard cap, not a stop


def test_stops_and_confirmations_are_durable_across_processes(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _spend_to(ledger, 1.0)
    with pytest.raises(StepStop):
        ledger.reserve(ALLOWED_MODEL, 0.01)
    later = DurableLedger(ledger.path)  # a new process reads the same file
    assert later.status()["halted"] == ["S1"] and later.status()["stop_step"] == "S1"
    later.confirm("S1")
    assert DurableLedger(ledger.path).status()["confirmed"] == ["S1"]
    assert DurableLedger(ledger.path).current_stop() == ("S2", 4.5)


def test_a_reservation_in_flight_counts_toward_a_stop(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _spend_to(ledger, 0.5)  # settled: well under S1
    in_flight = ledger.reserve(ALLOWED_MODEL, 0.4)  # sent, no settle line yet: 0.9 committed
    with pytest.raises(StepStop, match="--confirm-step S1") as halted:
        ledger.reserve(ALLOWED_MODEL, 0.2)  # 0.5 settled + 0.4 in flight + 0.2 passes $1.00
    assert halted.value.step == "S1"
    assert ledger.status()["halted"] == ["S1"]
    ledger.reserve(ALLOWED_MODEL, 0.1)  # exactly to the stop is allowed
    assert ledger.committed_usd() == pytest.approx(1.0)
    with pytest.raises(StepStop):  # the stop holds while the call is still in flight
        ledger.reserve(ALLOWED_MODEL, 0.01)
    ledger.settle(in_flight, 0.05)  # the in-flight call finishes cheaper: room opens again
    assert ledger.status()["settled_actual_usd"] == pytest.approx(0.55)
    ledger.reserve(ALLOWED_MODEL, 0.2)


def test_a_stop_is_never_crossed_under_concurrent_reservations(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)  # S1 is $1.00 and nothing is settled: every request is in flight
    barrier = threading.Barrier(12)

    def one(_: int) -> bool:
        barrier.wait()
        try:
            DurableLedger(ledger.path).reserve(ALLOWED_MODEL, 0.3)
        except StepStop:
            return False
        return True

    with ThreadPoolExecutor(12) as pool:
        won = sum(pool.map(one, range(12)))
    assert won == 3  # 3 x $0.30 = $0.90; a fourth would pass $1.00
    assert ledger.committed_usd() == pytest.approx(0.9)
    assert ledger.status()["halted"] == ["S1"]


def test_a_failed_calls_hold_counts_toward_a_stop(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    rid = ledger.reserve(ALLOWED_MODEL, 0.9)
    ledger.settle(rid, None, note="no usable usage")  # kept in full
    with pytest.raises(StepStop):
        ledger.reserve(ALLOWED_MODEL, 0.2)  # 0.9 held + 0.2 > $1.00
    ledger.settle(rid, 0.05, note="proof found afterwards")  # a later line lowers it
    ledger.reserve(ALLOWED_MODEL, 0.2)


# --------------------------------------------------------------------------------------
# The guard on top of the ledger
# --------------------------------------------------------------------------------------


def _guard(tmp_path: Path, durable: DurableLedger | None) -> SpendGuard:
    return SpendGuard(
        ledger=CostLedger(tmp_path / "copy.json"),
        ceiling_usd=1_000.0,
        start_usd=0.0,
        durable=durable,
    )


def test_the_guard_refuses_a_request_past_a_stop_and_sends_nothing(tmp_path: Path) -> None:
    probe = _guard(tmp_path / "probe", _ledger(tmp_path / "probe"))
    GuardedAnthropic(_FakeAnthropic(_message("{}")), probe, offline=True).messages.create(**_KW)
    held = probe.attempts[0].held_usd
    assert held is not None
    # S1 leaves room for one hold and a half: a failed first request keeps its hold, so the
    # second request is past the stop.
    ledger = _ledger(tmp_path, stops=(("S1", held * 1.5),))
    guard = _guard(tmp_path, ledger)
    fake = _FakeAnthropic(_status_error(500), _message("{}"))
    client = GuardedAnthropic(fake, guard, offline=True)
    with pytest.raises(anthropic.InternalServerError):  # sent, failed, its hold stays
        client.messages.create(**_KW)
    with pytest.raises(CostCeilingError, match="step stop S1") as halted:
        client.messages.create(**_KW)
    assert "--confirm-step S1" in str(halted.value)
    assert len(fake.messages.calls) == 1  # the refused request never reached the SDK
    assert ledger.status()["halted"] == ["S1"]
    ledger.confirm("S1")
    # The stop is lifted but the failed request's hold still counts against the $15 cap.
    client.messages.create(**_KW)
    assert len(fake.messages.calls) == 2
