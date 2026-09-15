"""HTTP-layer tests for D2c: near-boundary roster + honest subject forecast.

Mirrors ``tests/test_web_classes.py``'s fixture shape (a real ``ClassService``
bound to a throwaway Postgres DB, plus a real ``HistoryStore``) and
``tests/test_web_parent.py``'s boundary-distance tests (0625 paper 2,
Extended, is examined every session on record and publishes a real
subject-default B threshold — 57.82%, i.e. 47/80 — so the exact
marks-from-boundary arithmetic can be asserted, not just its shape).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.history import PaperRecord
from lemely.core.schemas import ExamMetadata, WeakArea
from lemely.db.at_risk_repo import AtRiskAckService
from lemely.db.base import Base
from lemely.db.class_repo import ClassService
from lemely.db.models import User
from lemely.db.models.enums import Role
from lemely.io.history_store import HistoryStore
from lemely.runtime.config import DatabaseSettings, Settings, load_settings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_at_risk_ack_service,
    get_auth_context,
    get_class_service,
    get_history_store,
    get_settings,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


# ---------------------------------------------------------------------------
# Fixtures (mirrors tests/test_web_classes.py).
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
def settings(tmp_path: Path) -> Settings:
    base = load_settings()
    data = base.model_dump()
    data["paths"]["output_dir"] = tmp_path / "outputs"
    return Settings.model_validate(data)


@pytest.fixture
def history_store(settings: Settings) -> HistoryStore:
    return HistoryStore(settings.paths.output_dir / "history")


@pytest.fixture
def class_service(pg_sessionmaker: sessionmaker[Session]) -> ClassService:
    return ClassService(pg_sessionmaker)


@pytest.fixture
def client(
    settings: Settings,
    history_store: HistoryStore,
    class_service: ClassService,
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_history_store] = lambda: history_store
    app.dependency_overrides[get_class_service] = lambda: class_service
    app.dependency_overrides[get_at_risk_ack_service] = lambda: AtRiskAckService(
        class_service._sessionmaker, class_service
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def _seed_user(sm: sessionmaker[Session], role: Role, display_name: str | None = None) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=role, display_name=display_name))
    return uid


def _auth_as(client: TestClient, user_id: uuid.UUID, role: Role) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user_id), role=role.value
    )


def _recent(days_ago: int = 0) -> str:
    return (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()


def _paper(
    student_id: uuid.UUID,
    *,
    subject_code: str = "0625",
    paper_number: int = 2,
    paper_variant: int = 2,
    percentage: float,
    grade: str,
    awarded: int,
    maximum: int = 80,
    days_ago: int = 1,
) -> PaperRecord:
    """A grade-bearing 0625 record. Defaults to paper 2 (Extended MCQ), the
    same paper ``tests/test_web_parent.py``'s boundary-distance tests use —
    examined every session on record, with a real subject-default B
    threshold of 57.82% (47/80).
    """
    return PaperRecord(
        student_id=str(student_id),
        metadata=ExamMetadata(
            subject_code=subject_code,
            paper_number=paper_number,
            paper_variant=paper_variant,
            session_month="May/June",
            session_year=2020,
        ),
        awarded_marks=awarded,
        maximum_marks=maximum,
        percentage=percentage,
        grade=grade,
        weak_areas=[
            WeakArea(
                topic="Thermal physics",
                lost_marks=10,
                maximum_marks=40,
                accuracy=0.75,
                question_ids=["3a"],
            )
        ],
        recorded_at=_recent(days_ago),
    )


# ---------------------------------------------------------------------------
# nearBoundary (D2c).
# ---------------------------------------------------------------------------


def test_near_boundary_includes_a_student_close_to_the_next_grade(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    student = _seed_user(pg_sessionmaker, Role.student, display_name="Close")
    cls = class_service.create_class(teacher, "Physics 10A", subject_code="0625")
    assert cls.join_code is not None
    class_service.join_by_code(student, cls.join_code)
    # 44/80 = 55.0% is exactly 3 marks short of the 47/80 B threshold.
    history_store.append(
        str(student), _paper(student, percentage=55.0, grade="C", awarded=44, maximum=80)
    )

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}").json()

    assert body["nearBoundary"] == [
        {
            "studentId": str(student),
            "displayName": "Close",
            "grade": "C",
            "nextGrade": "B",
            "marksNeeded": 3,
            "subjectCode": "0625",
            "paperId": "0625/22",
        }
    ]


def test_near_boundary_excludes_a_student_far_from_the_next_grade(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    student = _seed_user(pg_sessionmaker, Role.student, display_name="Far")
    cls = class_service.create_class(teacher, "Physics 10A", subject_code="0625")
    assert cls.join_code is not None
    class_service.join_by_code(student, cls.join_code)
    # 20/80 = 25%, far below the 47/80 B threshold.
    history_store.append(
        str(student), _paper(student, percentage=25.0, grade="U", awarded=20, maximum=80)
    )

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}").json()

    assert body["nearBoundary"] == []


def test_near_boundary_sorted_by_marks_needed_ascending(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    closer = _seed_user(pg_sessionmaker, Role.student, display_name="Closer")
    further = _seed_user(pg_sessionmaker, Role.student, display_name="Further")
    cls = class_service.create_class(teacher, "Physics 10A", subject_code="0625")
    assert cls.join_code is not None
    class_service.join_by_code(closer, cls.join_code)
    class_service.join_by_code(further, cls.join_code)
    # 46/80: 1 mark short of the 47/80 B threshold.
    history_store.append(
        str(closer), _paper(closer, percentage=57.5, grade="C", awarded=46, maximum=80)
    )
    # 44/80: 3 marks short.
    history_store.append(
        str(further), _paper(further, percentage=55.0, grade="C", awarded=44, maximum=80)
    )

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}").json()

    assert [row["displayName"] for row in body["nearBoundary"]] == ["Closer", "Further"]
    assert [row["marksNeeded"] for row in body["nearBoundary"]] == [1, 3]


def test_near_boundary_empty_for_a_class_with_no_qualifying_students(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher, "Empty class")

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}").json()
    assert body["nearBoundary"] == []


def test_near_boundary_checks_any_subject_when_the_class_has_no_subject_code(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """A class not scoped to one subject still finds a near-boundary student
    off their latest grade-bearing paper, in whatever subject that paper is.
    """
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    student = _seed_user(pg_sessionmaker, Role.student, display_name="Close")
    cls = class_service.create_class(teacher, "Mixed set")
    assert cls.join_code is not None
    class_service.join_by_code(student, cls.join_code)
    # 44/80 = 55.0% is exactly 3 marks short of the 47/80 B threshold.
    history_store.append(
        str(student), _paper(student, percentage=55.0, grade="C", awarded=44, maximum=80)
    )

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}").json()

    assert body["nearBoundary"] == [
        {
            "studentId": str(student),
            "displayName": "Close",
            "grade": "C",
            "nextGrade": "B",
            "marksNeeded": 3,
            "subjectCode": "0625",
            "paperId": "0625/22",
        }
    ]


# ---------------------------------------------------------------------------
# GET /api/classes/{class_id}/subject-forecast (D2c).
# ---------------------------------------------------------------------------


def test_subject_forecast_computes_mean_and_modal_grade(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    amelia = _seed_user(pg_sessionmaker, Role.student, display_name="Amelia")
    jonas = _seed_user(pg_sessionmaker, Role.student, display_name="Jonas")
    unmarked = _seed_user(pg_sessionmaker, Role.student, display_name="Unmarked")
    cls = class_service.create_class(teacher, "Physics 10A", subject_code="0625")
    assert cls.join_code is not None
    class_service.join_by_code(amelia, cls.join_code)
    class_service.join_by_code(jonas, cls.join_code)
    class_service.join_by_code(unmarked, cls.join_code)
    history_store.append(
        str(amelia), _paper(amelia, percentage=90.0, grade="A", awarded=72, maximum=80)
    )
    history_store.append(
        str(jonas), _paper(jonas, percentage=50.0, grade="D", awarded=40, maximum=80)
    )

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}/subject-forecast?subjectCode=0625").json()

    assert body["subjectCode"] == "0625"
    assert body["studentCount"] == 3
    assert body["sampleSize"] == 2
    assert body["meanPercentage"] == 70.0
    assert body["modalGrade"] in {"A", "D"}  # tied; deterministic per _GRADE_ORDER
    counts = {row["grade"]: row["count"] for row in body["gradeCounts"]}
    assert counts["A"] == 1
    assert counts["D"] == 1
    assert counts["B"] == 0
    assert body["basis"] == "latest marked paper per enrolled student"


def test_subject_forecast_no_marked_papers_reports_nulls_not_zero(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    student = _seed_user(pg_sessionmaker, Role.student, display_name="Fresh")
    cls = class_service.create_class(teacher, "Physics 10A", subject_code="0625")
    assert cls.join_code is not None
    class_service.join_by_code(student, cls.join_code)

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}/subject-forecast?subjectCode=0625").json()

    assert body["studentCount"] == 1
    assert body["sampleSize"] == 0
    assert body["meanPercentage"] is None
    assert body["modalGrade"] is None


def test_subject_forecast_never_averages_a_different_subjects_papers(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    student = _seed_user(pg_sessionmaker, Role.student, display_name="Amelia")
    cls = class_service.create_class(teacher, "Physics 10A", subject_code="0625")
    assert cls.join_code is not None
    class_service.join_by_code(student, cls.join_code)
    history_store.append(
        str(student),
        _paper(student, subject_code="0620", percentage=10.0, grade="U", awarded=8, maximum=80),
    )

    _auth_as(client, teacher, Role.teacher)
    body = client.get(f"/api/classes/{cls.class_id}/subject-forecast?subjectCode=0625").json()

    assert body["sampleSize"] == 0
    assert body["meanPercentage"] is None


def test_subject_forecast_by_non_owner_is_403(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.teacher)
    stranger = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(owner, "Physics 10A", subject_code="0625")

    _auth_as(client, stranger, Role.teacher)
    resp = client.get(f"/api/classes/{cls.class_id}/subject-forecast?subjectCode=0625")
    assert resp.status_code == 403


def test_subject_forecast_unknown_class_is_404(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    _auth_as(client, teacher, Role.teacher)
    resp = client.get(f"/api/classes/{uuid.uuid4()}/subject-forecast?subjectCode=0625")
    assert resp.status_code == 404
