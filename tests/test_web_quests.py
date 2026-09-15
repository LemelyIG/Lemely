"""Route tests for ``GET /api/student/quests`` (D1c).

Self-contained, mirroring ``tests/test_web_achievements.py``: a throwaway
Postgres DB per test, skipped cleanly when unreachable, quests read through a
real :class:`~lemely.db.quest_repo.QuestService` bound to the same database.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models import User
from lemely.db.models.enums import Role
from lemely.db.quest_repo import QuestService
from lemely.db.xp_repo import XpService
from lemely.runtime.config import DatabaseSettings
from lemely.web import create_app
from lemely.web.deps import AuthContext, get_auth_context, get_quest_service

if TYPE_CHECKING:
    from collections.abc import Iterator

_NOON_UTC = datetime(2026, 1, 20, 12, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------------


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


@pytest.fixture
def xp_service(pg_sessionmaker: sessionmaker[Session]) -> XpService:
    return XpService(pg_sessionmaker, now=lambda: _NOON_UTC)


@pytest.fixture
def quest_service(pg_sessionmaker: sessionmaker[Session], xp_service: XpService) -> QuestService:
    return QuestService(pg_sessionmaker, xp_service, now=lambda: _NOON_UTC)


@pytest.fixture
def client(
    pg_sessionmaker: sessionmaker[Session], quest_service: QuestService
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_quest_service] = lambda: quest_service
    yield TestClient(app)
    app.dependency_overrides.clear()


def _seed_user(sm: sessionmaker[Session], role: Role = Role.student) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=role, display_name="Student"))
    return uid


def _auth_as(client: TestClient, user_id: uuid.UUID, role: Role) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user_id), role=role.value
    )


# ---------------------------------------------------------------------------
# Authorization.
# ---------------------------------------------------------------------------


class TestAuthz:
    @pytest.mark.parametrize(
        "role", [Role.teacher, Role.parent, Role.school_admin, Role.platform_admin]
    )
    def test_only_a_student_may_read_their_quests(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session], role: Role
    ) -> None:
        _auth_as(client, _seed_user(pg_sessionmaker, role), role)
        assert client.get("/api/student/quests").status_code == 403

    def test_the_openapi_path_is_registered(self, client: TestClient) -> None:
        assert "/api/student/quests" in client.app.openapi()["paths"]  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Today's quests.
# ---------------------------------------------------------------------------


class TestTodaysQuests:
    def test_shape_is_exactly_three_quests(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        student_id = _seed_user(pg_sessionmaker)
        _auth_as(client, student_id, Role.student)

        response = client.get("/api/student/quests")

        assert response.status_code == 200
        body = response.json()
        quests = body["quests"]
        assert len(quests) == 3
        kinds = {q["kind"] for q in quests}
        assert kinds == {"mark_paper", "review_cards", "complete_practice"}
        for quest in quests:
            assert set(quest) == {
                "id",
                "kind",
                "title",
                "target",
                "progress",
                "xpReward",
                "completedAt",
            }
            assert quest["progress"] == 0
            assert quest["completedAt"] is None
            assert quest["xpReward"] == 20

    def test_reading_twice_returns_the_same_three_quests(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        student_id = _seed_user(pg_sessionmaker)
        _auth_as(client, student_id, Role.student)

        first = client.get("/api/student/quests").json()["quests"]
        second = client.get("/api/student/quests").json()["quests"]

        assert {q["id"] for q in first} == {q["id"] for q in second}


# ---------------------------------------------------------------------------
# History window (?days=).
# ---------------------------------------------------------------------------


class TestQuestHistory:
    def test_days_param_returns_that_many_days_today_first(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        student_id = _seed_user(pg_sessionmaker)
        _auth_as(client, student_id, Role.student)
        # Generate today's set first.
        today_quests = client.get("/api/student/quests").json()["quests"]

        response = client.get("/api/student/quests?days=7")

        assert response.status_code == 200
        body = response.json()
        days = body["days"]
        assert len(days) == 7
        assert days[0]["date"] == "2026-01-20"
        assert {q["id"] for q in days[0]["quests"]} == {q["id"] for q in today_quests}
        # No backfill: every earlier day has no quests, since nobody read
        # them while they were "today".
        assert all(day["quests"] == [] for day in days[1:])

    def test_days_out_of_range_is_rejected(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        student_id = _seed_user(pg_sessionmaker)
        _auth_as(client, student_id, Role.student)

        assert client.get("/api/student/quests?days=0").status_code == 422
