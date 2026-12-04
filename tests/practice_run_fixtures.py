"""Shared seeding for the L3 practice-run tests.

A throwaway Postgres database per test (skipped when Postgres is unreachable,
like every repo test here), a student, and a two-question practice set built
through the real ``PracticeService.create``: one MCQ worth 1 mark, and one
calculation question worth 3 marks with three scheme points.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.schemas import (
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    PointVerdict,
)
from lemely.db.base import Base
from lemely.db.models import User, import_all_models
from lemely.db.models.enums import DifficultySource, QuestionSource, Role
from lemely.db.models.quizzes import QuizQuestion
from lemely.db.practice_repo import PracticeRequest, PracticeService
from lemely.db.question_bank_repo import NewBankQuestion, QuestionBankService
from lemely.runtime.config import DatabaseSettings

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

import_all_models()

SUBJECT = "0625"
TOPIC = "1 Motion"
TYPED_POINTS = ["2a - b = (7, 6)", "Method for magnitude", "9.22 (3 s.f.)"]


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
    try:
        Base.metadata.create_all(engine)
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


def seed_user(sm: sessionmaker[Session], role: Role = Role.student) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=role))
    return uid


def _seed_bank(sm: sessionmaker[Session]) -> None:
    service = QuestionBankService(sm)
    service.add_questions(
        [
            NewBankQuestion(
                subject_code=SUBJECT,
                source=QuestionSource.past_paper,
                difficulty="standard",
                difficulty_source=DifficultySource.inferred_from_marks,
                question_type="mcq",
                prompt="Which vector is parallel to (2, -3)?",
                total_marks=1,
                topic=TOPIC,
                source_question_id="0625_s23_qp_41#1",
                mcq_options=["A", "B", "C", "D"],
                mcq_answer="A",
            ),
            NewBankQuestion(
                subject_code=SUBJECT,
                source=QuestionSource.past_paper,
                difficulty="standard",
                difficulty_source=DifficultySource.inferred_from_marks,
                question_type="calculation",
                prompt="Find 2a - b and its magnitude.",
                total_marks=3,
                topic=TOPIC,
                source_question_id="0625_s23_qp_41#2",
                mark_scheme_points=list(TYPED_POINTS),
            ),
        ]
    )
    service.link_past_paper_rows()


@dataclass(frozen=True, slots=True)
class SeededSet:
    student_id: uuid.UUID
    assignment_id: uuid.UUID
    quiz_id: uuid.UUID
    mcq_ref: str
    typed_ref: str


def seed_practice_set(sm: sessionmaker[Session]) -> SeededSet:
    _seed_bank(sm)
    student = seed_user(sm)
    created = PracticeService(sm).create(
        student,
        PracticeRequest(
            subject_code=SUBJECT,
            count=2,
            topics=(TOPIC,),
            weak_topics_only=False,
            difficulty_bands=(),
            source=None,
        ),
    )
    with sm() as session:
        rows = session.scalars(
            select(QuizQuestion).where(QuizQuestion.quiz_id == created.quiz_id)
        ).all()
    types = {q.question_type: q.question_ref for q in rows}
    assert "mcq" in types and "calculation" in types, f"seed produced {types}"
    return SeededSet(
        student_id=student,
        assignment_id=created.assignment_id,
        quiz_id=created.quiz_id,
        mcq_ref=types["mcq"],
        typed_ref=types["calculation"],
    )


def fallback_corrected(question_id: str, maximum: int) -> dict[str, object]:
    """The stored JSON of the marker's failure fallback: 0 marks, nothing was scored."""
    return CorrectedQuestion(
        question_id=question_id,
        awarded_marks=0,
        maximum_marks=maximum,
        confidence=ConfidenceBand.LOW,
        confidence_score=0.0,
        needs_teacher_review=True,
        review_reason="AI marking failed: injected marker transport failure",
        marker_source="missing",
    ).model_dump(mode="json")


def fake_correction(
    question_id: str,
    awarded: int,
    maximum: int,
    *,
    verdicts: Sequence[tuple[str, str]] = (),
    needs_review: bool = False,
) -> CorrectionResult:
    """A marker result for one typed question, without a model call."""
    return CorrectionResult(
        metadata=ExamMetadata(
            subject_code=SUBJECT, paper_number=1, paper_variant=1, session_month="Specimen"
        ),
        questions=[
            CorrectedQuestion(
                question_id=question_id,
                awarded_marks=awarded,
                maximum_marks=maximum,
                confidence=ConfidenceBand.HIGH,
                confidence_score=0.92,
                needs_teacher_review=needs_review,
                marker_source="ai",
                point_verdicts=[PointVerdict(point_id=p, verdict=v) for p, v in verdicts],  # type: ignore[arg-type]
            )
        ],
    )
