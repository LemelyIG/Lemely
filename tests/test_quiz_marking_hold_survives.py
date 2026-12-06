"""Quiz marking holds survive retries, takeovers and crashes (billing option B, "hold survives").

One usage hold belongs to one logical marking job. It survives a clock restart, a redelivery,
a claim takeover and a crash until it is settled once (in the transaction that saves the marks)
or released once (in the transaction that records the failure). A worker that lost its claim
never touches it.

Real marking on a throwaway database per test (``pg_sessionmaker``), an MCQ quiz so no model is
called, and a wrapped ``correct_paper`` that records a provider cost the way ``GeminiClient``
does. Concurrent runs use separate threads, so separate connections.
"""

from __future__ import annotations

import importlib.util
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from lemely.core.metered_actions import MeteredAction
from lemely.db import quiz_marking_repo
from lemely.db.models.enums import QuizSubmissionStatus, Role
from lemely.db.models.quizzes import QuizSubmission
from lemely.db.models.usage import (
    CLOSE_ONCE_FUNCTION_SQL,
    CLOSE_ONCE_TRIGGER_SQL,
    UsageEntry,
    UsageEntryKind,
    UsageJob,
    UsageJobStatus,
)
from lemely.db.quiz_marking_repo import QuizMarkingService
from lemely.db.usage_ledger_repo import UsageLedger
from lemely.io.llm.cost_meter import record_llm_cost
from lemely.runtime.errors import PaidCallGuardError
from lemely.web.routers import internal_tasks
from lemely.web.usage import UsageMeter, UsageRequest
from tests.test_quiz_marking_claim import _throwaway_db
from tests.test_quiz_marking_repo import (  # noqa: F401  (fixtures are used by name)
    _assigned_quiz,
    _enroll,
    _never_called_gemini_client,
    _submit_with_answer,
    attempt_repo,
    bank_service,
    class_service,
    pg_sessionmaker,
    quiz_service,
    taking_service,
)
from tests.usage_helpers import NOW, enforcing_meter, give, jobs_for, seed_catalogue

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.attempt_repo import AttemptRepository
    from lemely.db.class_repo import ClassService
    from lemely.db.quiz_repo import QuizService
    from lemely.db.quiz_taking_repo import QuizTakingService

#: What one marking run spends; at the ``mark_quiz`` rate it is 4 units.
_COST = Decimal("0.004")
_UNITS = 4


class _Crash(BaseException):
    """The process dying: not an ``Exception``, so no handler turns it into an outcome."""


