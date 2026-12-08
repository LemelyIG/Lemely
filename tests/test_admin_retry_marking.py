"""Admin "Retry marking": one person-requested paid run, never a takeover of a live one.

Each test gets its own throwaway ``lemely_test_*`` database (``pg_sessionmaker`` from
``tests/test_quiz_marking_repo.py``). Every submission is all-MCQ and the Gemini client asserts
it is never called, so no test spends a paid model run. The route tests swap the marking
enqueuer for a recorder: nothing is marked inside a request.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Protocol

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models.admin_audit import AdminAuditLog
from lemely.db.models.enums import QuizSubmissionStatus, Role
from lemely.db.models.quizzes import QuizSubmission
from lemely.db.models.users import User
from lemely.db.quiz_marking_repo import (
    MARKING_ABANDONED,
    MARKING_FAILED,
    MARKING_INTERRUPTED,
    RETRY_AUDIT_ACTION,
    RETRY_AUDIT_TARGET,
    QuizMarkingNotFoundError,
    QuizMarkingService,
    RetryRequest,
)
from lemely.web.app import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_marking_enqueuer,
    get_quiz_marking_service,
)
from lemely.web.routers import internal_tasks
from lemely.web.routers.internal_tasks import QUIZ_MARKING_TASK_PATH, run_quiz_marking
from lemely.web.tasks import InlineEnqueuer, TaskEnqueueError, TaskSpec
from tests.test_quiz_marking_repo import (  # noqa: F401  (fixtures are used by name)
    _assigned_quiz,
    _enroll,
    _never_called_gemini_client,
    _seed_user,
    _submit_with_answer,
    attempt_repo,
    bank_service,
    class_service,
    pg_sessionmaker,
    quiz_service,
    taking_service,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.class_repo import ClassService
    from lemely.db.quiz_repo import QuizService
    from lemely.db.quiz_taking_repo import QuizTakingService

    class MakeSubmission(Protocol):
        def __call__(self, *, submit: bool = True) -> uuid.UUID: ...

    class WorkerAppFactory(Protocol):
        def __call__(
            self, *, worker: bool, secret: str | None, backend_routes: bool = False
        ) -> TestClient: ...


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def marking(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempt_repo: AttemptRepository,  # noqa: F811
    tmp_path: Path,
) -> QuizMarkingService:
    return QuizMarkingService(pg_sessionmaker, attempt_repo, _never_called_gemini_client(tmp_path))


@pytest.fixture
def admin_id(pg_sessionmaker: sessionmaker[Session]) -> uuid.UUID:  # noqa: F811
    return _seed_user(pg_sessionmaker, Role.platform_admin, display_name="Ops")


@pytest.fixture
def make_submission(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_service: QuizService,  # noqa: F811
    class_service: ClassService,  # noqa: F811
    taking_service: QuizTakingService,  # noqa: F811
) -> MakeSubmission:
    def make(*, submit: bool = True) -> uuid.UUID:
        _teacher, class_id, assignment_id = _assigned_quiz(
            quiz_service, class_service, pg_sessionmaker, mcq=True
        )
        student = _enroll(pg_sessionmaker, class_id)
        if submit:
            return _submit_with_answer(taking_service, student, assignment_id, answer_text="B")
        taking_service.get_take(student, assignment_id)
        with pg_sessionmaker() as session:
            return session.scalars(
                sa.select(QuizSubmission.id).where(QuizSubmission.student_id == student)
            ).one()

    return make


def _set(sm: sessionmaker[Session], sid: uuid.UUID, **values: object) -> None:
    with sm.begin() as session:
        session.execute(sa.update(QuizSubmission).where(QuizSubmission.id == sid).values(**values))


def _claimed_minutes_ago(sm: sessionmaker[Session], sid: uuid.UUID, minutes: int) -> None:
    _set(
        sm,
        sid,
        marking_claimed_at=sa.func.now() - sa.literal(timedelta(minutes=minutes), sa.Interval()),
    )


def _row(sm: sessionmaker[Session], sid: uuid.UUID) -> QuizSubmission:
    with sm() as session:
        row = session.get(QuizSubmission, sid)
        assert row is not None
        return row


def _audit(sm: sessionmaker[Session]) -> list[AdminAuditLog]:
    with sm() as session:
        return list(session.scalars(sa.select(AdminAuditLog).order_by(AdminAuditLog.created_at)))


# ── The claim: who may start a retry ──────────────────────────────────────────


def test_a_failed_submission_is_claimed_and_the_retry_audited(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)

    request = marking.request_retry(sid, admin_id=admin_id)

    assert request.outcome == "queued"
    assert request.claim is not None
    row = _row(pg_sessionmaker, sid)
    assert row.marking_error is None
    assert row.marking_claimed_at == request.claim
    (entry,) = _audit(pg_sessionmaker)
    assert entry.action == RETRY_AUDIT_ACTION
    assert entry.target_kind == RETRY_AUDIT_TARGET
    assert entry.target_id == sid
    assert entry.admin_user_id == admin_id
    assert entry.reason.strip()
    assert entry.before is not None
    assert entry.before["markingProblem"] == MARKING_ABANDONED
    assert entry.after == {"outcome": "queued"}


@pytest.mark.parametrize("minutes", [0, 44])
def test_a_live_run_is_never_taken_over(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    minutes: int,
) -> None:
    sid = make_submission()
    _claimed_minutes_ago(pg_sessionmaker, sid, minutes)
    live = _row(pg_sessionmaker, sid).marking_claimed_at

    request = marking.request_retry(sid, admin_id=admin_id)

    assert request.outcome == "still_running"
    assert request.claim is None
    assert _row(pg_sessionmaker, sid).marking_claimed_at == live
    (entry,) = _audit(pg_sessionmaker)
    assert entry.after == {"outcome": "refused", "reason": "still_running"}


def test_a_claim_older_than_the_deadline_is_taken_over(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _claimed_minutes_ago(pg_sessionmaker, sid, 46)

    assert marking.request_retry(sid, admin_id=admin_id).outcome == "queued"


def test_a_marked_or_unsubmitted_quiz_is_refused_and_audited(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    marked = make_submission()
    assert marking.mark_submission(marked).status == QuizSubmissionStatus.marked
    unsubmitted = make_submission(submit=False)

    assert marking.request_retry(marked, admin_id=admin_id).outcome == "already_marked"
    assert marking.request_retry(unsubmitted, admin_id=admin_id).outcome == "not_submitted"
    assert [e.after for e in _audit(pg_sessionmaker)] == [
        {"outcome": "refused", "reason": "already_marked"},
        {"outcome": "refused", "reason": "not_submitted"},
    ]


def test_an_unknown_submission_raises_and_writes_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
) -> None:
    with pytest.raises(QuizMarkingNotFoundError):
        marking.request_retry(uuid.uuid4(), admin_id=admin_id)
    assert _audit(pg_sessionmaker) == []


def test_releasing_a_retry_that_was_not_queued_records_why(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    request = marking.request_retry(sid, admin_id=admin_id)
    assert request.claim is not None

    assert marking.release_retry(sid, request, admin_id=admin_id) is True

    row = _row(pg_sessionmaker, sid)
    assert row.marking_error == MARKING_ABANDONED  # the row is as it was before the retry
    assert row.marking_claimed_at is None
    assert _audit(pg_sessionmaker)[-1].after == {"outcome": "not_queued"}
    # The released row can be retried again straight away.
    assert marking.request_retry(sid, admin_id=admin_id).outcome == "queued"


# ── The hand-off: one delivery of a retry marks, never two ────────────────────


def test_only_one_delivery_takes_over_a_retry_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    claim = marking.request_retry(sid, admin_id=admin_id).claim
    assert claim is not None

    first = marking.hand_off_claim(sid, claim)
    assert first is not None
    assert first != claim
    assert marking.hand_off_claim(sid, claim) is None
    assert _row(pg_sessionmaker, sid).marking_claimed_at == first


def test_the_worker_marks_a_retry_once_under_its_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    claim = marking.request_retry(sid, admin_id=admin_id).claim
    assert claim is not None

    assert run_quiz_marking(str(sid), marking, handoff=claim) == "ran"
    assert run_quiz_marking(str(sid), marking, handoff=claim) == "skipped"
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.marked


def test_a_plain_delivery_never_runs_on_a_retry_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    assert marking.request_retry(sid, admin_id=admin_id).claim is not None

    assert run_quiz_marking(str(sid), marking) == "skipped"
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.submitted


# ── The list of submissions needing attention ─────────────────────────────────


def test_the_attention_list_shows_failed_and_lost_runs_in_plain_words(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    abandoned = make_submission()
    _set(pg_sessionmaker, abandoned, marking_error=MARKING_ABANDONED)
    crashed = make_submission()
    _set(
        pg_sessionmaker,
        crashed,
        marking_error="psycopg.OperationalError: host db-1 refused",
    )
    lapsed = make_submission()
    _claimed_minutes_ago(pg_sessionmaker, lapsed, 50)
    live = make_submission()
    _claimed_minutes_ago(pg_sessionmaker, live, 5)
    marked = make_submission()
    marking.mark_submission(marked)

    rows = {row.submission_id: row for row in marking.submissions_needing_attention()}

    assert set(rows) == {abandoned, crashed, lapsed}
    assert rows[abandoned].problem == MARKING_ABANDONED
    assert "psycopg" not in rows[crashed].problem
    assert "db-1" not in rows[crashed].problem
    assert rows[lapsed].problem
    assert rows[lapsed].last_attempt_at is not None
    assert all(row.state == "needs_retry" for row in rows.values())
    assert rows[abandoned].student_name == "Amira"
    assert rows[abandoned].quiz_title


def test_a_retry_in_flight_stays_listed_as_marking(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    marking.request_retry(sid, admin_id=admin_id)

    (row,) = marking.submissions_needing_attention()

    assert row.submission_id == sid
    assert row.state == "marking"


# ── The routes ────────────────────────────────────────────────────────────────


class _RecordingEnqueuer:
    def __init__(self, *, fail: bool = False) -> None:
        self.specs: list[TaskSpec] = []
        self.fail = fail

    def enqueue(self, spec: TaskSpec) -> bool:
        if self.fail:
            raise TaskEnqueueError("queue down")
        self.specs.append(spec)
        return True


def _client(
    marking: QuizMarkingService, enqueuer: _RecordingEnqueuer, admin_id: uuid.UUID
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_quiz_marking_service] = lambda: marking
    app.dependency_overrides[get_marking_enqueuer] = lambda: enqueuer
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(admin_id), role=Role.platform_admin.value
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _retry_url(sid: uuid.UUID) -> str:
    return f"/api/admin/quiz-submissions/{sid}/retry-marking"


def test_the_route_queues_a_retry_with_its_claim_and_answers_202(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    enqueuer = _RecordingEnqueuer()

    for client in _client(marking, enqueuer, admin_id):
        response = client.post(_retry_url(sid))

    assert response.status_code == 202
    assert response.json() == {"submissionId": str(sid), "state": "queued"}
    (spec,) = enqueuer.specs
    assert spec.path == QUIZ_MARKING_TASK_PATH
    claim: datetime | None = _row(pg_sessionmaker, sid).marking_claimed_at
    assert claim is not None
    assert spec.payload == {"submissionId": str(sid), "claim": claim.isoformat()}
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.submitted  # not marked inline
    assert _audit(pg_sessionmaker)[-1].admin_user_id == admin_id


def test_a_second_click_is_refused_while_the_first_retry_runs(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    enqueuer = _RecordingEnqueuer()

    for client in _client(marking, enqueuer, admin_id):
        assert client.post(_retry_url(sid)).status_code == 202
        second = client.post(_retry_url(sid))

    assert second.status_code == 409
    assert second.json()["detail"] == "Marking is already running for this quiz."
    assert len(enqueuer.specs) == 1


def test_the_route_refuses_in_plain_words_and_404s_an_unknown_id(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    marked = make_submission()
    marking.mark_submission(marked)
    unsubmitted = make_submission(submit=False)
    enqueuer = _RecordingEnqueuer()

    for client in _client(marking, enqueuer, admin_id):
        done = client.post(_retry_url(marked))
        open_ = client.post(_retry_url(unsubmitted))
        missing = client.post(_retry_url(uuid.uuid4()))

    assert (done.status_code, done.json()["detail"]) == (409, "This quiz is already marked.")
    assert (open_.status_code, open_.json()["detail"]) == (
        409,
        "This quiz has not been submitted yet.",
    )
    assert missing.status_code == 404
    assert enqueuer.specs == []


def test_a_queue_failure_releases_the_claim_and_answers_503(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)

    for client in _client(marking, _RecordingEnqueuer(fail=True), admin_id):
        response = client.post(_retry_url(sid))

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "We couldn't confirm the retry started. "
        "Check this list again in a minute before trying again."
    )
    assert _row(pg_sessionmaker, sid).marking_error == MARKING_ABANDONED
    assert [e.after for e in _audit(pg_sessionmaker)] == [
        {"outcome": "queued"},
        {"outcome": "not_queued"},
    ]


def test_the_attention_route_lists_rows_for_the_console(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)

    for client in _client(marking, _RecordingEnqueuer(), admin_id):
        response = client.get("/api/admin/quiz-submissions/attention")

    assert response.status_code == 200
    (item,) = response.json()["items"]
    assert item["submissionId"] == str(sid)
    assert item["studentName"] == "Amira"
    assert item["problem"] == MARKING_ABANDONED
    assert item["state"] == "needs_retry"
    assert set(item) == {
        "submissionId",
        "studentName",
        "quizTitle",
        "submittedAt",
        "lastAttemptAt",
        "problem",
        "state",
    }


# ── Review round: a released claim, the audit's words, the claim's wiring ─────


class _CreatedThenTimedOut(_RecordingEnqueuer):
    """Cloud Tasks created the task, then the reply timed out: the route sees a failure."""

    def enqueue(self, spec: TaskSpec) -> bool:
        self.specs.append(spec)
        raise TaskEnqueueError("timed out waiting for the reply")


def test_a_task_created_before_a_reply_timeout_never_runs_a_second_paid_run(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    lost = _CreatedThenTimedOut()

    for client in _client(marking, lost, admin_id):
        assert client.post(_retry_url(sid)).status_code == 503
    (late,) = lost.specs
    late_claim = internal_tasks._retry_claim(late.payload)

    # The task that was created anyway is delivered: the released claim is not handed off.
    assert run_quiz_marking(str(sid), marking, handoff=late_claim) == "skipped"
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.submitted

    # So the next press is the only run: it queues, runs once, and the late task stays dead.
    retry = _RecordingEnqueuer()
    for client in _client(marking, retry, admin_id):
        assert client.post(_retry_url(sid)).status_code == 202
    (spec,) = retry.specs
    assert (
        run_quiz_marking(str(sid), marking, handoff=internal_tasks._retry_claim(spec.payload))
        == "ran"
    )
    assert run_quiz_marking(str(sid), marking, handoff=late_claim) == "skipped"
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.marked


def test_a_claim_with_a_recorded_error_is_never_handed_off(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """Any writer of ``marking_error`` (release, the abandon sweep) ends the queued claim."""
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    claim = marking.request_retry(sid, admin_id=admin_id).claim
    assert claim is not None
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)

    assert marking.hand_off_claim(sid, claim) is None


def test_releasing_after_the_run_took_the_claim_leaves_the_run_alone(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    request = marking.request_retry(sid, admin_id=admin_id)
    assert request.claim is not None
    running = marking.hand_off_claim(sid, request.claim)
    assert running is not None

    assert marking.release_retry(sid, request, admin_id=admin_id) is False

    row = _row(pg_sessionmaker, sid)
    assert row.marking_error is None
    assert row.marking_claimed_at == running
    assert _audit(pg_sessionmaker)[-1].after == {"outcome": "unconfirmed"}


def test_the_audit_keeps_plain_words_never_the_stored_error(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error="psycopg.OperationalError: host db-1 refused")

    marking.request_retry(sid, admin_id=admin_id)

    (entry,) = _audit(pg_sessionmaker)
    assert entry.before is not None
    assert entry.before["markingProblem"] == MARKING_FAILED
    assert "db-1" not in str(entry.before)
    assert "markingError" not in entry.before


def test_the_refusal_names_the_state_the_lock_saw(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """A run finishing while the retry waits is "already marked", not "still running"."""
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    outcome: list[str] = []
    with pg_sessionmaker.begin() as finishing:
        finishing.execute(
            sa.select(QuizSubmission.id).where(QuizSubmission.id == sid).with_for_update()
        )
        worker = threading.Thread(
            target=lambda: outcome.append(marking.request_retry(sid, admin_id=admin_id).outcome)
        )
        worker.start()
        time.sleep(0.5)
        finishing.execute(
            sa.update(QuizSubmission)
            .where(QuizSubmission.id == sid)
            .values(status=QuizSubmissionStatus.marked, marking_error=None)
        )
    worker.join(timeout=10)

    assert outcome == ["already_marked"]
    assert _audit(pg_sessionmaker)[-1].before["status"] == "marked"  # type: ignore[index]


def test_a_retry_run_that_raises_records_why(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    claim = marking.request_retry(sid, admin_id=admin_id).claim
    assert claim is not None

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(marking, "mark_submission", boom)
    with pytest.raises(RuntimeError):
        run_quiz_marking(str(sid), marking, handoff=claim)  # recoverable by default

    assert _row(pg_sessionmaker, sid).marking_error == MARKING_INTERRUPTED


def test_a_refused_retry_does_not_list_a_live_run_as_a_retry(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _claimed_minutes_ago(pg_sessionmaker, sid, 5)
    assert marking.request_retry(sid, admin_id=admin_id).outcome == "still_running"

    assert marking.submissions_needing_attention() == []


def test_a_marked_quiz_with_an_old_claim_is_not_listed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    marking.mark_submission(sid)
    _claimed_minutes_ago(pg_sessionmaker, sid, 50)

    assert marking.submissions_needing_attention() == []


def test_a_student_without_a_display_name_is_listed_as_unnamed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    student = _row(pg_sessionmaker, sid).student_id
    with pg_sessionmaker.begin() as session:
        session.execute(sa.update(User).where(User.id == student).values(display_name=None))

    (row,) = marking.submissions_needing_attention()

    assert row.student_name == "Unnamed student"


def _claimed(
    marking: QuizMarkingService, sm: sessionmaker[Session], sid: uuid.UUID, admin_id: uuid.UUID
) -> datetime:
    _set(sm, sid, marking_error=MARKING_ABANDONED)
    claim = marking.request_retry(sid, admin_id=admin_id).claim
    assert claim is not None
    return claim


def test_the_worker_route_hands_off_the_claim_it_was_given(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    worker_app_factory: WorkerAppFactory,
) -> None:
    sid = make_submission()
    claim = _claimed(marking, pg_sessionmaker, sid, admin_id)
    client = worker_app_factory(worker=True, secret="s")
    app = client.app
    assert isinstance(app, FastAPI)
    app.dependency_overrides[get_quiz_marking_service] = lambda: marking
    url = "/api/internal/tasks/quiz-marking"
    secret = {"X-Cron-Secret": "s"}

    plain = client.post(url, json={"submissionId": str(sid)}, headers=secret)
    naive = client.post(
        url,
        json={"submissionId": str(sid), "claim": claim.replace(tzinfo=None).isoformat()},
        headers=secret,
    )
    first = client.post(
        url, json={"submissionId": str(sid), "claim": claim.isoformat()}, headers=secret
    )
    again = client.post(
        url, json={"submissionId": str(sid), "claim": claim.isoformat()}, headers=secret
    )

    assert plain.json() == {"outcome": "skipped"}  # a plain delivery cannot run on a retry claim
    assert naive.status_code == 422
    assert first.json() == {"outcome": "ran"}
    assert again.json() == {"outcome": "skipped"}
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.marked


def test_an_inline_retry_runs_end_to_end_under_its_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = make_submission()
    _set(pg_sessionmaker, sid, marking_error=MARKING_ABANDONED)
    monkeypatch.setattr(internal_tasks, "get_quiz_marking_service", lambda: marking)
    inline = InlineEnqueuer()

    for client in _client(marking, inline, admin_id):  # type: ignore[arg-type]
        assert client.post(_retry_url(sid)).status_code == 202

    deadline = time.monotonic() + 15
    while _row(pg_sessionmaker, sid).status != QuizSubmissionStatus.marked:
        assert time.monotonic() < deadline, "the inline retry never marked"
        time.sleep(0.1)


# ── Review rounds 3-5: a retry is one paid run, never recovered by itself ─────


def _ago(minutes: int) -> sa.ColumnElement[datetime]:
    return sa.func.now() - sa.literal(timedelta(minutes=minutes), sa.Interval())


def _lapse(sm: sessionmaker[Session], sid: uuid.UUID, *, submitted: int = 90) -> datetime:
    """Whoever holds the claim died silently 50 minutes ago; the claim token it now carries."""
    _set(sm, sid, submitted_at=_ago(submitted), marking_claimed_at=_ago(50))
    claim = _row(sm, sid).marking_claimed_at
    assert claim is not None
    return claim


def _queued(marking: QuizMarkingService, sid: uuid.UUID, admin_id: uuid.UUID) -> RetryRequest:
    retry = marking.request_retry(sid, admin_id=admin_id)
    assert retry.outcome == "queued"
    return retry


def _left_for_a_person(marking: QuizMarkingService, sid: uuid.UUID) -> None:
    assert str(sid) not in marking.stuck_submission_ids()
    assert marking.acquire_marking_claim(sid) is None


def _recovered(marking: QuizMarkingService, sid: uuid.UUID) -> None:
    assert str(sid) in marking.stuck_submission_ids()
    assert marking.acquire_marking_claim(sid) is not None


def test_a_retry_claim_names_its_audit_row_and_an_ordinary_claim_names_none(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    retry = _queued(marking, sid, admin_id)
    (entry,) = _audit(pg_sessionmaker)
    assert _row(pg_sessionmaker, sid).marking_retry_audit_id == entry.id

    assert marking.release_retry(sid, retry, admin_id=admin_id) is True
    assert _row(pg_sessionmaker, sid).marking_retry_audit_id is None
    assert marking.acquire_marking_claim(sid) is not None
    assert _row(pg_sessionmaker, sid).marking_retry_audit_id is None

    # scripts/retry_quiz_marking.py restarting a lapsed retry claim: its claim has no owner.
    again = make_submission()
    _queued(marking, again, admin_id)
    _lapse(pg_sessionmaker, again)
    assert marking.acquire_marking_claim(again, restart=True) is not None
    assert _row(pg_sessionmaker, again).marking_retry_audit_id is None


@pytest.mark.parametrize("handed_off", [False, True], ids=["queued", "handed-off"])
def test_a_lapsed_retry_claim_is_never_recovered_automatically(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    handed_off: bool,
) -> None:
    """The worker died without recording why: the sweep and a plain delivery leave it alone."""
    sid = make_submission()
    retry = _queued(marking, sid, admin_id)
    if handed_off:
        assert retry.claim is not None
        assert marking.hand_off_claim(sid, retry.claim) is not None
    _lapse(pg_sessionmaker, sid)

    _left_for_a_person(marking, sid)
    assert run_quiz_marking(str(sid), marking) == "skipped"
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.submitted
    # It waits for a person: listed as needing a retry, and a new confirmed retry takes it.
    (row,) = marking.submissions_needing_attention()
    assert row.state == "needs_retry"
    assert marking.request_retry(sid, admin_id=admin_id).outcome == "queued"


def test_ordinary_recovery_still_takes_a_lapsed_claim_nobody_retried(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    other = make_submission()
    _queued(marking, other, admin_id)  # another student's retry says nothing about this one
    _lapse(pg_sessionmaker, other)
    assert marking.acquire_marking_claim(sid) is not None
    _lapse(pg_sessionmaker, sid)

    _recovered(marking, sid)


def test_only_a_person_takes_a_lapsed_retry_claim_under_concurrent_recovery(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """Six automatic takeovers and two retries race on their own connections: one retry wins."""
    sid = make_submission()
    _queued(marking, sid, admin_id)
    _lapse(pg_sessionmaker, sid)
    start = threading.Barrier(8)
    automatic: list[datetime | None] = []
    people: list[str] = []

    def recover() -> None:
        start.wait()
        automatic.append(marking.acquire_marking_claim(sid))

    def retry() -> None:
        start.wait()
        time.sleep(0.05)  # the automatic takeovers reach the row first
        people.append(marking.request_retry(sid, admin_id=admin_id).outcome)

    threads = [threading.Thread(target=recover) for _ in range(6)]
    threads += [threading.Thread(target=retry) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert automatic == [None] * 6
    assert sorted(people) == ["queued", "still_running"]


def test_a_handed_off_retry_stays_listed_as_marking_until_its_claim_lapses(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    retry = _queued(marking, sid, admin_id)
    assert retry.claim is not None
    assert marking.hand_off_claim(sid, retry.claim) is not None

    (row,) = marking.submissions_needing_attention()
    assert row.submission_id == sid
    assert row.state == "marking"

    _lapse(pg_sessionmaker, sid)
    (row,) = marking.submissions_needing_attention()
    assert row.state == "needs_retry"


def test_an_unconfirmed_retry_puts_a_recoverable_row_back_as_it_was(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """Only the retry is cancelled: ordinary recovery resumes and the late task runs nothing."""
    sid = make_submission()
    _set(pg_sessionmaker, sid, submitted_at=_ago(60), marking_claimed_at=_ago(50))
    before = _row(pg_sessionmaker, sid).marking_claimed_at
    lost = _CreatedThenTimedOut()

    for client in _client(marking, lost, admin_id):
        assert client.post(_retry_url(sid)).status_code == 503

    row = _row(pg_sessionmaker, sid)
    assert row.marking_claimed_at == before
    assert row.marking_error is None
    assert str(sid) in marking.stuck_submission_ids()
    (late,) = lost.specs
    assert (
        run_quiz_marking(str(sid), marking, handoff=internal_tasks._retry_claim(late.payload))
        == "skipped"
    )
    assert run_quiz_marking(str(sid), marking) == "ran"  # the sweep's ordinary re-run, once
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.marked


def test_a_cancelled_retry_leaves_the_next_ordinary_run_unlisted(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """Queued, refused by the queue, put back, re-run by the sweep: an ordinary live run."""
    sid = make_submission()
    _set(pg_sessionmaker, sid, submitted_at=_ago(20))
    retry = _queued(marking, sid, admin_id)
    assert marking.release_retry(sid, retry, admin_id=admin_id) is True

    assert marking.acquire_marking_claim(sid) is not None
    assert marking.submissions_needing_attention() == []


def test_a_cancelled_retry_does_not_own_a_lapsed_ordinary_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """Request, release, ordinary acquire, the ordinary run dies: recovery takes it again."""
    sid = make_submission()
    retry = _queued(marking, sid, admin_id)
    assert marking.release_retry(sid, retry, admin_id=admin_id) is True
    assert marking.acquire_marking_claim(sid) is not None
    _lapse(pg_sessionmaker, sid)

    (row,) = marking.submissions_needing_attention()
    assert row.state == "needs_retry"
    _recovered(marking, sid)


def test_a_hand_off_claim_a_later_release_put_back_still_belongs_to_its_retry(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """Retry one handed off and died; retry two was not queued and restored retry one's claim."""
    sid = make_submission()
    first = _queued(marking, sid, admin_id)
    assert first.claim is not None
    assert marking.hand_off_claim(sid, first.claim) is not None
    dead = _lapse(pg_sessionmaker, sid)
    second = _queued(marking, sid, admin_id)
    assert marking.release_retry(sid, second, admin_id=admin_id) is True
    assert _row(pg_sessionmaker, sid).marking_claimed_at == dead

    _left_for_a_person(marking, sid)


