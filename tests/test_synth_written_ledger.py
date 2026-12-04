"""Generation budget reservations persist and fail closed across processes."""

from decimal import Decimal

import pytest

from scripts.synth_written.ledger import BudgetExceeded, SpendLedger


def test_reservation_blocks_exceeding_cap_and_persists(tmp_path):
    path = tmp_path / "ledger.json"
    ledger = SpendLedger(path)
    first = ledger.reserve("gateway", "codex/gpt-6-luna", Decimal("2.25"))
    assert SpendLedger(path).remaining == Decimal("0.75")
    with pytest.raises(BudgetExceeded):
        ledger.reserve("gemini", "gemini-2.5-flash", Decimal("0.76"))
    ledger.settle(first, Decimal("1.00"))
    assert SpendLedger(path).remaining == Decimal("2.00")


def test_ambiguous_attempt_keeps_reservation_and_zero_cost_is_logged(tmp_path):
    ledger = SpendLedger(tmp_path / "ledger.json")
    ledger.reserve("gateway", "codex/gpt-6-luna", Decimal("0"))
    ledger.reserve("gemini", "gemini-2.5-flash", Decimal("0.30"))
    assert ledger.remaining == Decimal("2.70")
    assert len(ledger.entries()) == 2
    assert all(entry["status"] == "reserved" for entry in ledger.entries())


@pytest.mark.parametrize("amount", [Decimal("-1"), Decimal("NaN"), Decimal("Infinity")])
def test_invalid_reservations_fail_closed(tmp_path, amount):
    ledger = SpendLedger(tmp_path / "ledger.json")
    with pytest.raises(ValueError):
        ledger.reserve("gateway", "model", amount)


def test_settlement_cannot_exceed_reservation_or_be_repeated(tmp_path):
    ledger = SpendLedger(tmp_path / "ledger.json")
    reservation = ledger.reserve("gemini", "gemini-2.5-flash", Decimal("0.20"))
    with pytest.raises(ValueError):
        ledger.settle(reservation, Decimal("0.21"))
    ledger.settle(reservation, Decimal("0.19"))
    with pytest.raises(ValueError):
        ledger.settle(reservation, Decimal("0"))
    assert ledger.remaining == Decimal("2.81")
