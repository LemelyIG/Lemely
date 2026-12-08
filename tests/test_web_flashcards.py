"""Route tests for the flashcard endpoints (``/api/student/flashcards/*``, P4.6 chunk C).

Self-contained (mirrors ``tests/test_web_practice.py``) — a throwaway
Postgres DB per test, skipped cleanly when unreachable, Gemini always a
mocked generator (never a real client; D4.3's suite-wide guard would raise).

Covers the wire payload shapes, role gating on every route, the deliberate
**404-not-403** rendering of another student's deck id (see the router
module docstring), the honest ``no_weaknesses`` refusal, the never-padded
generated count, and S-22's "nothing due today" carrying a next-due time
rather than being a bare empty list.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.flashcards import GeneratedFlashcard, GeneratedFlashcardDeck
from lemely.db.base import Base
from lemely.db.flashcard_repo import MAX_OPEN_GENERATIONS, FlashcardService
from lemely.db.models import User
from lemely.db.models.academic import Subject
from lemely.db.models.attempts import Attempt, WeaknessRecord
from lemely.db.models.enums import AttemptOrigin, Role
from lemely.db.models.flashcards import DeckOrigin
from lemely.db.xp_repo import XpService
from lemely.runtime.config import DatabaseSettings, Settings, UsageSettings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_flashcard_service,
    get_settings,
    get_task_enqueuer,
    get_xp_service,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lemely.web.tasks import TaskSpec

# ---------------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------------

_FIXED_NOW = datetime(2026, 8, 8, 12, 0, 0, tzinfo=UTC)


class _NoOpEnqueuer:
    def enqueue(self, spec: TaskSpec) -> bool:
        return True


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = Settings(usage=UsageSettings(enforce=False))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    # These route tests isolate generation from the ledger; billing has a separate fixture.
    # Fake enqueuer: generation tasks are recorded, never run (no inline thread, no model call).
    app.dependency_overrides[get_task_enqueuer] = lambda: _NoOpEnqueuer()
    yield TestClient(app)
    app.dependency_overrides.clear()


def _server_reachable(url: str) -> bool:
    server_url = make_url(url).set(database="postgres")
    engine = create_engine(server_url)
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


@pytest.fixture
def pg_sessionmaker() -> Iterator[sessionmaker[Session]]:
    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")

    server_url = make_url(base_url).set(database="postgres")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))

    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


def _mock_generator(cards: list[GeneratedFlashcard], *, topic: str) -> MagicMock:
    generator = MagicMock()
    generator.generate.return_value = GeneratedFlashcardDeck(
        subject_code="0625", topic=topic, cards=cards
    )
    return generator


@pytest.fixture
def flashcard_service(pg_sessionmaker: sessionmaker[Session]) -> FlashcardService:
    return FlashcardService(pg_sessionmaker, now=lambda: _FIXED_NOW)


def _use_service(client: TestClient, service: FlashcardService) -> None:
    client.app.dependency_overrides[get_flashcard_service] = lambda: service  # type: ignore[union-attr]


def _auth_as(client: TestClient, user_id: uuid.UUID, role: Role = Role.student) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user_id), role=role.value
    )


def _seed_user(sm: sessionmaker[Session], role: Role = Role.student) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=role))
    return uid


def _seed_weakness(
    sm: sessionmaker[Session], student_id: uuid.UUID, *, topic: str, lost_marks: int = 6
) -> None:
    with sm.begin() as session:
        attempt = Attempt(
            user_id=student_id,
            subject_code="0625",
            awarded_marks=10 - lost_marks,
            maximum_marks=10,
            percentage=10.0 * (10 - lost_marks),
            recorded_at=datetime.now(UTC),
            origin=AttemptOrigin.quiz,
        )
        session.add(attempt)
        session.flush()
        session.add(
            WeaknessRecord(
                user_id=student_id,
                attempt_id=attempt.id,
                topic=topic,
                lost_marks=lost_marks,
                maximum_marks=10,
                accuracy=1.0 - lost_marks / 10,
            )
        )


# ---------------------------------------------------------------------------
# Deck CRUD over the wire.
# ---------------------------------------------------------------------------


def test_create_and_list_decks_round_trip(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)

    created = client.post(
        "/api/student/flashcards/decks",
        json={"subjectCode": "0625", "title": "Circuits", "origin": "topic", "topic": "4.3 Circ"},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["subjectCode"] == "0625"
    assert body["topic"] == "4.3 Circ"
    assert body["origin"] == "topic"
    assert body["cardCount"] == 0

    listed = client.get("/api/student/flashcards/decks")
    assert listed.status_code == 200
    assert [d["id"] for d in listed.json()] == [body["id"]]


def test_topic_origin_without_a_topic_is_422(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)

    response = client.post(
        "/api/student/flashcards/decks",
        json={"subjectCode": "0625", "title": "Untargeted", "origin": "topic"},
    )
    assert response.status_code == 422


def test_unknown_origin_is_422_not_a_silently_manual_deck(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)

    response = client.post(
        "/api/student/flashcards/decks",
        json={"subjectCode": "0625", "title": "Deck", "origin": "wishful"},
    )
    assert response.status_code == 422
    assert client.get("/api/student/flashcards/decks").json() == []


def test_weakness_deck_with_no_weaknesses_is_409_with_the_reason(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)

    response = client.post(
        "/api/student/flashcards/decks",
        json={"subjectCode": "0625", "title": "Weak spots", "origin": "weakness"},
    )
    assert response.status_code == 409
    assert response.json()["detail"] == {"reason": "no_weaknesses"}
    # The refusal is real: no husk deck was left behind.
    assert client.get("/api/student/flashcards/decks").json() == []


def test_weakness_deck_records_the_topic_it_targeted(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _seed_weakness(pg_sessionmaker, student, topic="1.2 Motion", lost_marks=8)
    _seed_weakness(pg_sessionmaker, student, topic="4.3 Circuits", lost_marks=2)
    _use_service(client, flashcard_service)
    _auth_as(client, student)

    response = client.post(
        "/api/student/flashcards/decks",
        json={"subjectCode": "0625", "title": "Weak spots", "origin": "weakness"},
    )
    assert response.status_code == 201
    assert response.json()["topic"] == "1.2 Motion"


def test_delete_deck_is_204_and_the_deck_is_gone(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "Doomed"}
    ).json()["id"]

    assert client.delete(f"/api/student/flashcards/decks/{deck_id}").status_code == 204
    assert client.get(f"/api/student/flashcards/decks/{deck_id}").status_code == 404


# ---------------------------------------------------------------------------
# Owner scoping and role gating.
# ---------------------------------------------------------------------------


def test_another_students_deck_is_404_not_403(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    owner = _seed_user(pg_sessionmaker)
    other = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, owner)
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "Mine"}
    ).json()["id"]

    _auth_as(client, other)
    # 403 would confirm the id exists — an existence oracle over another
    # student's private material. Every verb must be indistinguishable from
    # the id simply not existing.
    unknown = uuid.uuid4()
    for method, path in (
        ("get", f"/api/student/flashcards/decks/{deck_id}"),
        ("delete", f"/api/student/flashcards/decks/{deck_id}"),
    ):
        real = getattr(client, method)(path)
        fake = getattr(client, method)(f"/api/student/flashcards/decks/{unknown}")
        assert real.status_code == 404
        assert real.json() == fake.json()

    # Inverse: the owner still gets it, so 404 was about identity, not absence.
    _auth_as(client, owner)
    assert client.get(f"/api/student/flashcards/decks/{deck_id}").status_code == 200


def test_another_students_card_cannot_be_edited_or_reviewed(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    owner = _seed_user(pg_sessionmaker)
    other = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, owner)
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "Mine"}
    ).json()["id"]
    card_id = client.post(
        f"/api/student/flashcards/decks/{deck_id}/cards", json={"front": "Q", "back": "A"}
    ).json()["id"]

    _auth_as(client, other)
    assert (
        client.patch(
            f"/api/student/flashcards/cards/{card_id}", json={"front": "hijacked"}
        ).status_code
        == 404
    )
    assert client.delete(f"/api/student/flashcards/cards/{card_id}").status_code == 404
    assert (
        client.post(
            f"/api/student/flashcards/cards/{card_id}/review", json={"grade": "easy"}
        ).status_code
        == 404
    )

    # The card is untouched — a failed write must not have partially applied.
    _auth_as(client, owner)
    assert client.get(f"/api/student/flashcards/decks/{deck_id}").json()["cards"][0]["front"] == "Q"


@pytest.mark.parametrize("role", [Role.teacher, Role.parent, Role.school_admin])
def test_non_students_are_locked_out_of_every_flashcard_route(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
    role: Role,
) -> None:
    user = _seed_user(pg_sessionmaker, role=role)
    _use_service(client, flashcard_service)
    _auth_as(client, user, role=role)

    assert client.get("/api/student/flashcards/decks").status_code == 403
    assert client.get("/api/student/flashcards/due").status_code == 403
    assert (
        client.post(
            "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "T"}
        ).status_code
        == 403
    )


# ---------------------------------------------------------------------------
# AI generation over the wire.
# ---------------------------------------------------------------------------


def test_generated_cards_are_marked_ai_on_the_wire(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    student = _seed_user(pg_sessionmaker)
    generator = _mock_generator(
        [
            GeneratedFlashcard(front="What is current?", back="Rate of flow of charge"),
            GeneratedFlashcard(front="Unit of current?", back="Ampere"),
        ],
        topic="4.3 Circuits",
    )
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    _auth_as(client, student)

    response = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "topic", "topic": "4.3 Circuits", "count": 2},
    )
    assert response.status_code == 201
    body = response.json()
    # The request only queues the work: the model has not been called yet.
    assert body["deck"]["generationStatus"] == "writing"
    assert body["generatedCount"] == 0
    generator.generate.assert_not_called()
    deck_id = body["deck"]["id"]
    assert service.run_generation() is True
    status = client.get(f"/api/student/flashcards/decks/{deck_id}/generation").json()
    assert (status["status"], status["generatedCount"]) == ("ready", 2)

    cards = client.get(f"/api/student/flashcards/decks/{deck_id}").json()["cards"]
    # The honesty rule is worthless if the surface cannot tell AI from own work.
    assert [c["source"] for c in cards] == ["ai", "ai"]


def test_a_short_generation_reports_the_true_count_never_the_requested_one(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    student = _seed_user(pg_sessionmaker)
    generator = _mock_generator(
        [GeneratedFlashcard(front="Only one", back="card")], topic="4.3 Circuits"
    )
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    _auth_as(client, student)

    started = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "topic", "topic": "4.3 Circuits", "count": 10},
    ).json()
    assert started["requestedCount"] == 10
    assert started["deck"]["generationStatus"] == "writing"
    assert service.run_generation() is True

    status = client.get(f"/api/student/flashcards/decks/{started['deck']['id']}/generation").json()
    assert status == {
        "deckId": started["deck"]["id"],
        "status": "ready",
        "requestedCount": 10,
        "generatedCount": 1,
        "error": None,
    }


def test_a_student_cannot_queue_more_than_the_open_deck_cap(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    student = _seed_user(pg_sessionmaker)
    other = _seed_user(pg_sessionmaker)
    service = FlashcardService(
        pg_sessionmaker, _mock_generator([], topic="x"), now=lambda: _FIXED_NOW
    )
    _use_service(client, service)
    body = {"subjectCode": "0625", "origin": "topic", "topic": "4.3 Circuits", "count": 5}

    _auth_as(client, student)
    queued = []
    for _ in range(MAX_OPEN_GENERATIONS):
        response = client.post("/api/student/flashcards/decks/generate", json=body)
        assert response.status_code == 201
        queued.append(response.json()["deck"]["id"])
    refused = client.post("/api/student/flashcards/decks/generate", json=body)
    assert refused.status_code == 429
    assert refused.json()["detail"] == {"reason": "too_many_open_decks"}

    # The cap is per student: another student is unaffected.
    _auth_as(client, other)
    assert client.post("/api/student/flashcards/decks/generate", json=body).status_code == 201

    # A finished deck frees a slot. Claim this student's own deck by id: the fixed clock gives
    # every queued deck the same start time, so an unqualified claim may take the other student's.
    assert service.run_generation(queued[0]) is True
    _auth_as(client, student)
    assert client.post("/api/student/flashcards/decks/generate", json=body).status_code == 201


def test_generating_a_manual_deck_is_refused(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    student = _seed_user(pg_sessionmaker)
    service = FlashcardService(
        pg_sessionmaker, _mock_generator([], topic="x"), now=lambda: _FIXED_NOW
    )
    _use_service(client, service)
    _auth_as(client, student)

    response = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "manual", "count": 5},
    )
    assert response.status_code == 422


def test_an_unbounded_count_never_reaches_the_billed_model(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """``count`` is the size of a billed Gemini request; the wire bounds it.

    Asserted on the *generator mock* rather than only the status code — a
    422 that still called the model would have spent real money against
    MISSION §8's $8 ceiling before rejecting the request.
    """
    student = _seed_user(pg_sessionmaker)
    generator = _mock_generator([], topic="4.3 Circuits")
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    _auth_as(client, student)

    body = {"subjectCode": "0625", "origin": "topic", "topic": "4.3 Circuits"}
    for bad_count in (0, -1, 10_000):
        response = client.post(
            "/api/student/flashcards/decks/generate", json={**body, "count": bad_count}
        )
        assert response.status_code == 422, bad_count
    generator.generate.assert_not_called()

    # The inverse: a count inside the bound is accepted and does reach it.
    assert (
        client.post(
            "/api/student/flashcards/decks/generate", json={**body, "count": 50}
        ).status_code
        == 201
    )
    assert service.run_generation() is True
    generator.generate.assert_called_once()


def test_a_negative_due_limit_is_rejected_not_a_500(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    """``limit`` reaches SQL as a bare ``LIMIT``, which Postgres rejects when negative."""
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)

    assert client.get("/api/student/flashcards/due", params={"limit": -1}).status_code == 422
    assert client.get("/api/student/flashcards/due", params={"limit": 0}).status_code == 422
    assert client.get("/api/student/flashcards/due", params={"limit": 1}).status_code == 200


def test_generation_without_a_generator_wired_is_503(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)  # constructed with no generator
    _auth_as(client, student)

    response = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "topic", "topic": "4.3 Circuits", "count": 5},
    )
    assert response.status_code == 503


# ---------------------------------------------------------------------------
# Cards, review, and the "nothing due" state.
# ---------------------------------------------------------------------------


def test_a_hand_written_card_is_manual_and_editing_never_relabels_it(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    student = _seed_user(pg_sessionmaker)
    generator = _mock_generator(
        [GeneratedFlashcard(front="AI front", back="AI back")], topic="4.3 Circuits"
    )
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    _auth_as(client, student)

    deck_id = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "topic", "topic": "4.3 Circuits", "count": 1},
    ).json()["deck"]["id"]
    service.run_generation()
    ai_card = client.get(f"/api/student/flashcards/decks/{deck_id}").json()["cards"][0]
    own = client.post(
        f"/api/student/flashcards/decks/{deck_id}/cards",
        json={"front": "Mine", "back": "Also mine"},
    ).json()
    assert own["source"] == "manual"

    # Asking for the relabel is rejected outright, not silently ignored:
    # `ApiModel` is `extra="forbid"`, so an unknown `source` field is a 422
    # rather than a body the server quietly drops on the floor.
    assert (
        client.patch(
            f"/api/student/flashcards/cards/{ai_card['id']}",
            json={"front": "My own phrasing", "source": "manual"},
        ).status_code
        == 422
    )

    # Rewording an AI card in the student's own words is still legitimate —
    # it just cannot change who wrote it.
    edited = client.patch(
        f"/api/student/flashcards/cards/{ai_card['id']}", json={"front": "My own phrasing"}
    )
    assert edited.status_code == 200
    assert edited.json()["front"] == "My own phrasing"
    assert edited.json()["source"] == "ai"


def test_reviewing_a_card_returns_the_interval_change_and_reschedules_it(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "Deck"}
    ).json()["id"]
    card_id = client.post(
        f"/api/student/flashcards/decks/{deck_id}/cards", json={"front": "Q", "back": "A"}
    ).json()["id"]

    result = client.post(f"/api/student/flashcards/cards/{card_id}/review", json={"grade": "good"})
    assert result.status_code == 200
    body = result.json()
    assert body["grade"] == "good"
    assert body["intervalBeforeDays"] == 0
    assert body["intervalAfterDays"] > 0
    assert body["card"]["repetitions"] == 1


def test_an_unknown_grade_is_422_and_leaves_the_card_alone(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "Deck"}
    ).json()["id"]
    card_id = client.post(
        f"/api/student/flashcards/decks/{deck_id}/cards", json={"front": "Q", "back": "A"}
    ).json()["id"]

    # "perfect" is not one of the four buttons; inventing a quality for it
    # would silently reschedule the card off a value the student never gave.
    assert (
        client.post(
            f"/api/student/flashcards/cards/{card_id}/review", json={"grade": "perfect"}
        ).status_code
        == 422
    )
    assert (
        client.get(f"/api/student/flashcards/decks/{deck_id}").json()["cards"][0]["repetitions"]
        == 0
    )


def test_nothing_due_carries_the_next_due_time_not_a_bare_empty_list(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "Deck"}
    ).json()["id"]
    card_id = client.post(
        f"/api/student/flashcards/decks/{deck_id}/cards", json={"front": "Q", "back": "A"}
    ).json()["id"]

    due_now = client.get("/api/student/flashcards/due").json()
    assert [c["id"] for c in due_now["cards"]] == [card_id]
    assert due_now["totalDue"] == 1
    assert due_now["nextDueAt"] is None  # everything owned is already due

    client.post(f"/api/student/flashcards/cards/{card_id}/review", json={"grade": "good"})

    after = client.get("/api/student/flashcards/due").json()
    assert after["cards"] == []
    assert after["totalDue"] == 0
    # S-22 can say *when*, not just "nothing".
    assert after["nextDueAt"] is not None
    assert datetime.fromisoformat(after["nextDueAt"]) > _FIXED_NOW


def test_the_due_backlog_total_ignores_the_session_limit(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    flashcard_service: FlashcardService,
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": "Deck"}
    ).json()["id"]
    for n in range(4):
        client.post(
            f"/api/student/flashcards/decks/{deck_id}/cards",
            json={"front": f"Q{n}", "back": f"A{n}"},
        )

    body = client.get("/api/student/flashcards/due", params={"limit": 2}).json()
    assert len(body["cards"]) == 2
    # A capped session must not report its cap as the whole backlog.
    assert body["totalDue"] == 4


# ---------------------------------------------------------------------------
# Redesign L10 routes.
# ---------------------------------------------------------------------------


def _deck_with_cards(client: TestClient, n: int, title: str = "Deck") -> str:
    deck_id = client.post(
        "/api/student/flashcards/decks", json={"subjectCode": "0625", "title": title}
    ).json()["id"]
    for i in range(n):
        client.post(
            f"/api/student/flashcards/decks/{deck_id}/cards", json={"front": f"Q{i}", "back": "A"}
        )
    return str(deck_id)


def test_deck_summary_carries_mastery_and_generation_fields(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    _deck_with_cards(client, 2)

    [deck] = client.get("/api/student/flashcards/decks").json()
    assert (deck["newCount"], deck["learningCount"], deck["knownCount"]) == (2, 0, 0)
    assert deck["generationStatus"] == "ready"
    assert deck["requestedCount"] is None
    assert deck["marksLost"] is None


def test_rename_a_deck_and_reject_a_blank_title(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    deck_id = _deck_with_cards(client, 0)

    renamed = client.patch(f"/api/student/flashcards/decks/{deck_id}", json={"title": " Vectors "})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Vectors"
    assert (
        client.patch(f"/api/student/flashcards/decks/{deck_id}", json={"title": "  "}).status_code
        == 422
    )


def test_rename_someone_elses_deck_is_404(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    owner = _seed_user(pg_sessionmaker)
    other = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, owner)
    deck_id = _deck_with_cards(client, 0)
    _auth_as(client, other)
    assert (
        client.patch(f"/api/student/flashcards/decks/{deck_id}", json={"title": "Mine"}).status_code
        == 404
    )
    assert client.get(f"/api/student/flashcards/decks/{deck_id}/generation").status_code == 404
    assert (
        client.post(f"/api/student/flashcards/decks/{deck_id}/generation/retry").status_code == 404
    )
    assert client.get(f"/api/student/flashcards/due?deck_id={deck_id}").status_code == 404


def test_weak_topics_route_ranks_by_marks_lost(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _seed_weakness(pg_sessionmaker, student, topic="3 Waves", lost_marks=6)
    _seed_weakness(pg_sessionmaker, student, topic="1 Motion", lost_marks=3)
    _use_service(client, flashcard_service)
    _auth_as(client, student)

    body = client.get("/api/student/flashcards/weak-topics?subject_code=0625").json()
    assert body == [
        {"subjectCode": "0625", "topic": "3 Waves", "marksLost": 6, "accuracyPct": 40},
        {"subjectCode": "0625", "topic": "1 Motion", "marksLost": 3, "accuracyPct": 70},
    ]


def test_generate_for_a_chosen_weak_topic(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    student = _seed_user(pg_sessionmaker)
    _seed_weakness(pg_sessionmaker, student, topic="3 Waves", lost_marks=9)
    _seed_weakness(pg_sessionmaker, student, topic="1 Motion", lost_marks=2)
    generator = _mock_generator([GeneratedFlashcard(front="Q", back="A")], topic="1 Motion")
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    _auth_as(client, student)

    ok = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "weakness", "topic": "1 Motion", "count": 4},
    )
    assert ok.status_code == 201
    assert ok.json()["deck"]["topic"] == "1 Motion"
    not_weak = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "weakness", "topic": "9 Space", "count": 4},
    )
    assert not_weak.status_code == 422


def test_a_failed_generation_can_be_retried(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    student = _seed_user(pg_sessionmaker)
    generator = MagicMock()
    generator.generate.side_effect = [
        RuntimeError("down"),
        GeneratedFlashcardDeck(
            subject_code="0625", topic="1 Motion", cards=[GeneratedFlashcard(front="Q", back="A")]
        ),
    ]
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    _auth_as(client, student)

    first = client.post(
        "/api/student/flashcards/decks/generate",
        json={"subjectCode": "0625", "origin": "topic", "topic": "1 Motion", "count": 3},
    )
    assert first.status_code == 201
    assert first.json()["deck"]["generationStatus"] == "writing"
    deck_id = first.json()["deck"]["id"]
    service.run_generation()
    failed = client.get(f"/api/student/flashcards/decks/{deck_id}/generation").json()
    assert (failed["status"], failed["error"]) == ("failed", "model_error")

    retried = client.post(f"/api/student/flashcards/decks/{deck_id}/generation/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "writing"
    service.run_generation()
    after = client.get(f"/api/student/flashcards/decks/{deck_id}/generation").json()
    assert (after["status"], after["generatedCount"]) == ("ready", 1)
    # A ready deck cannot be retried.
    assert (
        client.post(f"/api/student/flashcards/decks/{deck_id}/generation/retry").status_code == 422
    )


@pytest.mark.parametrize("has_manual_card", [False, True])
def test_discard_failed_generation_preserves_student_cards(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], has_manual_card: bool
) -> None:
    student = _seed_user(pg_sessionmaker)
    generator = MagicMock()
    generator.generate.side_effect = RuntimeError("down")
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    _auth_as(client, student)
    deck = service.start_generation(
        student, subject_code="0625", origin=DeckOrigin.topic, topic="1 Motion", count=3
    )
    service.run_generation(deck.id)
    if has_manual_card:
        service.add_card(student, deck.id, front="My question", back="My answer")

    path = f"/api/student/flashcards/decks/{deck.id}"
    response = client.delete(f"{path}/generation")
    assert response.status_code == 200
    assert response.json() == {"discarded": not has_manual_card}
    remaining = client.get(path)
    if has_manual_card:
        assert [card["front"] for card in remaining.json()["cards"]] == ["My question"]
    else:
        assert remaining.status_code == 404


def test_due_session_scoped_to_a_deck_with_intervals_and_forecast(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    deck_a = _deck_with_cards(client, 2, "A")
    _deck_with_cards(client, 3, "B")

    body = client.get(f"/api/student/flashcards/due?deck_id={deck_a}").json()
    assert body["totalDue"] == 2
    assert body["againDelayMinutes"] == 10
    assert body["upcoming"] == []
    assert body["cards"][0]["nextIntervalDays"] == {"again": 0, "hard": 1, "good": 1, "easy": 1}
    assert client.get("/api/student/flashcards/due?deck_id=not-a-uuid").status_code == 422


def test_review_reports_the_xp_it_awarded(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    xp = MagicMock()
    xp.award.return_value = MagicMock(awarded=True, amount=2)
    client.app.dependency_overrides[get_xp_service] = lambda: xp  # type: ignore[union-attr]
    deck_id = _deck_with_cards(client, 1)
    card_id = client.get(f"/api/student/flashcards/decks/{deck_id}").json()["cards"][0]["id"]

    body = client.post(
        f"/api/student/flashcards/cards/{card_id}/review", json={"grade": "good"}
    ).json()
    assert body["xpAwarded"] == 2

    xp.award.side_effect = RuntimeError("xp down")
    second = client.post(
        f"/api/student/flashcards/cards/{card_id}/review", json={"grade": "again"}
    ).json()
    assert second["xpAwarded"] == 0  # the review still succeeded


# ---------------------------------------------------------------------------
# Review idempotency (clientReviewId).
# ---------------------------------------------------------------------------


def _one_card(client: TestClient) -> str:
    deck_id = _deck_with_cards(client, 1)
    return str(client.get(f"/api/student/flashcards/decks/{deck_id}").json()["cards"][0]["id"])


def _review_count(sm: sessionmaker[Session]) -> int:
    with sm() as session:
        return int(session.execute(sa.text("SELECT count(*) FROM flashcard_reviews")).scalar_one())


def _xp_count(sm: sessionmaker[Session]) -> int:
    with sm() as session:
        return int(session.execute(sa.text("SELECT count(*) FROM xp_events")).scalar_one())


def test_repeat_review_with_the_same_key_changes_nothing(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.add(Subject(code="0625", name="Physics"))
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    client.app.dependency_overrides[get_xp_service] = lambda: XpService(pg_sessionmaker)  # type: ignore[union-attr]
    card_id = _one_card(client)
    key = str(uuid.uuid4())
    url = f"/api/student/flashcards/cards/{card_id}/review"

    first = client.post(url, json={"grade": "good", "clientReviewId": key})
    xp_after_first = _xp_count(pg_sessionmaker)
    second = client.post(url, json={"grade": "good", "clientReviewId": key})

    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json()["reviewId"] == first.json()["reviewId"]
    assert second.json()["card"] == first.json()["card"]
    assert second.json()["intervalAfterDays"] == first.json()["intervalAfterDays"]
    assert second.json()["card"]["repetitions"] == 1  # not rescheduled twice
    assert _review_count(pg_sessionmaker) == 1
    assert xp_after_first == 1
    assert _xp_count(pg_sessionmaker) == xp_after_first


def test_a_different_key_grades_again(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    card_id = _one_card(client)
    url = f"/api/student/flashcards/cards/{card_id}/review"

    first = client.post(url, json={"grade": "good", "clientReviewId": str(uuid.uuid4())})
    second = client.post(url, json={"grade": "good", "clientReviewId": str(uuid.uuid4())})

    assert second.json()["reviewId"] != first.json()["reviewId"]
    assert second.json()["card"]["repetitions"] == 2
    assert _review_count(pg_sessionmaker) == 2


def test_review_without_a_key_behaves_as_before(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    card_id = _one_card(client)
    url = f"/api/student/flashcards/cards/{card_id}/review"

    client.post(url, json={"grade": "good"})
    client.post(url, json={"grade": "good"})

    assert _review_count(pg_sessionmaker) == 2


def test_a_malformed_key_is_422(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    student = _seed_user(pg_sessionmaker)
    _use_service(client, flashcard_service)
    _auth_as(client, student)
    card_id = _one_card(client)
    response = client.post(
        f"/api/student/flashcards/cards/{card_id}/review",
        json={"grade": "good", "clientReviewId": "not-a-uuid"},
    )
    assert response.status_code == 422
    assert _review_count(pg_sessionmaker) == 0


def test_the_same_key_from_another_student_is_not_a_replay(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], flashcard_service: FlashcardService
) -> None:
    key = str(uuid.uuid4())
    for _ in range(2):
        student = _seed_user(pg_sessionmaker)
        _use_service(client, flashcard_service)
        _auth_as(client, student)
        card_id = _one_card(client)
        response = client.post(
            f"/api/student/flashcards/cards/{card_id}/review",
            json={"grade": "good", "clientReviewId": key},
        )
        assert response.status_code == 200
    assert _review_count(pg_sessionmaker) == 2


# ---------------------------------------------------------------------------
# The scheduled generation worker: durable, secret-gated, independent of the student session.
# ---------------------------------------------------------------------------


_SCHEDULER_AUDIENCE = "https://backend.example.run.app"
_SCHEDULER_INVOKER = "scheduler@project.iam.gserviceaccount.com"
_SCHEDULER_TOKEN = "scheduler-oidc-token"


def _worker_secret(client: TestClient, secret: str | None) -> None:
    client.app.dependency_overrides[get_settings] = lambda: SimpleNamespace(  # type: ignore[union-attr]
        flashcard_worker_secret=None if secret is None else SecretStr(secret),
        usage=UsageSettings(enforce=False),
        tasks=SimpleNamespace(
            backend_url=_SCHEDULER_AUDIENCE, invoker_service_account=_SCHEDULER_INVOKER
        ),
    )


def _stand_in_for_google(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Stub Google's ID-token check; return the headers of a scheduler call that passes it."""
    from google.oauth2 import id_token

    def verify(token: str, request: object, audience: str) -> dict[str, object]:
        if token != _SCHEDULER_TOKEN or audience != _SCHEDULER_AUDIENCE:
            raise ValueError("not a token for this backend")
        return {
            "iss": "https://accounts.google.com",
            "email": _SCHEDULER_INVOKER,
            "email_verified": True,
        }

    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)
    return {"authorization": f"Bearer {_SCHEDULER_TOKEN}"}