def test_a_late_delivery_after_a_later_retrys_release_stays_the_retrys_run(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    """The case 0066 closes: retry one's claim lapses before its task is delivered; retry two
    takes it, is not queued and puts it back; retry one's delivery then hands off and dies."""
    sid = make_submission()
    _queued(marking, sid, admin_id)
    first_token = _lapse(pg_sessionmaker, sid)  # retry one's claim, lapsed, not yet delivered
    second = _queued(marking, sid, admin_id)
    assert marking.release_retry(sid, second, admin_id=admin_id) is True
    assert marking.hand_off_claim(sid, first_token) is not None  # retry one's late delivery

    (row,) = marking.submissions_needing_attention()
    assert row.state == "marking"
    _lapse(pg_sessionmaker, sid)  # and that run dies without recording why

    _left_for_a_person(marking, sid)
    (row,) = marking.submissions_needing_attention()
    assert row.state == "needs_retry"


@pytest.mark.parametrize("before", ["second-click", "older-cancelled"])
def test_only_its_own_release_ends_a_retrys_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    before: str,
) -> None:
    sid = make_submission()
    if before == "older-cancelled":
        older = _queued(marking, sid, admin_id)
        assert marking.release_retry(sid, older, admin_id=admin_id) is True
        _queued(marking, sid, admin_id)
    else:
        retry = _queued(marking, sid, admin_id)
        assert marking.request_retry(sid, admin_id=admin_id).outcome == "still_running"
        assert retry.claim is not None
        assert marking.hand_off_claim(sid, retry.claim) is not None
    _lapse(pg_sessionmaker, sid)

    _left_for_a_person(marking, sid)