@pytest.fixture
def costly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every marking run spends ``_COST`` inside ``correct_paper``, as the model client would."""
    real = quiz_marking_repo.correct_paper  # type: ignore[attr-defined]

    def spend(*args: object, **kwargs: object) -> object:
        record_llm_cost(_COST)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", spend)


@pytest.fixture
def setup(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempt_repo: AttemptRepository,  # noqa: F811
    quiz_service: QuizService,  # noqa: F811
    class_service: ClassService,  # noqa: F811
    taking_service: QuizTakingService,  # noqa: F811
    tmp_path: Path,
    costly: None,
) -> tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter]:
    """A submitted MCQ quiz, a funded student, a real marking service and an enforcing meter."""
    seed_catalogue(pg_sessionmaker)
    _teacher, class_id, assignment_id = _assigned_quiz(
        quiz_service, class_service, pg_sessionmaker, mcq=True
    )
    student = _enroll(pg_sessionmaker, class_id)
    give(pg_sessionmaker, student, units=100)
    sid = _submit_with_answer(taking_service, student, assignment_id, answer_text="B")
    service = QuizMarkingService(
        pg_sessionmaker, attempt_repo, _never_called_gemini_client(tmp_path)
    )
    return student, sid, service, enforcing_meter(pg_sessionmaker)


def _request(student: uuid.UUID) -> UsageRequest:
    return UsageRequest(
        actor_user_id=student,
        actor_role=Role.student,
        action=MeteredAction.MARK_QUIZ,
        subject_code="0625",
        input_count=1,
    )


def _hold(meter: UsageMeter, student: uuid.UUID) -> uuid.UUID:
    """A hold placed the way a task payload carries it (``usageJobId``)."""
    return meter.reserve(meter.authorize(_request(student))).job_id


def _expire_holds(sm: sessionmaker[Session]) -> int:
    """The usage sweeper, a day on: every open hold past its deadline goes back."""
    with sm.begin() as session:
        return UsageLedger(session).expire_stale_jobs(now=NOW + timedelta(days=1))


def _lapse_claim(sm: sessionmaker[Session], sid: uuid.UUID) -> None:
    """Age the live marking claim past ``CLAIM_EXPIRES_AFTER`` (database clock)."""
    with sm.begin() as session:
        session.execute(
            sa.update(QuizSubmission)
            .where(QuizSubmission.id == sid)
            .values(marking_claimed_at=sa.func.now() - timedelta(hours=1))
        )


def _jobs(sm: sessionmaker[Session], student: uuid.UUID) -> list[tuple[uuid.UUID, UsageJobStatus]]:
    return [(job.job_id, job.status) for job in jobs_for(sm, student)]


def _job(sm: sessionmaker[Session], job_id: uuid.UUID) -> UsageJob:
    with sm() as session:
        row = session.scalar(sa.select(UsageJob).where(UsageJob.job_id == job_id))
        assert row is not None
        return row


def _status(sm: sessionmaker[Session], sid: uuid.UUID) -> QuizSubmissionStatus:
    with sm() as session:
        row = session.get(QuizSubmission, sid)
        assert row is not None
        return row.status


# ---------------------------------------------------------------------------
# Gap 1: the hold's identity is stable, so a retry reattaches to it.
# ---------------------------------------------------------------------------


def test_a_retry_after_the_clock_restart_reattaches_to_the_same_hold(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
) -> None:
    student, sid, service, meter = setup
    first = _hold(meter, student)
    assert _expire_holds(pg_sessionmaker) == 1  # the task sat in the queue past its lease

    def dies(*_a: object, **_k: object) -> object:
        raise PaidCallGuardError("the database stopped answering")

    service.mark_submission = dies  # type: ignore[method-assign,assignment]
    with pytest.raises(PaidCallGuardError):
        internal_tasks.run_quiz_marking(str(sid), service, meter=meter, hold_id=first)
    del service.mark_submission
    (renewed,) = [job_id for job_id, _status in _jobs(pg_sessionmaker, student) if job_id != first]
    assert _job(pg_sessionmaker, renewed).status is UsageJobStatus.open  # the hold survived

    _lapse_claim(pg_sessionmaker, sid)  # the redelivery carries the same payload
    assert internal_tasks.run_quiz_marking(str(sid), service, meter=meter, hold_id=first) == "ran"
    assert _jobs(pg_sessionmaker, student) == [
        (first, UsageJobStatus.expired),
        (renewed, UsageJobStatus.settled),
    ]
    assert _job(pg_sessionmaker, renewed).charged == _UNITS


# ---------------------------------------------------------------------------
# Gap 2: settle and release are fenced by the claim.
# ---------------------------------------------------------------------------


def test_a_worker_that_lost_its_claim_before_marking_leaves_the_hold_alone(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
) -> None:
    student, sid, service, meter = setup
    hold = _hold(meter, student)
    real_holds = service.holds_claim

    def taken_over(submission_id: object, claim: datetime) -> bool:
        _lapse_claim(pg_sessionmaker, sid)
        assert service.acquire_marking_claim(sid) is not None  # a newer delivery owns it now
        return real_holds(submission_id, claim)  # type: ignore[arg-type]

    service.holds_claim = taken_over  # type: ignore[method-assign]
    outcome = internal_tasks.run_quiz_marking(str(sid), service, meter=meter, hold_id=hold)
    assert outcome == "superseded"
    assert _jobs(pg_sessionmaker, student) == [(hold, UsageJobStatus.open)]


def test_a_worker_that_lost_its_claim_at_commit_neither_settles_nor_releases(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stale run did all the work and spent; its fenced commit fails, so it bills nothing."""
    student, sid, service, meter = setup
    hold = _hold(meter, student)
    real = quiz_marking_repo.correct_paper  # type: ignore[attr-defined]

    def spend_then_lose(*args: object, **kwargs: object) -> object:
        result = real(*args, **kwargs)  # type: ignore[arg-type]
        _lapse_claim(pg_sessionmaker, sid)
        assert service.acquire_marking_claim(sid) is not None
        return result

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", spend_then_lose)
    outcome = internal_tasks.run_quiz_marking(str(sid), service, meter=meter, hold_id=hold)
    assert outcome == "superseded"
    assert _status(pg_sessionmaker, sid) is QuizSubmissionStatus.submitted
    job = _job(pg_sessionmaker, hold)
    assert (job.status, job.charged) == (UsageJobStatus.open, 0)


