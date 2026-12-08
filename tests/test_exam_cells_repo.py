"""Reads per-question cells and open review items for class exams (L8)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.models import User
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import (
    ConfidenceBand,
    MarkerSource,
    ReviewReason,
    ReviewStatus,
    Role,
    SessionMonth,
)
from lemely.db.models.ops import ReviewQueueItem
from lemely.runtime.config import DatabaseSettings

if TYPE_CHECKING:
    from collections.abc import Iterator


_DENSITY_ANSWER = "\u03c1 = 54 / 20 = 2.7"  # rho, escaped for RUF001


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


def _attempt(sm: sessionmaker[Session]) -> uuid.UUID:
    student = uuid.uuid4()
    attempt_id = uuid.uuid4()
    with sm.begin() as s:
        s.add(
            User(id=student, email=f"{student}@example.com", role=Role.student, display_name="Omar")
        )
        s.flush()
        s.add(
            Attempt(
                id=attempt_id,
                user_id=student,
                subject_code="0580",
                session_month=SessionMonth.may_june,
                session_year=2025,
                paper_number=4,
                paper_variant=2,
                awarded_marks=7,
                maximum_marks=12,
                percentage=58.3,
                grade="C",
                recorded_at=datetime.now(UTC),
            )
        )
    return attempt_id


def _qr(
    sm: sessionmaker[Session],
    attempt_id: uuid.UUID,
    qid: str,
    awarded: int,
    maximum: int,
    *,
    source: MarkerSource = MarkerSource.ai,
    teacher: int | None = None,
    answer: str | None = "2.7",
) -> uuid.UUID:
    row_id = uuid.uuid4()
    with sm.begin() as s:
        s.add(
            QuestionResult(
                id=row_id,
                attempt_id=attempt_id,
                question_id=qid,
                awarded_marks=awarded,
                maximum_marks=maximum,
                confidence_band=ConfidenceBand.high,
                confidence_score=0.9,
                marker_source=source,
                topic="Density and units",
                student_answer=answer,
                teacher_awarded_marks=teacher,
            )
        )
    return row_id


def _review(
    sm: sessionmaker[Session], attempt_id: uuid.UUID, qr_id: uuid.UUID, status: ReviewStatus
) -> uuid.UUID:
    item = uuid.uuid4()
    with sm.begin() as s:
        s.add(
            ReviewQueueItem(
                id=item,
                attempt_id=attempt_id,
                question_result_id=qr_id,
                question_id="8",
                reason=ReviewReason.low_confidence,
                status=status,
            )
        )
    return item


def test_cells_use_teacher_mark_and_blank_flag(sm: sessionmaker[Session]) -> None:
    attempt = _attempt(sm)
    _qr(sm, attempt, "10", 1, 5)
    _qr(sm, attempt, "2", 1, 4, teacher=3)
    _qr(sm, attempt, "3", 0, 3, source=MarkerSource.blank, answer=None)
    cells = ExamCellsRepository(sm).cells_for_attempts([str(attempt)])[str(attempt)]
    assert [(c.question_id, c.awarded, c.maximum) for c in cells] == [
        ("2", 3, 4),
        ("3", None, 3),
        ("10", 1, 5),
    ]
    assert cells[0].topic == "Density and units"


def test_unknown_and_malformed_ids_are_ignored(sm: sessionmaker[Session]) -> None:
    repo = ExamCellsRepository(sm)
    assert repo.cells_for_attempts(["not-a-uuid", str(uuid.uuid4())]) == {}
    assert repo.open_review_counts([]) == {}


def test_open_review_counts_only_open_items(sm: sessionmaker[Session]) -> None:
    attempt = _attempt(sm)
    a = _qr(sm, attempt, "8", 1, 4)
    b = _qr(sm, attempt, "9", 0, 3)
    open_item = _review(sm, attempt, a, ReviewStatus.open)
    _review(sm, attempt, b, ReviewStatus.resolved)
    repo = ExamCellsRepository(sm)
    assert repo.open_review_counts([str(attempt)]) == {str(attempt): 1}
    assert repo.open_review_items([str(attempt)]) == {str(a): str(open_item)}


def test_answers_for_question_and_paper_questions(sm: sessionmaker[Session]) -> None:
    attempt = _attempt(sm)
    qr = _qr(sm, attempt, "8", 1, 4, answer=_DENSITY_ANSWER)
    _qr(sm, attempt, "9", 0, 3, source=MarkerSource.blank, answer=None)
    item = _review(sm, attempt, qr, ReviewStatus.open)
    repo = ExamCellsRepository(sm)
    answers = repo.answers_for_question([str(attempt)], "8")
    row = answers[str(attempt)]
    assert (row.awarded, row.maximum, row.student_answer, row.review_item_id) == (
        1,
        4,
        _DENSITY_ANSWER,
        str(item),
    )
    questions = repo.paper_questions(str(attempt))
    assert [(q.question_id, q.awarded, q.review_item_id) for q in questions] == [
        ("8", 1, str(item)),
        ("9", None, None),
    ]
    assert questions[0].review_reason is None
    assert questions[0].student_answer == _DENSITY_ANSWER
    assert repo.paper_questions("nope") == []