def test_a_refused_retry_never_owns_a_later_ordinary_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
) -> None:
    sid = make_submission()
    assert marking.acquire_marking_claim(sid) is not None
    assert marking.request_retry(sid, admin_id=admin_id).outcome == "still_running"
    _lapse(pg_sessionmaker, sid)

    _recovered(marking, sid)


def _flaky_hand_off(marking: QuizMarkingService, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first hand-off fails in the database before anything is written; later ones work."""
    real = marking.hand_off_claim
    calls: list[int] = []

    def hand_off(submission_id: uuid.UUID | str, claim: datetime) -> datetime | None:
        calls.append(1)
        if len(calls) == 1:
            raise sa.exc.OperationalError("UPDATE quiz_submissions", {}, Exception("reset"))
        return real(submission_id, claim)

    monkeypatch.setattr(marking, "hand_off_claim", hand_off)


def test_a_hand_off_the_database_dropped_is_delivered_again(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    worker_app_factory: WorkerAppFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-2xx before any paid call, so Cloud Tasks redelivers; the hand-off still runs once."""
    sid = make_submission()
    claim = _claimed(marking, pg_sessionmaker, sid, admin_id)
    _flaky_hand_off(marking, monkeypatch)
    client = worker_app_factory(worker=True, secret="s")
    app = client.app
    assert isinstance(app, FastAPI)
    app.dependency_overrides[get_quiz_marking_service] = lambda: marking
    body = {"submissionId": str(sid), "claim": claim.isoformat()}
    secret = {"X-Cron-Secret": "s"}

    dropped = client.post("/api/internal/tasks/quiz-marking", json=body, headers=secret)
    assert dropped.status_code == 503
    assert _row(pg_sessionmaker, sid).marking_claimed_at == claim  # nothing was taken

    again = client.post("/api/internal/tasks/quiz-marking", json=body, headers=secret)
    assert again.json() == {"outcome": "ran"}
    assert _row(pg_sessionmaker, sid).status == QuizSubmissionStatus.marked


def test_a_retry_run_that_fails_after_its_hand_off_still_answers_200(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    worker_app_factory: WorkerAppFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past the hand-off a paid call may have run: a redelivery would only be skipped anyway."""
    sid = make_submission()
    claim = _claimed(marking, pg_sessionmaker, sid, admin_id)

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(marking, "mark_submission", boom)
    client = worker_app_factory(worker=True, secret="s")
    app = client.app
    assert isinstance(app, FastAPI)
    app.dependency_overrides[get_quiz_marking_service] = lambda: marking

    response = client.post(
        "/api/internal/tasks/quiz-marking",
        json={"submissionId": str(sid), "claim": claim.isoformat()},
        headers={"X-Cron-Secret": "s"},
    )

    assert (response.status_code, response.json()) == (200, {"outcome": "failed"})
    assert _row(pg_sessionmaker, sid).marking_error == MARKING_INTERRUPTED


def test_an_inline_hand_off_failure_does_not_escape_its_thread(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    marking: QuizMarkingService,
    admin_id: uuid.UUID,
    make_submission: MakeSubmission,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = make_submission()
    claim = _claimed(marking, pg_sessionmaker, sid, admin_id)
    _flaky_hand_off(marking, monkeypatch)
    monkeypatch.setattr(internal_tasks, "get_quiz_marking_service", lambda: marking)

    internal_tasks._run_inline({"submissionId": str(sid), "claim": claim.isoformat()})

    assert _row(pg_sessionmaker, sid).marking_claimed_at == claim
