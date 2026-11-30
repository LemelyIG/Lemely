"""TeacherPaperRepository results link (redesign L6, decision 9): who may link what."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import AttemptOrigin, Role
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.teacher_paper_repo import ResultsLinkError, TeacherPaperRepository
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper, seed_user  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _repo(sm: sessionmaker[Session]) -> TeacherPaperRepository:
    return TeacherPaperRepository(sm, stale_after=timedelta(minutes=15))


def _class(sm: sessionmaker[Session], teacher: uuid.UUID) -> uuid.UUID:
    class_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(SchoolClass(id=class_id, teacher_id=teacher, name="4A"))
    return class_id


def _enrol(sm: sessionmaker[Session], teacher: uuid.UUID, student: uuid.UUID) -> None:
    class_id = _class(sm, teacher)
    with sm.begin() as session:
        session.add(ClassEnrollment(class_id=class_id, student_id=student))


def _attempt(sm: sessionmaker[Session], student: uuid.UUID) -> uuid.UUID:
    attempt_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=student,
                subject_code="0625",
                paper_number=4,
                paper_variant=2,
                awarded_marks=30,
                maximum_marks=40,
                percentage=75.0,
                grade="B",
                recorded_at=datetime.now(UTC),
                origin=AttemptOrigin.past_paper,
            )
        )
    return attempt_id


def test_link_class_exam_is_stored(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, t)
    class_id = _class(sm, t)
    repo = _repo(sm)
    repo.link_class_exam(paper, class_id=class_id, exam_key="0580:2024:m")
    row = repo.get(paper)
    assert row is not None
    assert (row.result_class_id, row.result_exam_key) == (class_id, "0580:2024:m")


def test_link_class_exam_refuses_another_teachers_class(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t, other = seed_user(sm, Role.teacher), seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, t)
    repo = _repo(sm)
    with pytest.raises(ResultsLinkError):
        repo.link_class_exam(paper, class_id=_class(sm, other), exam_key="0580:2024:m")
    row = repo.get(paper)
    assert row is not None
    assert (row.result_class_id, row.result_exam_key) == (None, None)


def test_link_student_paper_is_stored(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t, student = seed_user(sm, Role.teacher), seed_user(sm, Role.student)
    paper = seed_teacher_paper(sm, t)
    _enrol(sm, t, student)
    attempt = _attempt(sm, student)
    repo = _repo(sm)
    repo.link_student_paper(paper, student_id=student, attempt_id=attempt)
    row = repo.get(paper)
    assert row is not None
    assert (row.student_id, row.result_attempt_id) == (student, attempt)


def test_link_student_paper_refuses_an_attempt_of_someone_else(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    a, b = seed_user(sm, Role.student), seed_user(sm, Role.student)
    paper = seed_teacher_paper(sm, t)
    _enrol(sm, t, a)
    with pytest.raises(ResultsLinkError):
        _repo(sm).link_student_paper(paper, student_id=a, attempt_id=_attempt(sm, b))


def test_a_new_link_replaces_the_other_shape(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t, student = seed_user(sm, Role.teacher), seed_user(sm, Role.student)
    paper = seed_teacher_paper(sm, t)
    repo = _repo(sm)
    repo.link_class_exam(paper, class_id=_class(sm, t), exam_key="0580:2024:m")
    _enrol(sm, t, student)
    attempt = _attempt(sm, student)
    repo.link_student_paper(paper, student_id=student, attempt_id=attempt)
    row = repo.get(paper)
    assert row is not None
    assert (row.result_class_id, row.result_exam_key) == (None, None)
    assert row.result_attempt_id == attempt


def test_classes_taught_by(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t, other = seed_user(sm, Role.teacher), seed_user(sm, Role.teacher)
    mine, theirs = _class(sm, t), _class(sm, other)
    assert _repo(sm).classes_taught_by(t, {mine, theirs}) == {mine}
    assert _repo(sm).classes_taught_by(t, set()) == set()