def test_a_stale_failure_record_does_not_release_the_hold(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
) -> None:
    student, sid, service, meter = setup
    hold = _hold(meter, student)
    stale = service.acquire_marking_claim(sid)
    assert stale is not None
    _lapse_claim(pg_sessionmaker, sid)
    assert service.acquire_marking_claim(sid) is not None  # taken over
    job = meter.queued_job(_request(student), hold)
    assert service.record_marking_failure(sid, "usage ran out", claim=stale, hold=job) is False
    service.record_interrupted(sid, stale, hold=job)
    assert _jobs(pg_sessionmaker, student) == [(hold, UsageJobStatus.open)]


# ---------------------------------------------------------------------------
# Gap 3: a takeover never frees the hold the new worker runs under.
# ---------------------------------------------------------------------------


def test_a_takeover_keeps_the_hold_alive_and_the_new_worker_settles_once(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
    attempt_repo: AttemptRepository,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Worker A runs past its lease; B takes the job over; A gives up first, then B finishes."""
    student, sid, service_a, meter = setup
    hold = _hold(meter, student)
    service_b = QuizMarkingService(
        pg_sessionmaker, attempt_repo, _never_called_gemini_client(tmp_path / "b")
    )
    b_running, a_done = threading.Event(), threading.Event()
    real_mark_b = service_b.mark_submission

    def b_marks_after_a(*args: object, **kwargs: object) -> object:
        b_running.set()
        assert a_done.wait(timeout=60)
        return real_mark_b(*args, **kwargs)  # type: ignore[arg-type]

    service_b.mark_submission = b_marks_after_a  # type: ignore[method-assign,assignment]
    pool = ThreadPoolExecutor(1)
    worker_b: list[object] = []
    real = quiz_marking_repo.correct_paper  # type: ignore[attr-defined]

    def a_is_overtaken(*args: object, **kwargs: object) -> object:
        if not worker_b:  # A's run: the delayed redelivery arrives and takes the claim
            _lapse_claim(pg_sessionmaker, sid)
            worker_b.append(
                pool.submit(
                    internal_tasks.run_quiz_marking,
                    str(sid),
                    service_b,
                    meter=meter,
                    hold_id=hold,
                )
            )
            assert b_running.wait(timeout=60)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", a_is_overtaken)
    try:
        outcome_a = internal_tasks.run_quiz_marking(str(sid), service_a, meter=meter, hold_id=hold)
        assert _job(pg_sessionmaker, hold).status is UsageJobStatus.open  # A left it alone
    finally:
        a_done.set()
    outcome_b = worker_b[0].result(timeout=60)  # type: ignore[attr-defined]
    pool.shutdown()
    assert (outcome_a, outcome_b) == ("superseded", "ran")
    assert _status(pg_sessionmaker, sid) is QuizSubmissionStatus.marked
    job = _job(pg_sessionmaker, hold)
    assert (job.status, job.charged) == (UsageJobStatus.settled, _UNITS)
    assert _jobs(pg_sessionmaker, student) == [(hold, UsageJobStatus.settled)]


# ---------------------------------------------------------------------------
# Gap 5: no crash gap between the marks and the charge.
# ---------------------------------------------------------------------------


def test_a_crash_after_the_marks_commit_is_billed_once_and_recovered(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
) -> None:
    student, sid, service, meter = setup
    hold = _hold(meter, student)
    real_mark = service.mark_submission

    def mark_then_die(*args: object, **kwargs: object) -> object:
        real_mark(*args, **kwargs)  # type: ignore[arg-type]
        raise _Crash

    service.mark_submission = mark_then_die  # type: ignore[method-assign,assignment]
    with pytest.raises(_Crash):
        internal_tasks.run_quiz_marking(str(sid), service, meter=meter, hold_id=hold)
    del service.mark_submission
    assert _status(pg_sessionmaker, sid) is QuizSubmissionStatus.marked
    # Recovery: the usage sweeper runs, then the task is delivered again.
    _expire_holds(pg_sessionmaker)
    _lapse_claim(pg_sessionmaker, sid)
    assert internal_tasks.run_quiz_marking(str(sid), service, meter=meter, hold_id=hold) == (
        "skipped"
    )
    job = _job(pg_sessionmaker, hold)
    assert (job.status, job.charged) == (UsageJobStatus.settled, _UNITS)
    assert _jobs(pg_sessionmaker, student) == [(hold, UsageJobStatus.settled)]
    with pg_sessionmaker() as session:
        settles = session.scalars(
            sa.select(UsageEntry.units).where(
                UsageEntry.job_id == hold, UsageEntry.kind == UsageEntryKind.settle
            )
        ).all()
    assert sum(settles) == -_UNITS


# ---------------------------------------------------------------------------
# Exactly once: the database refuses a second close, whatever the application does.
# ---------------------------------------------------------------------------


def _settled_job(sm: sessionmaker[Session], meter: UsageMeter, student: uuid.UUID) -> uuid.UUID:
    job_id = _hold(meter, student)
    with sm.begin() as session:
        UsageLedger(session).settle(job_id, actual_cost_usd=_COST, now=NOW)
    return job_id


@pytest.mark.parametrize(
    "values",
    [
        {"status": "open"},
        {"status": "released"},
        {"charged": 8},
        {"settled_at": NOW + timedelta(hours=1)},
        {"actual_cost_usd": Decimal("0.008")},
    ],
    ids=["reopen", "release", "charge", "settled_at", "cost"],
)
def test_the_database_refuses_to_change_a_closed_job(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
    values: dict[str, object],
) -> None:
    student, _sid, _service, meter = setup
    job_id = _settled_job(pg_sessionmaker, meter, student)
    with pytest.raises(DBAPIError, match="closed"), pg_sessionmaker.begin() as session:
        session.execute(sa.update(UsageJob).where(UsageJob.job_id == job_id).values(**values))
    job = _job(pg_sessionmaker, job_id)
    assert (job.status, job.charged) == (UsageJobStatus.settled, _UNITS)


def test_the_database_refuses_to_settle_a_released_job(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
) -> None:
    student, _sid, _service, meter = setup
    job_id = _hold(meter, student)
    with pg_sessionmaker.begin() as session:
        UsageLedger(session).release(job_id, now=NOW)
    with pytest.raises(DBAPIError, match="closed"), pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(UsageJob)
            .where(UsageJob.job_id == job_id)
            .values(status="settled", settled_at=NOW, charged=_UNITS)
        )
    assert _job(pg_sessionmaker, job_id).status is UsageJobStatus.released


def test_two_sessions_settling_one_job_charge_it_once(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    setup: tuple[uuid.UUID, uuid.UUID, QuizMarkingService, UsageMeter],
) -> None:
    student, _sid, _service, meter = setup
    job_id = _hold(meter, student)
    barrier = threading.Barrier(2, timeout=30)

    def settle() -> UsageJobStatus:
        barrier.wait()
        with pg_sessionmaker.begin() as session:
            return UsageLedger(session).settle(job_id, actual_cost_usd=_COST, now=NOW).status

    with ThreadPoolExecutor(2) as pool:
        results = [f.result(timeout=60) for f in [pool.submit(settle), pool.submit(settle)]]
    assert results == [UsageJobStatus.settled, UsageJobStatus.settled]
    with pg_sessionmaker() as session:
        settles = session.scalars(
            sa.select(UsageEntry.units).where(
                UsageEntry.job_id == job_id, UsageEntry.kind == UsageEntryKind.settle
            )
        ).all()
    assert sum(settles) == -_UNITS
    assert _job(pg_sessionmaker, job_id).charged == _UNITS


# ---------------------------------------------------------------------------
# Migration 0064 installs the same close-once trigger create_all does.
# ---------------------------------------------------------------------------

_MIGRATION = "lemely/db/migrations/versions/0064_usage_job_close_once.py"


def _close_once_installed(engine: Engine) -> tuple[bool, bool]:
    with engine.connect() as conn:
        trigger = conn.scalar(
            sa.text("SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_usage_jobs_close_once'")
        )
        function = conn.scalar(
            sa.text("SELECT count(*) FROM pg_proc WHERE proname = 'usage_jobs_close_once'")
        )
    return bool(trigger), bool(function)


def test_migration_0064_round_trip_matches_the_model() -> None:
    spec = importlib.util.spec_from_file_location("mig0064", _MIGRATION)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration._FUNCTION_SQL == CLOSE_ONCE_FUNCTION_SQL
    assert migration._TRIGGER_SQL == CLOSE_ONCE_TRIGGER_SQL
    from alembic import command

    with _throwaway_db() as (cfg, engine):
        command.upgrade(cfg, "0062_quiz_marking_claim")
        assert _close_once_installed(engine) == (False, False)
        command.upgrade(cfg, "0064_usage_job_close_once")
        assert _close_once_installed(engine) == (True, True)
        command.downgrade(cfg, "0062_quiz_marking_claim")
        assert _close_once_installed(engine) == (False, False)
