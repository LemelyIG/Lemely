"""Metering on quiz marking (billing phase 04, Task 13).

Placement, practice and teacher-assigned quizzes all submit through
``POST /api/student/quizzes/{assignment_id}/submit``; marking runs on a fire-and-forget
thread. The budget is authorized in the request (so the 402 comes before the submission is
accepted) and the hold is placed in the submit's own transaction. The run that holds the
marking claim settles it with the marks and releases it with a recorded failure; a run that
lost its claim leaves it for the newer run.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from lemely.core.metered_actions import JOB_SLACK, MeteredAction
from lemely.db.models.billing import PlanAudience
from lemely.db.models.enums import QuizSubmissionStatus, Role
from lemely.db.models.quizzes import QuizAssignment, QuizSubmission
from lemely.db.models.usage import GrantKind, UsageGrantBalance, UsageJobStatus
from lemely.db.quiz_marking_repo import QuizMarkingError, QuizMarkingService
from lemely.db.usage_context_repo import quiz_assignment_target
from lemely.db.usage_ledger_repo import UsageLedger
from lemely.io.llm.cost_meter import record_llm_cost
from lemely.runtime.config import TasksSettings
from lemely.web import tasks
from lemely.web.deps import get_quiz_marking_service, get_task_enqueuer
from lemely.web.routers import internal_tasks
from lemely.web.routers import quiz as quiz_router
from lemely.web.tasks import InlineEnqueuer
from lemely.web.usage import (
    USAGE_UNAVAILABLE_MESSAGE,
    MeteredJob,
    UsageMeter,
    UsageRequest,
    UsageUnavailable,
    get_usage_meter,
)
from tests import test_web_student_quiz as _quiz
from tests.team_db import add_teacher_plan
from tests.usage_helpers import (
    NOW,
    enforcing_meter,
    give,
    jobs_for,
    seat,
    seat_grant,
    seed_catalogue,
    seed_user,
)

client = _quiz.client
pg_sessionmaker = _quiz.pg_sessionmaker
class_service = _quiz.class_service
bank_service = _quiz.bank_service
quiz_service = _quiz.quiz_service
taking_service = _quiz.taking_service

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient
    from httpx2 import Response
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.class_repo import ClassService
    from lemely.db.quiz_repo import QuizService
    from lemely.db.quiz_taking_repo import QuizTakingService

Ready = tuple[
    "TestClient", uuid.UUID, uuid.UUID, str, "sessionmaker[Session]"
]  # client, student, teacher, assignment id, sessionmaker


class _InlineThread:
    """Runs the marking thread's target at once, so the settle is visible on return."""

    def __init__(self, target: Callable[[], None], daemon: bool, *, name: str) -> None:
        self._target = target

    def start(self) -> None:
        self._target()


class _CostlyMarking:
    """A marking double that spends 0.004 USD, then returns, records an error or raises.

    Like ``QuizMarkingService`` it closes the hold it is handed in the transaction that records
    the outcome (settle with the marks, release with an error) and leaves it alone when its
    claim was lost.
    """

    def __init__(self, error: str | None = None, raises: Exception | None = None) -> None:
        self.error = error
        self.claim_lost = False
        self.raises = raises
        self.calls: list[uuid.UUID] = []
        self.failures: list[tuple[uuid.UUID, str]] = []
        self.sessionmaker: sessionmaker[Session] | None = None

    def _close(self, hold: MeteredJob | None, *, settle: bool) -> None:
        if hold is None:
            return
        assert self.sessionmaker is not None
        with self.sessionmaker.begin() as session:
            if settle:
                hold.settle_in(session)
            else:
                hold.release_in(session)

    def acquire_marking_claim(self, submission_id: str) -> datetime:
        return datetime.now(UTC)

    def record_interrupted(
        self, submission_id: str, claim: datetime, *, hold: MeteredJob | None = None
    ) -> None:
        self._close(hold, settle=False)

    def record_marking_failure(
        self,
        submission_id: str,
        error_text: str,
        *,
        claim: datetime,
        hold: MeteredJob | None = None,
    ) -> bool:
        self.failures.append((uuid.UUID(submission_id), error_text))
        self._close(hold, settle=False)
        return True

    def mark_submission(
        self, submission_id: str, *, claim: datetime, hold: MeteredJob | None = None
    ) -> SimpleNamespace:
        self.calls.append(uuid.UUID(submission_id))
        record_llm_cost(Decimal("0.004"))
        if self.raises is not None:
            raise self.raises
        if not self.claim_lost:
            self._close(hold, settle=self.error is None)
        return SimpleNamespace(
            submission_id=submission_id, marking_error=self.error, claim_lost=self.claim_lost
        )


