"""Flashcard generation runs as one task per deck: the API enqueues it, the worker route runs it.

No database and no model: the flashcard service and the task enqueuer are fakes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from lemely.db.flashcard_repo import (
    DeckSummary,
    FlashcardNotFoundError,
    GenerationState,
    MasteryCounts,
)
from lemely.db.models.enums import Role
from lemely.db.models.flashcards import DeckGenerationStatus, DeckOrigin
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_flashcard_service,
    get_task_enqueuer,
)
from lemely.web.tasks import TaskEnqueueError, TaskSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

DECK_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
ATTEMPT_ID = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
RETRY_ATTEMPT_ID = uuid.UUID("99999999-8888-7777-6666-555555555555")
TASK_PATH = "/api/internal/tasks/flashcards/generate"
SECRET = {"X-Cron-Secret": "s"}
BODY = {"subjectCode": "0625", "origin": "topic", "topic": "1 Motion", "count": 5}


class _FakeService:
    """Stands in for ``FlashcardService``; ``run_generation`` models the SKIP LOCKED claim."""

    def __init__(self, *, claimable: bool = True, error: Exception | None = None) -> None:
        self.claimable = claimable
        self.error = error
        self.generator_calls = 0
        self.run_args: list[str] = []

    def start_generation(self, student_id: str, **_: object) -> DeckSummary:
        return DeckSummary(
            id=DECK_ID,
            subject_code="0625",
            topic="1 Motion",
            title="Motion",
            description=None,
            origin=DeckOrigin.topic,
            card_count=0,
            due_count=0,
            created_at=datetime(2026, 8, 8, tzinfo=UTC),
            mastery=MasteryCounts(new=0, learning=0, known=0),
            marks_lost=None,
            generation_status=DeckGenerationStatus.writing,
            requested_count=5,
            generation_attempt_id=ATTEMPT_ID,
        )

    def retry_generation(self, student_id: str, deck_id: str) -> GenerationState:
        if deck_id == "missing":
            raise FlashcardNotFoundError("nope")
        return GenerationState(
            deck_id=DECK_ID,
            status=DeckGenerationStatus.writing,
            requested_count=5,
            generated_count=0,
            error=None,
            generation_attempt_id=RETRY_ATTEMPT_ID,
        )

    def run_generation(self, deck_id: object = None) -> bool:
        self.run_args.append(str(deck_id))
        if self.error is not None:
            raise self.error
        if not self.claimable:
            return False
        self.claimable = False  # the claim is taken: a second delivery finds nothing
        self.generator_calls += 1
        return True


class _RecordingEnqueuer:
    def __init__(self, error: Exception | None = None) -> None:
        self.specs: list[TaskSpec] = []
        self._error = error

    def enqueue(self, spec: TaskSpec) -> bool:
        self.specs.append(spec)
        if self._error is not None:
            raise self._error
        return True


@pytest.fixture
def api_client() -> Iterator[Callable[[_FakeService, _RecordingEnqueuer], TestClient]]:
    app = create_app()

    def build(service: _FakeService, enqueuer: _RecordingEnqueuer) -> TestClient:
        app.dependency_overrides[get_auth_context] = lambda: AuthContext(
            user_id=str(uuid.uuid4()), role=Role.student.value
        )
        app.dependency_overrides[get_flashcard_service] = lambda: service
        app.dependency_overrides[get_task_enqueuer] = lambda: enqueuer
        return TestClient(app)

    yield build
    app.dependency_overrides.clear()


def _spec(attempt_id: uuid.UUID) -> TaskSpec:
    return TaskSpec(
        name=f"flashcards-{DECK_ID}-{attempt_id}",
        path=TASK_PATH,
        payload={"deckId": str(DECK_ID), "attemptId": str(attempt_id)},
    )


def test_generate_enqueues_one_task_for_the_deck_attempt(
    api_client: Callable[[_FakeService, _RecordingEnqueuer], TestClient],
) -> None:
    enqueuer = _RecordingEnqueuer()
    resp = api_client(_FakeService(), enqueuer).post(
        "/api/student/flashcards/decks/generate", json=BODY
    )
    assert resp.status_code == 201
    assert enqueuer.specs == [_spec(ATTEMPT_ID)]


def test_retry_enqueues_a_task_with_the_new_attempt_id(
    api_client: Callable[[_FakeService, _RecordingEnqueuer], TestClient],
) -> None:
    enqueuer = _RecordingEnqueuer()
    resp = api_client(_FakeService(), enqueuer).post(
        f"/api/student/flashcards/decks/{DECK_ID}/generation/retry"
    )
    assert resp.status_code == 200
    assert enqueuer.specs == [_spec(RETRY_ATTEMPT_ID)]


def test_a_refused_retry_enqueues_nothing(
    api_client: Callable[[_FakeService, _RecordingEnqueuer], TestClient],
) -> None:
    enqueuer = _RecordingEnqueuer()
    resp = api_client(_FakeService(), enqueuer).post(
        "/api/student/flashcards/decks/missing/generation/retry"
    )
    assert resp.status_code == 404
    assert enqueuer.specs == []


@pytest.mark.parametrize("path", ["generate", "retry"])
def test_an_enqueue_failure_leaves_the_call_successful_and_logged(
    api_client: Callable[[_FakeService, _RecordingEnqueuer], TestClient], path: str
) -> None:
    client = api_client(_FakeService(), _RecordingEnqueuer(TaskEnqueueError("boom")))
    with capture_logs() as logs:
        if path == "generate":
            resp = client.post("/api/student/flashcards/decks/generate", json=BODY)
            assert resp.status_code == 201
        else:
            resp = client.post(f"/api/student/flashcards/decks/{DECK_ID}/generation/retry")
            assert resp.status_code == 200
    assert resp.json()
    assert any(e["event"] == "flashcard_generation_enqueue_failed" for e in logs)


def _worker(worker_app_factory: Callable[..., TestClient], service: _FakeService) -> TestClient:
    client = worker_app_factory(worker=True, secret="s")
    client.app.dependency_overrides[get_flashcard_service] = lambda: service  # type: ignore[union-attr]
    return client


def test_a_duplicate_delivery_is_skipped_without_a_second_model_call(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    service = _FakeService()
    client = _worker(worker_app_factory, service)
    body = {"deckId": str(DECK_ID), "attemptId": str(ATTEMPT_ID)}
    first = client.post(TASK_PATH, headers=SECRET, json=body)
    second = client.post(TASK_PATH, headers=SECRET, json=body)
    assert first.status_code == second.status_code == 200
    assert first.json() == {"outcome": "ran"}
    assert second.json() == {"outcome": "skipped"}
    assert service.generator_calls == 1
    assert service.run_args == [str(DECK_ID), str(DECK_ID)]


def test_an_unexpected_error_answers_200_failed(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    service = _FakeService(error=RuntimeError("bug"))
    resp = _worker(worker_app_factory, service).post(
        TASK_PATH, headers=SECRET, json={"deckId": str(DECK_ID), "attemptId": str(ATTEMPT_ID)}
    )
    assert resp.status_code == 200
    assert resp.json() == {"outcome": "failed"}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"deckId": "not-a-uuid", "attemptId": str(ATTEMPT_ID)},
        {"deckId": str(DECK_ID)},
        {"deckId": str(DECK_ID), "attemptId": "nope"},
    ],
)
def test_the_handler_rejects_a_bad_payload(
    worker_app_factory: Callable[..., TestClient], body: dict[str, str]
) -> None:
    service = _FakeService()
    resp = _worker(worker_app_factory, service).post(TASK_PATH, headers=SECRET, json=body)
    assert resp.status_code == 422
    assert service.run_args == []


def test_the_handler_requires_the_secret(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    service = _FakeService()
    resp = _worker(worker_app_factory, service).post(
        TASK_PATH, json={"deckId": str(DECK_ID), "attemptId": str(ATTEMPT_ID)}
    )
    assert resp.status_code == 403
    assert service.run_args == []


def test_the_old_scheduler_route_is_gone(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    client = worker_app_factory(worker=True, secret="s")
    assert client.post("/api/internal/flashcards/generate", headers=SECRET).status_code == 404
    api = worker_app_factory(worker=False, secret="s")
    assert api.post("/api/internal/flashcards/generate", headers=SECRET).status_code == 404
