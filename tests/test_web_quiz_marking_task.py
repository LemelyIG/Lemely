"""Quiz marking runs as a task: submit enqueues it, the worker route claims and marks it.

No database and no Gemini: the taking, marking and XP services are fakes.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from structlog.testing import capture_logs

from lemely.db.models.enums import QuizSubmissionStatus, Role, XpSource
from lemely.db.quiz_marking_repo import QuizMarkingError
from lemely.db.quiz_taking_repo import SubmitResultRow
from lemely.io import gemini as gemini_module
from lemely.runtime.config import TasksSettings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_quiz_marking_service,
    get_quiz_taking_service,
    get_task_enqueuer,
    get_xp_service,
)
from lemely.web.routers import internal_tasks
from lemely.web.tasks import TaskEnqueueError, TaskSpec
from lemely.web.usage import UsageMeter, get_usage_meter

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

ASSIGNMENT_ID = uuid.UUID("AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE")
SUBMIT_PATH = f"/api/student/quizzes/{str(ASSIGNMENT_ID).upper()}/submit"
SUBMISSION_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
TASK_PATH = "/api/internal/tasks/quiz-marking"
SECRET = {"X-Cron-Secret": "s"}


class _FakeTaking:
    def submit(self, user_id: str, assignment_id: uuid.UUID) -> SubmitResultRow:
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
        self.run_deadline: float | None = None
        self.run_started = 0.0

    def acquire_marking_claim(self, submission_id: str) -> datetime | None:
        return datetime.now(UTC) if self._claim else None

    def mark_submission(self, submission_id: str, *, claim: datetime | None = None) -> object:
        assert claim is not None, "the handler must mark under the claim it won"
        self.marked.append(submission_id)
        # What a paid call made now would count its wait against (``paid_call_guard`` is not here).
        self.run_deadline = gemini_module._run_deadline.get()
        self.run_started = time.monotonic()
        if self._error is not None:
            raise self._error
        return SimpleNamespace(claim_lost=False)


@pytest.fixture
def submit_client() -> Iterator[Callable[[_RecordingEnqueuer], TestClient]]:
    app = create_app()

    def build(enqueuer: _RecordingEnqueuer) -> TestClient:
        app.dependency_overrides[get_auth_context] = lambda: AuthContext(
            user_id=str(uuid.uuid4()), role=Role.student.value
        )
        app.dependency_overrides[get_quiz_taking_service] = lambda: _FakeTaking()
        app.dependency_overrides[get_usage_meter] = lambda: UsageMeter(
            sessionmaker(), enforce=False
        )
        app.dependency_overrides[get_xp_service] = lambda: MagicMock()
        app.dependency_overrides[get_task_enqueuer] = lambda: enqueuer
        return TestClient(app)

    yield build
    app.dependency_overrides.clear()


def test_submit_enqueues_marking_once(
    submit_client: Callable[[_RecordingEnqueuer], TestClient],
) -> None:
    enqueuer = _RecordingEnqueuer()
    client = submit_client(enqueuer)
    xp_service = MagicMock()
    client.app.dependency_overrides[get_xp_service] = lambda: xp_service  # type: ignore[union-attr]
    resp = client.post(SUBMIT_PATH)
    assert resp.status_code == 200
    assert xp_service.award.call_args.args[1:] == (XpSource.quiz_completed, str(ASSIGNMENT_ID))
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
        resp = submit_client(enqueuer).post(SUBMIT_PATH)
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


def test_the_worker_run_has_the_dispatch_deadline_for_its_clock(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    """A task on the worker may last what Cloud Tasks and the worker's ``--timeout`` allow.

    That is what lets a rate limit's long ``Retry-After`` be waited out there (and nowhere a
    request ends sooner): the run's clock is the worker's whole 1800 s, from the moment the
    task's request begins.
    """
    marking = _FakeMarking(claim=True)
    before = time.monotonic()
    resp = _worker(worker_app_factory, marking).post(
        TASK_PATH, headers=SECRET, json={"submissionId": str(SUBMISSION_ID)}
    )
    after = time.monotonic()

    assert resp.json() == {"outcome": "ran"}
    budget = TasksSettings().dispatch_deadline_seconds
    assert marking.run_deadline is not None
    assert before + budget <= marking.run_deadline <= after + budget
    assert gemini_module._run_deadline.get() is None  # it ended with the request


def test_inline_marking_has_no_clock_of_its_own() -> None:
    """Inline marking runs in the web process: its calls get the web budget, not the worker's."""
    marking = _FakeMarking(claim=True)
    with (
        patch.object(internal_tasks, "get_quiz_marking_service", lambda: marking),
        patch.object(
            internal_tasks, "get_usage_meter", lambda _s: UsageMeter(sessionmaker(), enforce=False)
        ),
    ):
        internal_tasks._run_inline({"submissionId": str(SUBMISSION_ID)})

    assert marking.marked == [str(SUBMISSION_ID)]
    assert marking.run_deadline is None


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


