"""Route tests for ``GET /api/student/achievements`` and parent ``recentAchievements`` (D1).

Self-contained, mirroring ``tests/test_web_xp.py``: a throwaway Postgres DB
per test, skipped cleanly when unreachable, achievements seeded through a
real :class:`~lemely.db.achievement_repo.AchievementService` bound to the
same database. Covers: a student sees their own list; a teacher is 403'd;
the parent overview carries ``recentAchievements``.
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

from lemely.core.history import PaperRecord
from lemely.core.schemas import ExamMetadata
from lemely.db.achievement_repo import AchievementService
from lemely.db.base import Base
from lemely.db.class_repo import ClassService
from lemely.db.history_repo import DbHistoryStore
from lemely.db.leaderboard_repo import LeaderboardService
from lemely.db.models import ParentChildLink, Subject, User
from lemely.db.models.enums import Role
from lemely.db.parent_repo import ParentLinkService
from lemely.db.student_profile_repo import StudentProfileService
from lemely.runtime.config import DatabaseSettings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_achievement_service,
    get_auth_context,
    get_class_service,
    get_history_store,
    get_parent_link_service,
    get_student_profile_service,
)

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
def achievement_service(pg_sessionmaker: sessionmaker[Session]) -> AchievementService:
    history_store = DbHistoryStore(pg_sessionmaker)
    leaderboard = LeaderboardService(pg_sessionmaker, now=lambda: _NOON_UTC)
    return AchievementService(pg_sessionmaker, history_store, leaderboard, now=lambda: _NOON_UTC)


@pytest.fixture
def client(
    pg_sessionmaker: sessionmaker[Session], achievement_service: AchievementService
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_achievement_service] = lambda: achievement_service
    app.dependency_overrides[get_history_store] = lambda: DbHistoryStore(pg_sessionmaker)
    app.dependency_overrides[get_class_service] = lambda: ClassService(pg_sessionmaker)
    app.dependency_overrides[get_parent_link_service] = lambda: ParentLinkService(pg_sessionmaker)
    app.dependency_overrides[get_student_profile_service] = lambda: StudentProfileService(
        pg_sessionmaker
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def _seed_user(sm: sessionmaker[Session], role: Role = Role.student) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=role, display_name="Student"))
    return uid


def _link(sm: sessionmaker[Session], *, parent_id: uuid.UUID, child_id: uuid.UUID) -> None:
    with sm.begin() as session:
        session.add(ParentChildLink(parent_id=parent_id, child_id=child_id))


def _auth_as(client: TestClient, user_id: uuid.UUID, role: Role) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user_id), role=role.value
    )


def _seed_subject(sm: sessionmaker[Session], code: str = "0625", name: str = "Physics") -> None:
    with sm.begin() as session:
        existing = session.scalar(sa.select(Subject).where(Subject.code == code))
        if existing is None:
            session.add(Subject(code=code, name=name))


def _seed_three_a_papers(sm: sessionmaker[Session], student_id: uuid.UUID) -> None:
    _seed_subject(sm)
    history_store = DbHistoryStore(sm)
    for day in (1, 8, 15):
        history_store.append(
            str(student_id),
            PaperRecord(
                student_id=str(student_id),
                metadata=ExamMetadata(
                    subject_code="0625",
                    paper_number=1,
                    paper_variant=1,
                    session_month="May/June",
                    session_year=2026,
                ),
                awarded_marks=80,
                maximum_marks=100,
                percentage=80.0,
                grade="A",
                weak_areas=[],
                recorded_at=datetime(2026, 1, day, tzinfo=UTC).isoformat(),
            ),
        )


# ---------------------------------------------------------------------------
# Authorization.
# ---------------------------------------------------------------------------


class TestAuthz:
    @pytest.mark.parametrize(
        "role", [Role.teacher, Role.parent, Role.school_admin, Role.platform_admin]
    )
    def test_only_a_student_may_read_their_achievements(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session], role: Role
    ) -> None:
        _auth_as(client, _seed_user(pg_sessionmaker, role), role)
        assert client.get("/api/student/achievements").status_code == 403

    def test_the_openapi_path_is_registered(self, client: TestClient) -> None:
        assert "/api/student/achievements" in client.app.openapi()["paths"]  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# The student's own list.
# ---------------------------------------------------------------------------


class TestStudentAchievements:
    def test_a_brand_new_student_gets_an_empty_list(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        student_id = _seed_user(pg_sessionmaker)
        _auth_as(client, student_id, Role.student)

        response = client.get("/api/student/achievements")

        assert response.status_code == 200
        assert response.json() == {"achievements": []}

    def test_three_a_papers_in_a_row_earns_subject_mastery(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        student_id = _seed_user(pg_sessionmaker)
        _seed_three_a_papers(pg_sessionmaker, student_id)
        _auth_as(client, student_id, Role.student)

        response = client.get("/api/student/achievements")

        assert response.status_code == 200
        achievements = response.json()["achievements"]
        assert len(achievements) == 1
        row = achievements[0]
        assert row["kind"] == "subject_mastery"
        assert row["subjectCode"] == "0625"
        assert "three A-grade papers in a row" in row["title"]

    def test_reading_twice_does_not_duplicate_the_achievement(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        student_id = _seed_user(pg_sessionmaker)
        _seed_three_a_papers(pg_sessionmaker, student_id)
        _auth_as(client, student_id, Role.student)

        client.get("/api/student/achievements")
        response = client.get("/api/student/achievements")

        assert len(response.json()["achievements"]) == 1


# ---------------------------------------------------------------------------
# Parent overview.
# ---------------------------------------------------------------------------


class TestParentOverview:
    def test_recent_achievements_appear_on_the_child_overview(
        self,
        client: TestClient,
        pg_sessionmaker: sessionmaker[Session],
        achievement_service: AchievementService,
    ) -> None:
        parent_id = _seed_user(pg_sessionmaker, Role.parent)
        child_id = _seed_user(pg_sessionmaker, Role.student)
        _link(pg_sessionmaker, parent_id=parent_id, child_id=child_id)
        _seed_three_a_papers(pg_sessionmaker, child_id)
        # The child's own read is what evaluates; the parent route only lists.
        achievement_service.evaluate(child_id, now=_NOON_UTC)

        _auth_as(client, parent_id, Role.parent)
        response = client.get(f"/api/parent/children/{child_id}")

        assert response.status_code == 200
        recent = response.json()["recentAchievements"]
        assert len(recent) == 1
        assert recent[0]["kind"] == "subject_mastery"

    def test_empty_when_the_child_has_earned_nothing(
        self, client: TestClient, pg_sessionmaker: sessionmaker[Session]
    ) -> None:
        parent_id = _seed_user(pg_sessionmaker, Role.parent)
        child_id = _seed_user(pg_sessionmaker, Role.student)
        _link(pg_sessionmaker, parent_id=parent_id, child_id=child_id)

        _auth_as(client, parent_id, Role.parent)
        response = client.get(f"/api/parent/children/{child_id}")

        assert response.status_code == 200
        assert response.json()["recentAchievements"] == []
