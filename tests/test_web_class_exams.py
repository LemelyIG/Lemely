"""Class exam routes: tenancy, spread, heatmap, answers, CSV, student paper (L8)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import quote

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.class_exclusion_repo import ClassExclusionRepository
from lemely.db.class_repo import ClassService
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.history_repo import DbHistoryStore
from lemely.db.models import School, SchoolMembership, User
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import (
    ConfidenceBand,
    MarkerSource,
    MembershipRole,
    ReviewReason,
    ReviewStatus,
    Role,
    SessionMonth,
)
from lemely.db.models.ops import ReviewQueueItem
from lemely.runtime.config import DatabaseSettings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_class_exclusion_repository,
    get_class_service,
    get_exam_cells_repo,
    get_history_store,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


def _reachable(url: str) -> bool:
    engine = create_engine(make_url(url).set(database="postgres"))
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


@pytest.fixture
def sm() -> Iterator[sessionmaker[Session]]:
    base_url = DatabaseSettings().url
    if not _reachable(base_url):
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    name = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(make_url(base_url).set(database=name))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def classes(sm: sessionmaker[Session]) -> ClassService:
    return ClassService(sm)


@pytest.fixture
def client(sm: sessionmaker[Session], classes: ClassService) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_history_store] = lambda: DbHistoryStore(sm)
    app.dependency_overrides[get_class_service] = lambda: classes
    app.dependency_overrides[get_class_exclusion_repository] = lambda: ClassExclusionRepository(sm)
    app.dependency_overrides[get_exam_cells_repo] = lambda: ExamCellsRepository(sm)
    yield TestClient(app)
    app.dependency_overrides.clear()


def _user(sm: sessionmaker[Session], role: Role, name: str | None = None) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as s:
        s.add(User(id=uid, email=f"{uid}@example.com", role=role, display_name=name))
    return uid


def _as(client: TestClient, user: uuid.UUID, role: Role = Role.teacher) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user), role=role.value
    )


def _paper(
    sm: sessionmaker[Session],
    student: uuid.UUID,
    marks: list[int | None],
    *,
    grade: str,
    days_ago: int = 1,
    paper: int = 4,
    review_q: int | None = None,
) -> uuid.UUID:
    """One 0580/4x May/June 2025 attempt with three 4-mark questions."""
    attempt = uuid.uuid4()
    awarded = sum(m or 0 for m in marks)
    with sm.begin() as s:
        s.add(
            Attempt(
                id=attempt,
                user_id=student,
                subject_code="0580",
                session_month=SessionMonth.may_june,
                session_year=2025,
                paper_number=paper,
                paper_variant=2,
                awarded_marks=awarded,
                maximum_marks=12,
                percentage=round(awarded / 12 * 100, 2),
                grade=grade,
                recorded_at=datetime.now(UTC) - timedelta(days=days_ago),
            )
        )
        s.flush()
        for i, mark in enumerate(marks, start=1):
            qr = QuestionResult(
                id=uuid.uuid4(),
                attempt_id=attempt,
                question_id=str(i),
                awarded_marks=mark or 0,
                maximum_marks=4,
                confidence_band=ConfidenceBand.high,
                confidence_score=0.9,
                marker_source=MarkerSource.blank if mark is None else MarkerSource.ai,
                topic=["Percentages", "Density and units", "Vectors"][i - 1],
                student_answer=None if mark is None else f"answer {i}",
            )
            s.add(qr)
            s.flush()
            if review_q == i:
                s.add(
                    ReviewQueueItem(
                        attempt_id=attempt,
                        question_result_id=qr.id,
                        question_id=str(i),
                        reason=ReviewReason.low_confidence,
                        status=ReviewStatus.open,
                    )
                )
    return attempt


def _class_with(
    sm: sessionmaker[Session], classes: ClassService, n: int
) -> tuple[uuid.UUID, str, list[uuid.UUID]]:
    teacher = _user(sm, Role.teacher)
    cls = classes.create_class(teacher, "10B")
    assert cls.join_code is not None
    students = []
    for i in range(n):
        student = _user(sm, Role.student, f"Student {i}")
        classes.join_by_code(student, cls.join_code)
        students.append(student)
    return teacher, str(cls.class_id), students


KEY = "0580-42-mj-2025"


def test_exam_list_groups_attempts_into_tiles(client: TestClient, sm, classes) -> None:
    teacher, class_id, (a, b) = _class_with(sm, classes, 2)
    _paper(sm, a, [4, 4, 4], grade="A*", review_q=2)
    _paper(sm, b, [2, 0, None], grade="E")
    _paper(sm, b, [1, 1, 1], grade="E", paper=2, days_ago=40)
    _as(client, teacher)
    body = client.get(f"/api/classes/{class_id}/analytics/exams").json()
    assert body["className"] == "10B"
    assert body["studentCount"] == 2
    assert [e["examKey"] for e in body["exams"]] == [KEY, "0580-22-mj-2025"]
    tile = body["exams"][0]
    assert tile["code"] == "0580/42"
    assert tile["session"] == "May/Jun 2025"
    assert tile["paperCount"] == 2
    assert tile["average"] == 58
    assert tile["answersToReview"] == 1
    assert tile["title"].endswith("Paper 4")


def test_exam_detail_spread_questions_heatmap(client: TestClient, sm, classes) -> None:
    teacher, class_id, students = _class_with(sm, classes, 5)
    marks = [[4, 4, 4], [4, 2, 0], [2, 1, None], [3, 0, 4], [1, 0, 2]]
    for student, row in zip(students, marks, strict=True):
        _paper(sm, student, row, grade="C")
    _as(client, teacher)
    body = client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}").json()
    assert body["paperCount"] == 5
    assert body["heatmapReady"] is True
    assert body["heatmapMinPapers"] == 5
    assert [q["questionId"] for q in body["questions"]] == ["1", "2", "3"]
    assert body["questions"][1]["averagePercent"] == 35
    assert body["questions"][2]["blankCount"] == 1
    assert len(body["heatmap"]) == 5
    blank_row = next(r for r in body["heatmap"] if any(c["awarded"] is None for c in r["cells"]))
    assert blank_row["cells"][2]["questionResultId"]
    assert body["students"][0]["percentage"] <= body["students"][-1]["percentage"]


def test_unshared_paper_listed_but_not_counted(client: TestClient, sm, classes) -> None:
    teacher, class_id, (a, b) = _class_with(sm, classes, 2)
    _paper(sm, a, [4, 4, 4], grade="A*")
    hidden = _paper(sm, b, [0, 0, 0], grade="U")
    _as(client, teacher)
    assert client.post(f"/api/classes/{class_id}/papers/{hidden}/unshare").status_code == 204
    body = client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}").json()
    assert body["paperCount"] == 1
    assert body["unsharedCount"] == 1
    assert body["average"] == 100
    assert body["students"][-1]["unshared"] is True
    assert body["students"][-1]["attemptId"] == str(hidden)
    assert body["heatmapReady"] is False


def test_question_answers_lowest_first(client: TestClient, sm, classes) -> None:
    teacher, class_id, (a, b) = _class_with(sm, classes, 2)
    _paper(sm, a, [4, 4, 4], grade="A*")
    _paper(sm, b, [2, None, 1], grade="E", review_q=2)
    _as(client, teacher)
    body = client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}/questions/2").json()
    assert body["topic"] == "Density and units"
    assert body["maximumMarks"] == 4
    assert [x["awarded"] for x in body["answers"]] == [None, 4]
    assert body["answers"][0]["reviewItemId"]
    assert (
        client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}/questions/99").status_code == 404
    )


def test_marks_csv(client: TestClient, sm, classes) -> None:
    teacher, class_id, (a,) = _class_with(sm, classes, 1)
    _paper(sm, a, [4, None, 1], grade="C")
    _as(client, teacher)
    res = client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}/marks.csv")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/csv")
    assert 'filename="10B 0580-42 May-Jun 2025.csv"' in res.headers["content-disposition"]
    lines = res.text.strip().splitlines()
    assert lines[0] == "Student,Q1,Q2,Q3,Total,Out of,Percentage,Grade,Shared with class"
    assert lines[1] == "Student 0,4,,1,5,12,42,C,yes"


def test_tenancy_and_validation(client: TestClient, sm, classes) -> None:
    teacher, class_id, (a,) = _class_with(sm, classes, 1)
    _paper(sm, a, [4, 4, 4], grade="A*")
    stranger = _user(sm, Role.teacher)
    _as(client, stranger)
    assert client.get(f"/api/classes/{class_id}/analytics/exams").status_code == 403
    assert client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}").status_code == 403
    assert client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}/marks.csv").status_code == 403
    _as(client, teacher)
    assert client.get(f"/api/classes/{uuid.uuid4()}/analytics/exams").status_code == 404
    assert client.get("/api/classes/not-a-uuid/analytics/exams").status_code == 422
    assert client.get(f"/api/classes/{class_id}/analytics/exams/garbage").status_code == 422
    assert client.get(f"/api/classes/{class_id}/analytics/exams/0625-11-on-2020").status_code == 404
    student = _user(sm, Role.student)
    _as(client, student, Role.student)
    assert client.get(f"/api/classes/{class_id}/analytics/exams").status_code == 403
    admin = _user(sm, Role.platform_admin)
    _as(client, admin, Role.platform_admin)
    assert client.get(f"/api/classes/{class_id}/analytics/exams").status_code == 403


def test_empty_class_lists_no_exams(client: TestClient, sm, classes) -> None:
    teacher, class_id, _ = _class_with(sm, classes, 0)
    _as(client, teacher)
    body = client.get(f"/api/classes/{class_id}/analytics/exams").json()
    assert body["exams"] == []
    assert body["studentCount"] == 0


def _leave_out(sm: sessionmaker[Session], attempt: uuid.UUID, question_id: str) -> None:
    """Mark one question as left out of the paper total (an optional question)."""
    with sm.begin() as s:
        s.execute(
            sa.update(QuestionResult)
            .where(QuestionResult.attempt_id == attempt, QuestionResult.question_id == question_id)
            .values(not_counted=True)
        )


def test_a_question_left_out_of_the_total_is_flagged_and_costs_nothing(
    client: TestClient, sm, classes
) -> None:
    teacher, class_id, students = _class_with(sm, classes, 5)
    marks = [[4, 4, 4], [4, 2, 0], [2, 1, 4], [3, 0, 4], [1, 0, 2]]
    attempts = [
        _paper(sm, student, row, grade="C") for student, row in zip(students, marks, strict=True)
    ]
    _leave_out(sm, attempts[1], "3")  # a 0 out of 4 that does not count
    _as(client, teacher)

    detail = client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}").json()
    paper = client.get(f"/api/teacher/students/{students[1]}/papers/{attempts[1]}").json()

    third = next(q for q in detail["questions"] if q["questionId"] == "3")
    assert third["averagePercent"] == 88  # 14 of 16: the left-out zero is no class result
    row = next(r for r in detail["heatmap"] if r["attemptId"] == str(attempts[1]))
    assert [c["questionId"] for c in row["cells"] if c.get("notCounted")] == ["3"]
    assert all("notCounted" not in c for r in detail["heatmap"] if r is not row for c in r["cells"])
    flagged = {q["questionId"]: q for q in paper["questions"]}
    assert (flagged["3"]["notCounted"], flagged["3"]["marksLost"]) == (True, 0)
    assert "notCounted" not in flagged["2"]


def test_a_question_no_paper_counts_keeps_its_column_flagged(
    client: TestClient, sm, classes
) -> None:
    teacher, class_id, (a,) = _class_with(sm, classes, 1)
    attempt = _paper(sm, a, [4, 1, 2], grade="C")
    _leave_out(sm, attempt, "3")  # the only paper leaves Q3 out
    _as(client, teacher)

    detail = client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}").json()
    answers = client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}/questions/3").json()

    by_id = {q["questionId"]: q for q in detail["questions"]}
    assert sorted(by_id) == ["1", "2", "3"]  # the column is still there
    assert by_id["3"]["notCounted"] is True
    assert (by_id["3"]["maximumMarks"], by_id["3"]["blankCount"]) == (4, 0)
    assert "notCounted" not in by_id["1"]
    assert answers["notCounted"] is True
    assert (
        "notCounted"
        not in client.get(f"/api/classes/{class_id}/analytics/exams/{KEY}/questions/1").json()
    )


def test_student_paper_view(client: TestClient, sm, classes) -> None:
    teacher, _class_id, (a,) = _class_with(sm, classes, 1)
    attempt = _paper(sm, a, [4, 1, None], grade="C", review_q=2)
    _as(client, teacher)
    body = client.get(f"/api/teacher/students/{a}/papers/{attempt}").json()
    assert body["code"] == "0580/42"
    assert body["answersToReview"] == 1
    assert [(q["questionId"], q["marksLost"]) for q in body["questions"]] == [
        ("1", 0),
        ("2", 3),
        ("3", 4),
    ]
    assert body["questions"][1]["reviewItemId"]
    assert client.get(f"/api/teacher/students/{a}/papers/{uuid.uuid4()}").status_code == 404
    stranger = _user(sm, Role.teacher)
    _as(client, stranger)
    assert client.get(f"/api/teacher/students/{a}/papers/{attempt}").status_code == 403
    _as(client, teacher)
    assert client.get(f"/api/teacher/students/{uuid.uuid4()}/papers/{attempt}").status_code == 404


# ---------------------------------------------------------------------------
# Tenancy gaps (#395). Each denial is paired with an allowed call on the same
# fixture, so a route that refused everyone could not pass on its own.
# ---------------------------------------------------------------------------


def test_question_answers_refuse_a_teacher_who_does_not_own_the_class(
    client: TestClient, sm, classes
) -> None:
    teacher, class_id, (a,) = _class_with(sm, classes, 1)
    _paper(sm, a, [4, 1, 2], grade="C", review_q=2)
    path = f"/api/classes/{class_id}/analytics/exams/{KEY}/questions/2"
    _as(client, teacher)
    assert client.get(path).status_code == 200
    _as(client, _user(sm, Role.teacher))
    resp = client.get(path)
    assert resp.status_code == 403
    assert "answers" not in resp.json()


def _school(sm: sessionmaker[Session], *, admin: uuid.UUID, teacher: uuid.UUID) -> uuid.UUID:
    school_id = uuid.uuid4()
    with sm.begin() as s:
        s.add(School(id=school_id, name=f"School {school_id.hex[:6]}", seat_quota=5))
        s.flush()
        s.add_all(
            [
                SchoolMembership(
                    school_id=school_id, user_id=admin, membership_role=MembershipRole.school_admin
                ),
                SchoolMembership(
                    school_id=school_id, user_id=teacher, membership_role=MembershipRole.teacher
                ),
            ]
        )
    return school_id


def test_a_school_admin_from_another_school_is_refused(client: TestClient, sm, classes) -> None:
    teacher = _user(sm, Role.teacher)
    own_admin = _user(sm, Role.school_admin)
    school = _school(sm, admin=own_admin, teacher=teacher)
    cls = classes.create_class(teacher, "10B", school_id=school)
    assert cls.join_code is not None
    student = _user(sm, Role.student, "Student 0")
    classes.join_by_code(student, cls.join_code)
    attempt = _paper(sm, student, [4, 1, 2], grade="C", review_q=2)
    foreign_admin = _user(sm, Role.school_admin)
    _school(sm, admin=foreign_admin, teacher=_user(sm, Role.teacher))

    base = f"/api/classes/{cls.class_id}/analytics/exams"
    class_paths = [base, f"{base}/{KEY}", f"{base}/{KEY}/marks.csv", f"{base}/{KEY}/questions/2"]
    paper_path = f"/api/teacher/students/{student}/papers/{attempt}"

    _as(client, own_admin, Role.school_admin)
    for path in [*class_paths, paper_path]:
        assert client.get(path).status_code == 200, path

    _as(client, foreign_admin, Role.school_admin)
    for path in [*class_paths, paper_path]:
        assert client.get(path).status_code == 403, path


def test_student_paper_is_404_for_another_students_attempt(client: TestClient, sm, classes) -> None:
    """Both students are the caller's: only the pairing is wrong, so the route must check it."""
    teacher, _class_id, (a, b) = _class_with(sm, classes, 2)
    attempt_a = _paper(sm, a, [4, 4, 4], grade="A*")
    attempt_b = _paper(sm, b, [1, 0, 2], grade="E", review_q=2)
    _as(client, teacher)
    assert client.get(f"/api/teacher/students/{b}/papers/{attempt_b}").status_code == 200
    assert client.get(f"/api/teacher/students/{a}/papers/{attempt_a}").status_code == 200
    resp = client.get(f"/api/teacher/students/{a}/papers/{attempt_b}")
    assert resp.status_code == 404
    assert "questions" not in resp.json()


def test_marks_csv_non_latin_class_name(client: TestClient, sm, classes) -> None:
    teacher = _user(sm, Role.teacher)
    cls = classes.create_class(teacher, "الصف ١٠ب")
    assert cls.join_code is not None
    student = _user(sm, Role.student, "Student 0")
    classes.join_by_code(student, cls.join_code)
    _paper(sm, student, [4, None, 1], grade="C")
    _as(client, teacher)
    res = client.get(f"/api/classes/{cls.class_id}/analytics/exams/{KEY}/marks.csv")
    assert res.status_code == 200
    disposition = res.headers["content-disposition"]
    assert disposition.isascii()
    assert 'filename="0580-42 May-Jun 2025.csv"' in disposition
    assert "filename*=UTF-8''" in disposition
    assert quote("الصف ١٠ب", safe="") in disposition