class _FlakyEnqueuer(_RecordingEnqueuer):
    """Fails the first ``failures`` calls, then succeeds."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self._failures = failures

    def enqueue(self, spec: TaskSpec) -> bool:
        self.specs.append(spec)
        if len(self.specs) <= self._failures:
            raise TaskEnqueueError("transient")
        return True


def test_submit_retries_a_transient_enqueue_failure(
    submit_client: Callable[[_RecordingEnqueuer], TestClient],
) -> None:
    """The name makes a repeat idempotent, so one blip must not lose the marking job."""
    enqueuer = _FlakyEnqueuer(failures=1)
    with capture_logs() as logs:
        resp = submit_client(enqueuer).post(SUBMIT_PATH)
    assert resp.status_code == 200
    assert len(enqueuer.specs) == 2
    assert enqueuer.specs[0] == enqueuer.specs[1]
    assert not any(e["event"] == "quiz_marking_enqueue_failed" for e in logs)


def test_submit_gives_up_after_a_bounded_number_of_attempts(
    submit_client: Callable[[_RecordingEnqueuer], TestClient],
) -> None:
    enqueuer = _RecordingEnqueuer(TaskEnqueueError("down"))
    resp = submit_client(enqueuer).post(SUBMIT_PATH)
    assert resp.status_code == 200
    assert len(enqueuer.specs) == 2


def _cloud_tasks(marking_via_tasks: bool) -> object:
    from lemely.runtime.config import TasksSettings
    from lemely.web.tasks import CloudTasksEnqueuer

    return CloudTasksEnqueuer(
        TasksSettings(
            backend="cloud",
            secret="s",  # type: ignore[arg-type]
            project="p",
            worker_url="https://w.example",
            invoker_service_account="sa@p.iam.gserviceaccount.com",
            marking_via_tasks=marking_via_tasks,
        ),
        token=lambda: "t",
    )


@pytest.mark.parametrize(("flag", "goes_to_cloud"), [(False, False), (True, True)])
def test_marking_goes_to_the_worker_queue_only_when_marking_via_tasks_is_set(
    flag: bool, goes_to_cloud: bool
) -> None:
    """``backend=cloud`` alone moves flashcards and the sweep, never marking (the kill switch)."""
    from types import SimpleNamespace

    from lemely.web.deps import get_marking_enqueuer
    from lemely.web.tasks import CloudTasksEnqueuer, InlineEnqueuer

    cloud = _cloud_tasks(flag)
    settings = SimpleNamespace(tasks=SimpleNamespace(marking_via_tasks=flag))
    chosen = get_marking_enqueuer(settings, cloud)  # type: ignore[arg-type]
    assert isinstance(chosen, CloudTasksEnqueuer if goes_to_cloud else InlineEnqueuer)


def test_a_fake_enqueuer_is_passed_through_untouched() -> None:
    from types import SimpleNamespace

    from lemely.web.deps import get_marking_enqueuer

    fake = _RecordingEnqueuer()
    settings = SimpleNamespace(tasks=SimpleNamespace(marking_via_tasks=False))
    assert get_marking_enqueuer(settings, fake) is fake  # type: ignore[arg-type]