def test_the_generation_worker_endpoint_is_secret_gated(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    bearer = _stand_in_for_google(monkeypatch)
    student = _seed_user(pg_sessionmaker)
    generator = _mock_generator([GeneratedFlashcard(front="Q", back="A")], topic="1 Motion")
    service = FlashcardService(pg_sessionmaker, generator, now=lambda: _FIXED_NOW)
    _use_service(client, service)
    deck = service.start_generation(
        student, subject_code="0625", origin=DeckOrigin.topic, topic="1 Motion", count=3
    )
    path = "/api/internal/flashcards/generate"

    _worker_secret(client, None)
    assert client.post(path, headers={"x-cron-secret": "s3cret"}).status_code == 404
    _worker_secret(client, "s3cret")
    assert client.post(path).status_code == 403
    assert client.post(path, headers={"x-cron-secret": "wrong", **bearer}).status_code == 403
    # The scheduler route is on the public backend: the secret alone is never enough.
    assert client.post(path, headers={"x-cron-secret": "s3cret"}).status_code == 403
    generator.generate.assert_not_called()

    ok = client.post(path, headers={"x-cron-secret": "s3cret", **bearer})
    assert ok.status_code == 200
    assert ok.json() == {"claimed": 1}
    assert service.generation_status(student, deck.id).status.value == "ready"


def test_an_empty_worker_secret_never_authenticates(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    service = FlashcardService(pg_sessionmaker, _mock_generator([], topic="x"))
    _use_service(client, service)
    _worker_secret(client, "")
    path = "/api/internal/flashcards/generate"
    assert client.post(path).status_code == 403
    assert client.post(path, headers={"x-cron-secret": ""}).status_code == 403
