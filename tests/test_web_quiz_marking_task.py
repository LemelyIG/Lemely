"""Quiz marking runs as a task: submit enqueues it, the worker route claims and marks it.

No database and no Gemini: the taking, marking and XP services are fakes.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from lemely.db.models.enums import QuizSubmissionStatus, Role
from lemely.db.quiz_marking_repo import QuizMarkingError
from lemely.db.quiz_taking_repo import SubmitResultRow
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_quiz_marking_service,
    get_quiz_taking_service,
    get_task_enqueuer,
    get_xp_service,
)
from lemely.web.tasks import TaskEnqueueError, TaskSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SUBMISSION_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
TASK_PATH = "/api/internal/tasks/quiz-marking"
SECRET = {"X-Cron-Secret": "s"}


class _FakeTaking:
    def submit(self, user_id: str, assignment_id: str) -> SubmitResultRow:
        return SubmitResultRow(
            submission_id=SUBMISSION_ID,
            submission_status=QuizSubmissionStatus.submitted,
            answered_count=1,
            unanswered_count=0,
            subject_code="0580",
        )


class _RecordingEnqueuer:
    def __init__(self, error: Exception | None = None) -> None:
        self.specs: list[TaskSpec] = []
        self._error = error

    def enqueue(self, spec: TaskSpec) -> bool:
        self.specs.append(spec)
        if self._error is not None:
            raise self._error
        return True


class _FakeMarking:
    def __init__(self, *, claim: bool, error: Exception | None = None) -> None:
        self._claim = claim
        self._error = error
        self.marked: list[str] = []

    def claim_marking(self, submission_id: str) -> bool:
        return self._claim

    def mark_submission(self, submission_id: str) -> None:
        self.marked.append(submission_id)
        if self._error is not None:
            raise self._error


@pytest.fixture
def submit_client() -> Iterator[Callable[[_RecordingEnqueuer], TestClient]]:
    app = create_app()

    def build(enqueuer: _RecordingEnqueuer) -> TestClient:
        app.dependency_overrides[get_auth_context] = lambda: AuthContext(
            user_id=str(uuid.uuid4()), role=Role.student.value
        )
        app.dependency_overrides[get_quiz_taking_service] = lambda: _FakeTaking()
        app.dependency_overrides[get_xp_service] = lambda: MagicMock()
        app.dependency_overrides[get_task_enqueuer] = lambda: enqueuer
        return TestClient(app)

    yield build
    app.dependency_overrides.clear()


def test_submit_enqueues_marking_once(
    submit_client: Callable[[_RecordingEnqueuer], TestClient],
) -> None:
    enqueuer = _RecordingEnqueuer()
    resp = submit_client(enqueuer).post("/api/student/quizzes/a1/submit")
    assert resp.status_code == 200
    assert enqueuer.specs == [
        TaskSpec(
            name=f"quiz-mark-{SUBMISSION_ID}",
            path=TASK_PATH,
            payload={"submissionId": str(SUBMISSION_ID)},
        )
    ]


def test_submit_survives_an_enqueue_failure(
    submit_client: Callable[[_RecordingEnqueuer], TestClient],
) -> None:
    enqueuer = _RecordingEnqueuer(TaskEnqueueError("boom"))
    with capture_logs() as logs:
        resp = submit_client(enqueuer).post("/api/student/quizzes/a1/submit")
    assert resp.status_code == 200
    assert resp.json()["submissionStatus"] == "submitted"
    assert any(e["event"] == "quiz_marking_enqueue_failed" for e in logs)


def _worker(worker_app_factory: Callable[..., TestClient], marking: _FakeMarking) -> TestClient:
    client = worker_app_factory(worker=True, secret="s")
    client.app.dependency_overrides[get_quiz_marking_service] = lambda: marking  # type: ignore[union-attr]
    return client


def test_handler_skips_when_the_claim_is_taken(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    marking = _FakeMarking(claim=False)
    resp = _worker(worker_app_factory, marking).post(
        TASK_PATH, headers=SECRET, json={"submissionId": str(SUBMISSION_ID)}
    )
    assert resp.status_code == 200
    assert resp.json() == {"outcome": "skipped"}
    assert marking.marked == []


def test_handler_marks_once_and_maps_failure(worker_app_factory: Callable[..., TestClient]) -> None:
    marking = _FakeMarking(claim=True)
    client = _worker(worker_app_factory, marking)
    resp = client.post(TASK_PATH, headers=SECRET, json={"submissionId": str(SUBMISSION_ID)})
    assert resp.json() == {"outcome": "ran"}
    assert marking.marked == [str(SUBMISSION_ID)]

    failing = _FakeMarking(claim=True, error=RuntimeError("bug"))
    client.app.dependency_overrides[get_quiz_marking_service] = lambda: failing  # type: ignore[union-attr]
    resp = client.post(TASK_PATH, headers=SECRET, json={"submissionId": str(SUBMISSION_ID)})
    assert resp.status_code == 200
    assert resp.json() == {"outcome": "failed"}
    assert failing.marked == [str(SUBMISSION_ID)]


def test_handler_maps_a_marking_rejection_to_failed(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    marking = _FakeMarking(claim=True, error=QuizMarkingError("bad state"))
    resp = _worker(worker_app_factory, marking).post(
        TASK_PATH, headers=SECRET, json={"submissionId": str(SUBMISSION_ID)}
    )
    assert resp.status_code == 200
    assert resp.json() == {"outcome": "failed"}


@pytest.mark.parametrize("body", [{}, {"submissionId": "not-a-uuid"}])
def test_handler_rejects_a_bad_payload(
    worker_app_factory: Callable[..., TestClient], body: dict[str, str]
) -> None:
    marking = _FakeMarking(claim=True)
    resp = _worker(worker_app_factory, marking).post(TASK_PATH, headers=SECRET, json=body)
    assert resp.status_code == 422
    assert marking.marked == []


def test_handler_requires_the_secret(worker_app_factory: Callable[..., TestClient]) -> None:
    marking = _FakeMarking(claim=True)
    resp = _worker(worker_app_factory, marking).post(
        TASK_PATH, json={"submissionId": str(SUBMISSION_ID)}
    )
    assert resp.status_code == 403
    assert marking.marked == []
