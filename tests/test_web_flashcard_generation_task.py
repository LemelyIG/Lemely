"""Flashcard generation runs as one task per deck: the API enqueues it, the worker route runs it.

Most tests use a fake flashcard service and a recording enqueuer. The wiring tests at the end use
the real service on a throwaway Postgres database with a mocked model, so they fail when the
attempt id, the inline handler or the route registration is broken.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from lemely.core.flashcards import GeneratedFlashcard, GeneratedFlashcardDeck
from lemely.db.base import Base
from lemely.db.flashcard_repo import (
    DeckSummary,
    FlashcardNotFoundError,
    FlashcardService,
    GenerationState,
    MasteryCounts,
)
from lemely.db.models import User
from lemely.db.models.enums import Role
from lemely.db.models.flashcards import DeckGenerationStatus, DeckOrigin, FlashcardDeck
from lemely.runtime.config import DatabaseSettings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_flashcard_service,
    get_task_enqueuer,
)
from lemely.web.tasks import InlineEnqueuer, TaskEnqueueError, TaskSpec

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.orm import Session, sessionmaker

DECK_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")
ATTEMPT_ID = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
RETRY_ATTEMPT_ID = uuid.UUID("99999999-8888-7777-6666-555555555555")
TASK_PATH = "/api/internal/tasks/flashcards/generate"
SECRET = {"X-Cron-Secret": "s"}
BACKEND_URL = "https://backend.example.run.app"
INVOKER = "invoker@project.iam.gserviceaccount.com"
OIDC_TOKEN = "task-oidc-token"
#: What Cloud Tasks sends: the shared secret and a Google ID token (the backend is public).
CALLER = {**SECRET, "Authorization": f"Bearer {OIDC_TOKEN}"}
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

    def run_generation(self, deck_id: object = None, **_: object) -> bool:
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
        target="backend",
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


def _verify_oidc(token: str, request: object, audience: str) -> dict[str, object]:
    """Stand in for Google's verifier: accept only the task token minted for this backend."""
    if token != OIDC_TOKEN or audience != BACKEND_URL:
        raise ValueError("not a token for this backend")
    return {"iss": "https://accounts.google.com", "email": INVOKER, "email_verified": True}


@pytest.fixture(autouse=True)
def _backend_oidc(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backend verifies a Google ID token on every task route; configure it and stub Google."""
    from google.oauth2 import id_token

    monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", BACKEND_URL)
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", INVOKER)
    monkeypatch.setattr(id_token, "verify_oauth2_token", _verify_oidc)


def _worker(worker_app_factory: Callable[..., TestClient], service: _FakeService) -> TestClient:
    client = worker_app_factory(worker=False, secret="s", backend_routes=True)
    client.app.dependency_overrides[get_flashcard_service] = lambda: service  # type: ignore[union-attr]
    return client


def test_an_unexpected_error_answers_200_failed(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    service = _FakeService(error=RuntimeError("bug"))
    resp = _worker(worker_app_factory, service).post(
        TASK_PATH, headers=CALLER, json={"deckId": str(DECK_ID), "attemptId": str(ATTEMPT_ID)}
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
    resp = _worker(worker_app_factory, service).post(TASK_PATH, headers=CALLER, json=body)
    assert resp.status_code == 422
    assert service.run_args == []


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"Authorization": f"Bearer {OIDC_TOKEN}"}, id="no-secret"),
        pytest.param(
            {"X-Cron-Secret": "wrong", "Authorization": f"Bearer {OIDC_TOKEN}"}, id="wrong"
        ),
    ],
)
def test_the_handler_requires_the_secret(
    worker_app_factory: Callable[..., TestClient], headers: dict[str, str]
) -> None:
    """A valid OIDC token alone is not enough: the bearer passes here, so the secret refuses."""
    service = _FakeService()
    resp = _worker(worker_app_factory, service).post(
        TASK_PATH, headers=headers, json={"deckId": str(DECK_ID), "attemptId": str(ATTEMPT_ID)}
    )
    assert resp.status_code == 403
    assert service.run_args == []


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param(SECRET, id="secret-only"),
        pytest.param({**SECRET, "Authorization": "Bearer someone-elses"}, id="token-not-for-us"),
        pytest.param({**SECRET, "Authorization": OIDC_TOKEN}, id="not-a-bearer"),
    ],
)
def test_the_handler_requires_a_verified_oidc_token_as_well_as_the_secret(
    worker_app_factory: Callable[..., TestClient], headers: dict[str, str]
) -> None:
    """The secret rides in every task's headers, so it is never enough on the public backend."""
    service = _FakeService()
    resp = _worker(worker_app_factory, service).post(
        TASK_PATH, headers=headers, json={"deckId": str(DECK_ID), "attemptId": str(ATTEMPT_ID)}
    )
    assert resp.status_code == 403
    assert service.run_args == []


# ---------------------------------------------------------------------------
# Wiring against the real service (throwaway Postgres, mocked model)
# ---------------------------------------------------------------------------

_NOW = datetime(2026, 8, 8, 12, 0, 0, tzinfo=UTC)
FAILED_BODY = {"subjectCode": "0625", "origin": "topic", "topic": "1 Motion", "count": 3}


def _server_reachable(url: str) -> bool:
    engine = create_engine(make_url(url).set(database="postgres"))
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


@pytest.fixture
def pg_sessionmaker() -> Iterator[sessionmaker[Session]]:
    from sqlalchemy.orm import sessionmaker as make_sessionmaker

    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    dbname = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        yield make_sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


def _real(
    sm: sessionmaker[Session], *, fail: bool = False
) -> tuple[FlashcardService, MagicMock, uuid.UUID]:
    student = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=student, email=f"{student}@example.com", role=Role.student))
    generator = MagicMock()
    if fail:
        generator.generate.side_effect = RuntimeError("model down")
    else:
        generator.generate.return_value = GeneratedFlashcardDeck(
            subject_code="0625",
            topic="1 Motion",
            cards=[GeneratedFlashcard(front="Q", back="A")],
        )
    return FlashcardService(sm, generator, now=lambda: _NOW), generator, student