@pytest.fixture
def ready(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    quiz_service: QuizService,
    class_service: ClassService,
    taking_service: QuizTakingService,
    monkeypatch: pytest.MonkeyPatch,
) -> Ready:
    seed_catalogue(pg_sessionmaker)
    inline = InlineEnqueuer()
    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=_InlineThread))
    _quiz._use_taking_service(client, taking_service)
    # Exercise the registered inline task, with the same service/meter overrides as HTTP.
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[get_task_enqueuer] = lambda: inline
    monkeypatch.setattr(
        internal_tasks, "get_quiz_marking_service", lambda: overrides[get_quiz_marking_service]()
    )
    monkeypatch.setattr(
        internal_tasks, "get_usage_meter", lambda _settings: overrides[get_usage_meter]()
    )
    client.app.dependency_overrides[get_usage_meter] = lambda: enforcing_meter(pg_sessionmaker)  # type: ignore[attr-defined]
    teacher, class_id, assignment_id = _quiz._assigned_quiz(
        quiz_service, class_service, pg_sessionmaker
    )
    student = _quiz._enroll(pg_sessionmaker, class_id)
    _quiz._auth_as(client, student, Role.student)
    client.get(f"/api/student/quizzes/{assignment_id}")
    return client, student, teacher, assignment_id, pg_sessionmaker


def _use_marking(client: TestClient, marking: _CostlyMarking) -> None:
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[get_quiz_marking_service] = lambda: marking
    marking.sessionmaker = overrides[get_usage_meter]().sessionmaker


def _submit(client: TestClient, assignment_id: str) -> Response:
    return client.post(f"/api/student/quizzes/{assignment_id}/submit")


def _remaining(sm: sessionmaker[Session], grant_id: uuid.UUID) -> int:
    with sm() as session:
        balance = session.get(UsageGrantBalance, grant_id)
        assert balance is not None
        return balance.remaining


def _submission_status(sm: sessionmaker[Session], student: uuid.UUID) -> str:
    with sm() as session:
        return (
            session.scalars(
                select(QuizSubmission.status).where(QuizSubmission.student_id == student)
            )
            .one()
            .value
        )


# -- the server-side target ---------------------------------------------------


def test_the_target_is_the_quizs_subject_and_question_count(ready: Ready) -> None:
    _, student, _, assignment_id, sm = ready
    with sm() as session:
        target = quiz_assignment_target(
            session, student_id=str(student), assignment_id=assignment_id
        )
        malformed = quiz_assignment_target(
            session, student_id=str(student), assignment_id="not-a-uuid"
        )
    assert target is not None
    assert (target.subject_code, target.input_count) == ("0625", 1)
    assert malformed is None


# -- 402 before acceptance ----------------------------------------------------


def test_submit_without_balance_is_402_and_the_submission_stays_open(ready: Ready) -> None:
    client, student, _, assignment_id, sm = ready
    marking = _CostlyMarking()
    _use_marking(client, marking)
    resp = _submit(client, assignment_id)
    assert resp.status_code == 402
    # base 1-2 + 1 question x 1-3 = 2-5
    assert resp.json() == {
        "error": "usage_blocked",
        "reason": "no_active_plan",
        "estimate": [2, 5],
    }
    assert _submission_status(sm, student) == "in_progress"
    assert marking.calls == []
    assert jobs_for(sm, student) == []


