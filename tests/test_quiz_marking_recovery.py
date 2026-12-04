"""Automatic quiz-marking recovery is bounded: how many paid runs one submission can cause.

No database: the service's real statements run against row dicts through the small interpreter
below, so the predicates under test are the ones production sends. The database-backed versions
are in ``tests/test_quiz_marking_claim.py`` (CI).
"""

from __future__ import annotations

import operator
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.sql import functions, operators
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    Grouping,
    Null,
)
from sqlalchemy.sql.schema import Column

from lemely.db.models.enums import QuizSubmissionStatus
from lemely.db.quiz_marking_repo import (
    CLAIM_EXPIRES_AFTER,
    MARKING_ABANDONED,
    RECOVERY_WINDOW,
    QuizMarkingService,
)

SUBMITTED = QuizSubmissionStatus.submitted
START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_COMPARE = {
    operator.eq: operator.eq,
    operator.lt: operator.lt,
    operator.le: operator.le,
    operator.gt: operator.gt,
    operator.ge: operator.ge,
}


class _Database:
    """``quiz_submissions`` as row dicts, with a clock, answering the service's own statements."""

    def __init__(self, *rows: dict[str, Any]) -> None:
        self.now = START
        self.rows = list(rows)

    def _value(self, node: Any, row: dict[str, Any]) -> Any:
        if isinstance(node, Grouping):
            return self._value(node.element, row)
        if isinstance(node, BooleanClauseList):
            parts = [self._value(clause, row) is True for clause in node.clauses]
            return any(parts) if node.operator is operators.or_ else all(parts)
        if isinstance(node, BindParameter):
            return node.value
        if isinstance(node, Null):
            return None
        if isinstance(node, functions.now):
            return self.now
        if isinstance(node, Column):
            return row[node.name]
        assert isinstance(node, BinaryExpression), f"unsupported SQL: {node!r}"
        left, right = self._value(node.left, row), self._value(node.right, row)
        if node.operator is operators.is_:
            return left is right
        if node.operator is operators.is_not:
            return left is not right
        if left is None or right is None:
            return None  # SQL: a comparison with NULL is never true
        if node.operator in (operator.sub, operators.sub):
            return left - right
        return _COMPARE[node.operator](left, right)

    def _matching(self, stmt: Any) -> list[dict[str, Any]]:
        return [row for row in self.rows if self._value(stmt.whereclause, row) is True]

    def scalars(self, stmt: Any) -> list[uuid.UUID]:
        rows = sorted(self._matching(stmt), key=lambda row: row["submitted_at"])
        return [row["id"] for row in rows[: stmt._limit_clause.value]]

    def execute(self, stmt: Any) -> SimpleNamespace:
        rows = self._matching(stmt)
        for row in rows:
            row.update({col.name: self._value(v, row) for col, v in stmt._values.items()})
        claimed = rows[0]["marking_claimed_at"] if rows else None
        return SimpleNamespace(rowcount=len(rows), scalar_one_or_none=lambda: claimed)


def _row(submitted_at: datetime = START, **over: Any) -> dict[str, Any]:
    return {
        "id": uuid.uuid4(),
        "status": SUBMITTED,
        "submitted_at": submitted_at,
        "marking_claimed_at": None,
        "marking_error": None,
        "marking_retry_audit_id": None,
    } | over


def _service(database: _Database) -> QuizMarkingService:
    sessions = MagicMock()
    for ctx in (sessions.return_value, sessions.begin.return_value):
        ctx.__enter__ = MagicMock(return_value=database)
        ctx.__exit__ = MagicMock(return_value=False)
    return QuizMarkingService(sessions, MagicMock(), MagicMock())


def _sweep(database: _Database, service: QuizMarkingService) -> list[str]:
    """One sweep's marking step, each re-queued job delivered at once; the runs that started."""
    service.expire_abandoned()
    return [s for s in service.stuck_submission_ids() if service.acquire_marking_claim(s)]


