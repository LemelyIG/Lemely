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

    assert marking.release_retry(sid, request.claim, admin_id=admin_id) is True

    assert _row(pg_sessionmaker, sid).marking_error == MARKING_INTERRUPTED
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
    assert _row(pg_sessionmaker, sid).marking_error == MARKING_INTERRUPTED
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
    claim = marking.request_retry(sid, admin_id=admin_id).claim
    assert claim is not None
    running = marking.hand_off_claim(sid, claim)
    assert running is not None

    assert marking.release_retry(sid, claim, admin_id=admin_id) is False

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