def test_a_blocked_student_can_submit_once_funded(ready: Ready) -> None:
    client, student, _, assignment_id, sm = ready
    _use_marking(client, _CostlyMarking())
    assert _submit(client, assignment_id).status_code == 402
    give(sm, student, units=100)
    assert _submit(client, assignment_id).status_code == 200
    assert _submission_status(sm, student) == "submitted"


def test_insufficient_credits_is_402_with_that_reason(ready: Ready) -> None:
    client, student, _, assignment_id, sm = ready
    give(sm, student, units=1)  # the estimate's high end is 5
    resp = _submit(client, assignment_id)
    assert resp.status_code == 402
    assert resp.json()["reason"] == "insufficient_credits"
    assert _submission_status(sm, student) == "in_progress"


def test_an_exhausted_plan_is_402_usage_limit_reached(ready: Ready) -> None:
    client, student, _, assignment_id, sm = ready
    add_teacher_plan(sm, student, included_seats=0, audience=PlanAudience.student)
    give(sm, student, units=1, kind=GrantKind.period_allowance, visible=False)
    resp = _submit(client, assignment_id)
    assert resp.status_code == 402
    assert resp.json()["reason"] == "usage_limit_reached"
    assert _submission_status(sm, student) == "in_progress"


def test_a_seat_that_covers_the_subject_but_not_the_action_is_402_out_of_seat_scope(
    ready: Ready,
) -> None:
    client, student, teacher, assignment_id, sm = ready
    member = seat(
        sm,
        teacher=teacher,
        student=student,
        subjects=["0625"],
        actions=[MeteredAction.GENERATE_FLASHCARDS],
    )
    seat_grant(sm, student=student, member_id=member, units=100)
    resp = _submit(client, assignment_id)
    assert resp.status_code == 402
    assert resp.json()["reason"] == "out_of_seat_scope"
    assert _submission_status(sm, student) == "in_progress"


def test_a_seat_for_another_subject_does_not_pay(ready: Ready) -> None:
    client, student, teacher, assignment_id, sm = ready
    member = seat(
        sm, teacher=teacher, student=student, subjects=["0580"], actions=[MeteredAction.MARK_QUIZ]
    )
    seat_units = seat_grant(sm, student=student, member_id=member, units=100)
    resp = _submit(client, assignment_id)
    assert resp.status_code == 402
    assert resp.json()["reason"] == "no_active_plan"
    assert _remaining(sm, seat_units) == 100
    assert jobs_for(sm, student) == []


# -- who pays ------------------------------------------------------------------


def test_own_balance_pays_when_no_seat_covers_the_quiz(ready: Ready) -> None:
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    _use_marking(client, _CostlyMarking())
    assert _submit(client, assignment_id).status_code == 200
    (job,) = jobs_for(sm, student)
    assert (job.action, job.status, job.charged, job.teacher_member_id) == (
        "mark_quiz",
        UsageJobStatus.settled,
        4,
        None,
    )
    assert _remaining(sm, own) == 96


def test_a_covering_seat_pays_before_the_students_own_balance(ready: Ready) -> None:
    client, student, teacher, assignment_id, sm = ready
    own = give(sm, student, units=100)
    member = seat(
        sm, teacher=teacher, student=student, subjects=["0625"], actions=[MeteredAction.MARK_QUIZ]
    )
    seat_units = seat_grant(sm, student=student, member_id=member, units=100)
    _use_marking(client, _CostlyMarking())
    assert _submit(client, assignment_id).status_code == 200
    (job,) = jobs_for(sm, student)
    assert (job.status, job.charged, job.teacher_member_id) == (UsageJobStatus.settled, 4, member)
    assert _remaining(sm, seat_units) == 96
    assert _remaining(sm, own) == 100


def test_a_seat_without_the_action_does_not_pay(ready: Ready) -> None:
    client, student, teacher, assignment_id, sm = ready
    own = give(sm, student, units=100)
    member = seat(
        sm,
        teacher=teacher,
        student=student,
        subjects=["0625"],
        actions=[MeteredAction.GENERATE_FLASHCARDS],
    )
    seat_units = seat_grant(sm, student=student, member_id=member, units=100)
    _use_marking(client, _CostlyMarking())
    assert _submit(client, assignment_id).status_code == 200
    assert _remaining(sm, seat_units) == 100
    assert _remaining(sm, own) == 96