def _day_of_sweeps(database: _Database, service: QuizMarkingService, every: int = 1) -> int:
    runs = 0
    for _ in range(24 * 60 // every):
        database.now += timedelta(minutes=every)
        runs += len(_sweep(database, service))
    return runs


@pytest.mark.parametrize("every", [1, 15, 60])
def test_a_job_whose_every_run_dies_is_paid_for_at_most_three_times(every: int) -> None:
    row = _row()
    database = _Database(row)
    service = _service(database)
    assert service.acquire_marking_claim(row["id"]) is not None  # the first delivery
    runs = 1 + _day_of_sweeps(database, service, every)
    assert 2 <= runs <= 3
    assert row["status"] == SUBMITTED
    assert row["marking_error"]  # past the limit it says so, and stays unmarked


def test_the_worst_case_is_three_paid_runs() -> None:
    """The bound the docs state follows from the constants: first run plus two takeovers."""
    assert 2 * CLAIM_EXPIRES_AFTER < RECOVERY_WINDOW < 3 * CLAIM_EXPIRES_AFTER


def test_a_cleanly_failed_run_is_never_retried_automatically() -> None:
    row = _row(marking_claimed_at=START, marking_error="cost ceiling")
    database = _Database(row)
    assert _day_of_sweeps(database, _service(database), 15) == 0
    assert row["marking_error"] == "cost ceiling"


def test_a_cleanly_failed_run_is_not_listed_for_requeue() -> None:
    """Listing it would only queue a delivery the claim then refuses, every sweep."""
    row = _row(marking_claimed_at=START, marking_error="cost ceiling")
    database = _Database(row)
    database.now = START + timedelta(minutes=50)
    assert _service(database).stuck_submission_ids() == []


def test_a_redelivery_of_a_cleanly_failed_job_does_not_run_again() -> None:
    row = _row(marking_claimed_at=START, marking_error="cost ceiling")
    database = _Database(row)
    database.now = START + timedelta(minutes=50)
    assert _service(database).acquire_marking_claim(row["id"]) is None


def test_a_redelivery_past_the_window_does_not_run_again() -> None:
    row = _row(marking_claimed_at=START)
    database = _Database(row)
    database.now = START + RECOVERY_WINDOW + timedelta(minutes=1)
    assert _service(database).acquire_marking_claim(row["id"]) is None


def test_the_backlog_is_not_marked_when_recovery_is_first_enabled() -> None:
    """Every row from before the claim column has a NULL claim, failed ones included."""
    old = _row(START - timedelta(days=30))
    old_failed = _row(START - timedelta(days=30), marking_error="model down")
    old_marked = _row(START - timedelta(days=30), status=QuizSubmissionStatus.marked)
    database = _Database(old, old_failed, old_marked)
    assert _day_of_sweeps(database, _service(database), 15) == 0
    assert old["marking_error"]
    assert old_failed["marking_error"] == "model down"
    assert old_marked["marking_error"] is None


def test_abandoned_jobs_do_not_crowd_out_a_newly_stuck_one() -> None:
    old = [_row(START - timedelta(days=1)) for _ in range(60)]
    fresh = _row(START - timedelta(minutes=20))
    database = _Database(*old, fresh)
    assert _service(database).stuck_submission_ids() == [str(fresh["id"])]


def test_a_lost_first_job_is_still_recovered() -> None:
    row = _row()
    database = _Database(row)
    service = _service(database)
    database.now = START + timedelta(minutes=11)
    assert _sweep(database, service) == [str(row["id"])]
    assert row["marking_claimed_at"] == database.now


def test_a_late_first_delivery_still_marks() -> None:
    row = _row()
    database = _Database(row)
    database.now = START + timedelta(hours=5)
    assert _service(database).acquire_marking_claim(row["id"]) is not None


def test_a_late_delivery_for_an_abandoned_job_does_not_run() -> None:
    """Expiry records an error on a never-claimed row; the task that then arrives must not mark."""
    row = _row()
    database = _Database(row)
    service = _service(database)
    database.now = START + RECOVERY_WINDOW + timedelta(minutes=1)
    assert service.expire_abandoned() == 1
    assert row["marking_error"] == MARKING_ABANDONED
    assert row["marking_claimed_at"] is None
    assert service.acquire_marking_claim(row["id"]) is None
    assert service.claim_marking(row["id"]) is False
    assert row["marking_claimed_at"] is None


def test_a_live_run_is_not_expired_under_it() -> None:
    row = _row(START - timedelta(hours=5), marking_claimed_at=START)
    database = _Database(row)
    database.now = START + timedelta(minutes=30)
    _service(database).expire_abandoned()
    assert row["marking_error"] is None


# --- A person restarts a job -----------------------------------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        {"marking_claimed_at": START, "marking_error": "cost ceiling"},
        {"marking_claimed_at": START - timedelta(hours=9), "marking_error": "expired"},
        {"marking_claimed_at": START - timedelta(hours=9)},
        {"marking_error": MARKING_ABANDONED},  # abandoned before any claim: nothing to take over
        {},
    ],
)
def test_a_person_can_restart_a_finished_job_at_any_age(over: dict[str, Any]) -> None:
    row = _row(START - timedelta(days=3), **over)
    database = _Database(row)
    database.now = START + timedelta(minutes=1)
    token = _service(database).acquire_marking_claim(row["id"], restart=True)
    assert token == database.now
    assert row["marking_error"] is None


def test_a_restart_never_takes_over_a_live_run() -> None:
    row = _row(marking_claimed_at=START)
    database = _Database(row)
    database.now = START + timedelta(minutes=44)
    assert _service(database).acquire_marking_claim(row["id"], restart=True) is None


def test_a_restart_never_touches_a_marked_submission() -> None:
    row = _row(status=QuizSubmissionStatus.marked, marking_error="old")
    database = _Database(row)
    assert _service(database).acquire_marking_claim(row["id"], restart=True) is None
    assert row["marking_error"] == "old"


def test_a_restarted_run_that_dies_is_not_retried_automatically() -> None:
    row = _row(START - timedelta(days=3), marking_error="expired")
    database = _Database(row)
    service = _service(database)
    assert service.acquire_marking_claim(row["id"], restart=True) is not None
    assert _day_of_sweeps(database, service, 15) == 0
    assert row["marking_error"]
