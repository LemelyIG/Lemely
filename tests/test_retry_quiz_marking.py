"""``scripts/retry_quiz_marking.py``: a person restarts one quiz-marking job."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from lemely.runtime.errors import PaidCallGuardError
from scripts import retry_quiz_marking

SID = uuid.UUID("11111111-2222-3333-4444-555555555555")
TOKEN = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)


class _Marking:
    def __init__(self, claim: datetime | None, error: str | None = None) -> None:
        self.claim = claim
        self.error = error
        self.marked: list[tuple[uuid.UUID, datetime]] = []

    def acquire_marking_claim(self, _sid: uuid.UUID, *, restart: bool) -> datetime | None:
        assert restart is True
        return self.claim

    def mark_submission(self, sid: uuid.UUID, *, claim: datetime) -> SimpleNamespace:
        self.marked.append((sid, claim))
        return SimpleNamespace(
            claim_lost=False,
            marking_error=self.error,
            status=SimpleNamespace(value="submitted" if self.error else "marked"),
        )


def _run(monkeypatch: pytest.MonkeyPatch, marking: _Marking, *argv: str) -> int:
    monkeypatch.setattr(retry_quiz_marking, "get_quiz_marking_service", lambda: marking)
    return retry_quiz_marking.main(list(argv))


def test_it_marks_under_a_restart_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    marking = _Marking(TOKEN)
    assert _run(monkeypatch, marking, str(SID)) == 0
    assert marking.marked == [(SID, TOKEN)]


def test_a_live_run_or_a_marked_quiz_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    marking = _Marking(None)
    assert _run(monkeypatch, marking, str(SID)) == 1
    assert marking.marked == []


def test_a_failed_run_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(monkeypatch, _Marking(TOKEN, "cost ceiling"), str(SID)) == 1


def test_an_interrupted_restart_is_recorded_so_it_can_be_restarted_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Interrupted(_Marking):
        recorded: list[tuple[uuid.UUID, datetime]]

        def mark_submission(self, sid: uuid.UUID, *, claim: datetime) -> SimpleNamespace:
            raise PaidCallGuardError("check failed")

        def record_interrupted(self, sid: uuid.UUID, claim: datetime) -> None:
            self.recorded = [(sid, claim)]

    marking = _Interrupted(TOKEN)
    with pytest.raises(PaidCallGuardError):
        _run(monkeypatch, marking, str(SID))
    assert marking.recorded == [(SID, TOKEN)]