# -- failures release ----------------------------------------------------------


@pytest.mark.parametrize("error", ["model refused", "integrity check failed: low coverage"])
def test_a_recorded_marking_error_is_released_and_charges_nothing(ready: Ready, error: str) -> None:
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    _use_marking(client, _CostlyMarking(error=error))
    assert _submit(client, assignment_id).status_code == 200
    (job,) = jobs_for(sm, student)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)
    assert _remaining(sm, own) == 100


@pytest.mark.parametrize("failure", [QuizMarkingError("state race"), RuntimeError("thread died")])
def test_a_marking_thread_that_raises_is_released_and_charges_nothing(
    ready: Ready, failure: Exception
) -> None:
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    _use_marking(client, _CostlyMarking(raises=failure))
    assert _submit(client, assignment_id).status_code == 200
    (job,) = jobs_for(sm, student)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)
    assert _remaining(sm, own) == 100


def test_a_superseded_run_leaves_the_hold_to_the_newer_run(ready: Ready) -> None:
    """Option B: the run that lost its claim neither settles nor releases (the newer run does)."""
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    marking = _CostlyMarking()
    marking.claim_lost = True
    _use_marking(client, marking)
    assert _submit(client, assignment_id).status_code == 200
    (job,) = jobs_for(sm, student)
    assert (job.status, job.charged) == (UsageJobStatus.open, 0)
    assert _remaining(sm, own) == 100