def _client(service: FlashcardService, student: uuid.UUID, enqueuer: object) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(student), role=Role.student.value
    )
    app.dependency_overrides[get_flashcard_service] = lambda: service
    app.dependency_overrides[get_task_enqueuer] = lambda: enqueuer
    return TestClient(app)


def _committed_attempt_id(sm: sessionmaker[Session], deck_id: str) -> uuid.UUID:
    with sm() as session:
        attempt = session.scalar(
            select(FlashcardDeck.generation_attempt_id).where(
                FlashcardDeck.id == uuid.UUID(deck_id)
            )
        )
    assert attempt is not None
    return attempt


def test_generate_and_retry_enqueue_the_attempt_id_committed_on_the_row(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    service, _generator, student = _real(pg_sessionmaker, fail=True)
    enqueuer = _RecordingEnqueuer()
    client = _client(service, student, enqueuer)

    created = client.post("/api/student/flashcards/decks/generate", json=FAILED_BODY)
    assert created.status_code == 201
    deck_id = created.json()["deck"]["id"]
    first = _committed_attempt_id(pg_sessionmaker, deck_id)
    assert [s.payload for s in enqueuer.specs] == [{"deckId": deck_id, "attemptId": str(first)}]
    assert enqueuer.specs[0].name == f"flashcards-{deck_id}-{first}"
    assert enqueuer.specs[0].target == "backend"

    assert service.run_generation(deck_id) is True  # the model fails: the deck is failed
    retried = client.post(f"/api/student/flashcards/decks/{deck_id}/generation/retry")
    assert retried.status_code == 200
    second = _committed_attempt_id(pg_sessionmaker, deck_id)
    assert second != first
    assert enqueuer.specs[1].payload == {"deckId": deck_id, "attemptId": str(second)}
    assert enqueuer.specs[1].name == f"flashcards-{deck_id}-{second}"


def test_a_duplicate_delivery_runs_the_real_claim_once_and_the_deck_becomes_ready(
    worker_app_factory: Callable[..., TestClient],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    service, generator, student = _real(pg_sessionmaker)
    enqueuer = _RecordingEnqueuer()
    client = worker_app_factory(worker=False, secret="s", backend_routes=True)
    app = client.app
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(student), role=Role.student.value
    )
    app.dependency_overrides[get_flashcard_service] = lambda: service  # type: ignore[union-attr]
    app.dependency_overrides[get_task_enqueuer] = lambda: enqueuer  # type: ignore[union-attr]

    created = client.post("/api/student/flashcards/decks/generate", json=FAILED_BODY)
    assert created.status_code == 201
    [spec] = enqueuer.specs
    first = client.post(TASK_PATH, headers=CALLER, json=dict(spec.payload))
    second = client.post(TASK_PATH, headers=CALLER, json=dict(spec.payload))

    assert (first.status_code, first.json()) == (200, {"outcome": "ran"})
    assert (second.status_code, second.json()) == (200, {"outcome": "skipped"})
    generator.generate.assert_called_once()
    deck_id = created.json()["deck"]["id"]
    status = client.get(f"/api/student/flashcards/decks/{deck_id}/generation").json()
    assert (status["status"], status["generatedCount"]) == ("ready", 1)


def test_the_inline_backend_generates_a_deck_through_the_registered_handler(
    monkeypatch: pytest.MonkeyPatch, pg_sessionmaker: sessionmaker[Session]
) -> None:
    service, generator, student = _real(pg_sessionmaker)
    monkeypatch.setattr("lemely.web.routers.internal_tasks.get_flashcard_service", lambda: service)
    deck = service.start_generation(
        student, subject_code="0625", origin=DeckOrigin.topic, topic="1 Motion", count=3
    )
    attempt = _committed_attempt_id(pg_sessionmaker, str(deck.id))
    spec = TaskSpec(
        name=f"flashcards-{deck.id}-{attempt}",
        path=TASK_PATH,
        payload={"deckId": str(deck.id), "attemptId": str(attempt)},
        target="backend",
    )

    assert InlineEnqueuer().enqueue(spec) is True

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if service.generation_status(student, deck.id).status == DeckGenerationStatus.ready:
            break
        time.sleep(0.05)
    assert service.generation_status(student, deck.id).status == DeckGenerationStatus.ready
    generator.generate.assert_called_once()


def _paths(client: TestClient) -> set[str]:
    """Every registered route path; an included router is a wrapper, so recurse into it."""

    def walk(router: object) -> set[str]:
        found: set[str] = set()
        for route in getattr(router, "routes", []):
            inner = getattr(route, "original_router", None)
            if inner is not None:
                found |= walk(inner)
            else:
                found.add(getattr(route, "path", ""))
        return found

    return walk(client.app)


def test_the_task_route_is_on_the_backend_and_the_scheduler_route_stays(
    worker_app_factory: Callable[..., TestClient],
) -> None:
    worker = _paths(worker_app_factory(worker=True, secret="s"))
    api = _paths(worker_app_factory(worker=False, secret="s", backend_routes=True))
    assert "/api/internal/flashcards/generate" in worker | api  # kept until cloud everywhere
    assert TASK_PATH in api
    assert TASK_PATH not in worker


class _SpyInline(InlineEnqueuer):
    def __init__(self) -> None:
        super().__init__()
        self.specs: list[TaskSpec] = []

    def enqueue(self, spec: TaskSpec) -> bool:
        self.specs.append(spec)
        return True


@pytest.mark.parametrize("path", ["generate", "retry"])
def test_the_inline_backend_leaves_generation_to_the_scheduler(
    api_client: Callable[[_FakeService, _RecordingEnqueuer], TestClient], path: str
) -> None:
    """backend=inline behaves as before: no daemon thread, the scheduler job picks the deck up."""
    inline = _SpyInline()
    client = api_client(_FakeService(), inline)  # type: ignore[arg-type]
    if path == "generate":
        assert client.post("/api/student/flashcards/decks/generate", json=BODY).status_code == 201
    else:
        assert (
            client.post(f"/api/student/flashcards/decks/{DECK_ID}/generation/retry").status_code
            == 200
        )
    assert inline.specs == []


def test_serve_task_routes_mounts_the_task_route_on_the_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.web.deps import get_settings

    monkeypatch.setenv("LEMELY_TASKS__SERVE_WORKER_ROUTES", "false")
    monkeypatch.setenv("LEMELY_TASKS__SERVE_TASK_ROUTES", "true")
    monkeypatch.setenv("LEMELY_TASKS__SECRET", "s")
    get_settings.cache_clear()
    try:
        assert TASK_PATH in _paths(TestClient(create_app()))
    finally:
        get_settings.cache_clear()