def test_a_sweep_requeue_reattaches_to_the_submit_hold(
    ready: Ready, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep re-enqueues with only ``submissionId``: the worker finds the hold again."""
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    marking = _CostlyMarking()
    _use_marking(client, marking)
    _QueuedThread.pending = []
    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=_QueuedThread))
    assert _submit(client, assignment_id).status_code == 200  # this task is lost, never run
    (held,) = jobs_for(sm, student)
    with sm() as session:
        submission_id = session.scalars(
            select(QuizSubmission.id).where(QuizSubmission.student_id == student)
        ).one()
    outcome = internal_tasks.quiz_marking(
        {"submissionId": str(submission_id)},
        marking,  # type: ignore[arg-type]
        enforcing_meter(sm),
        SimpleNamespace(tasks=TasksSettings()),  # type: ignore[arg-type]
    )
    assert outcome == {"outcome": "ran"}
    assert [(j.job_id, j.status, j.charged) for j in jobs_for(sm, student)] == [
        (held.job_id, UsageJobStatus.settled, 4)
    ]
    assert _remaining(sm, own) == 96


def test_a_thread_that_cannot_start_releases_the_hold(
    ready: Ready, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    _use_marking(client, _CostlyMarking())

    class _NoThread:
        def __init__(self, target: Callable[[], None], daemon: bool, *, name: str) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=_NoThread))
    assert _submit(client, assignment_id).status_code == 200
    (job,) = jobs_for(sm, student)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)
    assert _remaining(sm, own) == 100


# -- no double charge, no hold for a refused submit ----------------------------


def test_a_resubmit_is_refused_and_charges_once(ready: Ready) -> None:
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    marking = _CostlyMarking()
    _use_marking(client, marking)
    assert _submit(client, assignment_id).status_code == 200
    assert _submit(client, assignment_id).status_code == 422
    jobs = jobs_for(sm, student)
    # The hold is placed in submit's own transaction, so a refused submit places none.
    assert [j.status for j in jobs] == [UsageJobStatus.settled]
    assert sum(j.charged for j in jobs) == 4
    assert len(marking.calls) == 1
    assert _remaining(sm, own) == 96


def test_a_submit_before_opening_the_quiz_is_refused_and_holds_nothing(
    ready: Ready, quiz_service: QuizService, class_service: ClassService
) -> None:
    client, _, _, _, sm = ready
    _, class_id, other_assignment = _quiz._assigned_quiz(quiz_service, class_service, sm)
    late = _quiz._enroll(sm, class_id)
    _quiz._auth_as(client, late, Role.student)
    own = give(sm, late, units=100)
    marking = _CostlyMarking()
    _use_marking(client, marking)
    assert _submit(client, other_assignment).status_code == 422
    assert jobs_for(sm, late) == []  # the hold is placed in submit's transaction, if at all
    assert _remaining(sm, own) == 100
    assert marking.calls == []


# -- ownership ------------------------------------------------------------------


def test_a_foreign_assignment_is_403_with_no_hold(ready: Ready) -> None:
    client, _, _, assignment_id, sm = ready
    outsider = seed_user(sm, Role.student)
    own = give(sm, outsider, units=100)
    _quiz._auth_as(client, outsider, Role.student)
    marking = _CostlyMarking()
    _use_marking(client, marking)
    resp = _submit(client, assignment_id)
    assert resp.status_code == 403
    assert jobs_for(sm, outsider) == []
    assert _remaining(sm, own) == 100
    assert marking.calls == []


def test_a_foreign_assignment_is_not_billed_even_with_a_seat_for_its_subject(
    ready: Ready,
) -> None:
    client, _, teacher, assignment_id, sm = ready
    outsider = seed_user(sm, Role.student)
    member = seat(
        sm, teacher=teacher, student=outsider, subjects=["0625"], actions=[MeteredAction.MARK_QUIZ]
    )
    seat_units = seat_grant(sm, student=outsider, member_id=member, units=100)
    _quiz._auth_as(client, outsider, Role.student)
    _use_marking(client, _CostlyMarking())
    assert _submit(client, assignment_id).status_code == 403
    assert jobs_for(sm, outsider) == []
    assert _remaining(sm, seat_units) == 100


def test_an_unknown_assignment_is_404_with_no_hold(ready: Ready) -> None:
    client, student, _, _, sm = ready
    give(sm, student, units=100)
    resp = _submit(client, str(uuid.uuid4()))
    assert resp.status_code == 404
    assert jobs_for(sm, student) == []


def test_a_malformed_assignment_id_keeps_todays_422_with_no_hold(ready: Ready) -> None:
    client, student, _, _, sm = ready
    give(sm, student, units=100)
    assert _submit(client, "not-a-uuid").status_code == 422
    assert jobs_for(sm, student) == []


# -- a student-targeted (placement / practice) assignment ----------------------


def test_a_self_assigned_quiz_is_billed_to_the_student(ready: Ready) -> None:
    """Placement and practice assignments target the student directly (no class)."""
    client, student, teacher, class_assignment_id, sm = ready
    with sm() as session:
        quiz_id = session.scalars(
            select(QuizAssignment.quiz_id).where(
                QuizAssignment.id == uuid.UUID(class_assignment_id)
            )
        ).one()
    with sm.begin() as session:
        direct = QuizAssignment(quiz_id=quiz_id, student_id=student, assigned_by=teacher)
        session.add(direct)
        session.flush()
        direct_id = str(direct.id)
    own = give(sm, student, units=100)
    client.get(f"/api/student/quizzes/{direct_id}")
    marking = _CostlyMarking()
    _use_marking(client, marking)
    with sm() as session:
        target = quiz_assignment_target(session, student_id=str(student), assignment_id=direct_id)
    assert target is not None
    assert (target.subject_code, target.input_count) == ("0625", 1)
    assert _submit(client, direct_id).status_code == 200
    (job,) = jobs_for(sm, student)
    assert (job.action, job.status, job.charged) == ("mark_quiz", UsageJobStatus.settled, 4)
    assert len(marking.calls) == 1
    assert _remaining(sm, own) == 96


# -- a re-submit at (nearly) zero balance --------------------------------------


def test_a_resubmit_without_balance_is_402_not_422_and_adds_no_job(ready: Ready) -> None:
    """The hold is checked before ``submit``, so an unfunded re-submit gets the 402.

    Pinned as the accepted trade-off: the ledger is untouched (no new job, nothing charged
    twice), and the quiz was already submitted and marked once.
    """
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=5)  # the estimate's high end is 5; the first mark costs 4
    _use_marking(client, _CostlyMarking())
    assert _submit(client, assignment_id).status_code == 200
    assert _remaining(sm, own) == 1
    resp = _submit(client, assignment_id)
    assert resp.status_code == 402
    assert resp.json()["reason"] == "insufficient_credits"
    assert [j.status for j in jobs_for(sm, student)] == [UsageJobStatus.settled]
    assert _remaining(sm, own) == 1
    assert _submission_status(sm, student) == "submitted"


# -- the accepted ownership race: target unreadable, submit accepted ------------


def test_an_accepted_submit_with_no_readable_target_still_marks_unmetered(
    ready: Ready, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the target read misses an assignment ``submit`` then accepts (enrolment landed in
    between), the submission is already recorded: a late 402 would strand it unmarked.
    Marking runs without a hold, the balance is untouched, and the cost is logged against
    the student."""
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=100)
    marking = _CostlyMarking()
    _use_marking(client, marking)
    monkeypatch.setattr(quiz_router, "quiz_assignment_target", lambda *args, **kwargs: None)
    with capture_logs() as logs:
        resp = _submit(client, assignment_id)
    assert resp.status_code == 200
    assert _submission_status(sm, student) == "submitted"
    assert len(marking.calls) == 1
    assert jobs_for(sm, student) == []
    assert _remaining(sm, own) == 100
    events = {entry["event"]: entry for entry in logs}
    assert events["quiz_submit_unmetered"]["user_id"] == str(student)
    assert events["quiz_submit_unmetered"]["submission_id"] == str(marking.calls[0])
    assert events["usage_unmetered_cost"]["actor_user_id"] == str(student)
    assert events["usage_unmetered_cost"]["cost_usd"] == "0.004"


# -- the queued hold expired and the balance ran out before the thread started ---


class _QueuedThread:
    """Holds the marking thread's target until the test starts it (a queued job)."""

    pending: ClassVar[list[Callable[[], None]]] = []

    def __init__(self, target: Callable[[], None], daemon: bool, *, name: str) -> None:
        self._target = target

    def start(self) -> None:
        _QueuedThread.pending.append(self._target)


def test_a_hold_that_cannot_be_restored_marks_nothing_and_records_why(
    ready: Ready, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`job.run()` raises UsageBlocked on entry: no model call, nothing charged, and the
    submission carries a marking_error instead of silently staying unmarked."""
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=5)  # exactly the estimate's high end
    marking = _CostlyMarking()
    _use_marking(client, marking)
    _QueuedThread.pending = []
    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=_QueuedThread))
    assert _submit(client, assignment_id).status_code == 200
    (queued,) = _QueuedThread.pending
    # The sweeper returns the queued hold, and another job spends the balance.
    with sm.begin() as session:
        assert UsageLedger(session).expire_stale_jobs(now=NOW + timedelta(days=1)) == 1
    meter = enforcing_meter(sm)
    meter.reserve(
        meter.authorize(
            UsageRequest(
                actor_user_id=student,
                actor_role=Role.student,
                action=MeteredAction.MARK_QUIZ,
                subject_code="0625",
                input_count=1,
            )
        )
    )
    with capture_logs() as logs:
        queued()
    assert marking.calls == []
    assert len(marking.failures) == 1
    assert marking.failures[0][1] == internal_tasks._MARKING_BLOCKED_MESSAGE
    assert [e["reason"] for e in logs if e["event"] == "quiz_marking_blocked_before_start"] == [
        "insufficient_credits"
    ]
    assert not any(e["event"] == "quiz_marking_trigger_unexpected_error" for e in logs)
    assert sorted(j.status.value for j in jobs_for(sm, student)) == ["expired", "open"]
    assert sum(j.charged for j in jobs_for(sm, student)) == 0
    assert _remaining(sm, own) == 5


def test_record_marking_failure_sets_the_error_and_keeps_the_submission_submitted(
    ready: Ready,
) -> None:
    client, student, _, assignment_id, sm = ready
    give(sm, student, units=100)
    _use_marking(client, _CostlyMarking())
    assert _submit(client, assignment_id).status_code == 200
    service = QuizMarkingService(sm, MagicMock(), MagicMock())
    with sm() as session:
        submission_id = session.scalars(
            select(QuizSubmission.id).where(QuizSubmission.student_id == student)
        ).one()
    assert service.record_marking_failure(submission_id, "usage ran out") is True
    with sm() as session:
        row = session.get(QuizSubmission, submission_id)
        assert row is not None
        assert (row.status.value, row.marking_error) == ("submitted", "usage ran out")
        row.status = QuizSubmissionStatus.marked
        row.marking_error = None
        session.commit()
    # A marked submission is never given an error; an unknown id writes nothing.
    assert service.record_marking_failure(submission_id, "late") is False
    assert service.record_marking_failure(uuid.uuid4(), "unknown") is False
    with sm() as session:
        row = session.get(QuizSubmission, submission_id)
        assert row is not None
        assert row.marking_error is None


def test_a_ledger_that_cannot_restart_the_hold_marks_nothing_and_records_why(
    ready: Ready, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`job.run()` raises UsageUnavailable on entry: no model call, nothing charged, and a
    plain marking_error instead of a silent stall."""
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=50)
    marking = _CostlyMarking()
    _use_marking(client, marking)
    _QueuedThread.pending = []
    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=_QueuedThread))
    assert _submit(client, assignment_id).status_code == 200
    (queued,) = _QueuedThread.pending

    def _unavailable(_self: MeteredJob) -> None:
        raise UsageUnavailable

    monkeypatch.setattr(MeteredJob, "_restart_clock", _unavailable)
    with capture_logs() as logs:
        queued()
    assert marking.calls == []
    assert [text for _sid, text in marking.failures] == [USAGE_UNAVAILABLE_MESSAGE]
    assert [e["event"] for e in logs if e["event"].startswith("quiz_marking_unavailable")] == [
        "quiz_marking_unavailable_before_start"
    ]
    assert not any(e["event"] == "quiz_marking_trigger_unexpected_error" for e in logs)
    assert sum(j.charged for j in jobs_for(sm, student)) == 0
    assert _remaining(sm, own) == 50


def test_a_real_extend_failure_marks_nothing_releases_the_job_and_records_why(
    ready: Ready, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ledger itself fails (nothing forced on ``MeteredJob``): the hold's renewal.

    The marking thread starts after less than a whole ``job_timeout`` of lease is left, and
    ``UsageLedger.extend`` fails both attempts, so ``_restart_clock`` raises
    ``UsageUnavailable`` itself. No model call is made, the job ends ``released``, the
    balance is whole and the submission records the plain sentence.
    """
    client, student, _, assignment_id, sm = ready
    own = give(sm, student, units=50)
    clock = [NOW]
    meter = UsageMeter(sm, enforce=True, now=lambda: clock[0])
    client.app.dependency_overrides[get_usage_meter] = lambda: meter  # type: ignore[attr-defined]
    marking = _CostlyMarking()
    _use_marking(client, marking)
    _QueuedThread.pending = []
    monkeypatch.setattr(tasks, "threading", SimpleNamespace(Thread=_QueuedThread))
    assert _submit(client, assignment_id).status_code == 200
    (queued,) = _QueuedThread.pending
    clock[0] = NOW + JOB_SLACK + timedelta(minutes=1)  # under one job_timeout of lease left
    extends: list[int] = []

    def _ledger_down(*_a: object, **_k: object) -> object:
        extends.append(1)
        raise OperationalError("UPDATE", {}, Exception("ledger down"))

    monkeypatch.setattr(UsageLedger, "extend", _ledger_down)
    queued()
    assert len(extends) == 2  # the run's own extend and its one retry
    assert marking.calls == []
    assert [text for _sid, text in marking.failures] == [USAGE_UNAVAILABLE_MESSAGE]
    (job,) = jobs_for(sm, student)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)
    assert _remaining(sm, own) == 50
