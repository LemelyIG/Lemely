"""Seed one persisted correction attempt straight through ``AttemptRepository``.

Shared by ``test_student_self_review_web.py`` and ``test_web_parent.py``, which
both need a real attempt with one question row ("1a", 3 marks, low
confidence) in a throwaway database, without going through the marking path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    GradePrediction,
    WeaknessReport,
)
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models.attempts import QuestionResult
from tests.conftest import _scheme

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def low_confidence_report() -> AccuracyReport:
    """One question ("1a", 3 marks, p1 matched) at confidence 0.55 — low."""
    question = CorrectedQuestion(
        question_id="1a",
        awarded_marks=1,
        maximum_marks=3,
        confidence=ConfidenceBand.LOW,
        confidence_score=0.55,
        needs_teacher_review=True,
        student_answer="F = ma so F = 12",
        marker_source="ai",
        feedback="Answer not given to 3 s.f.",
        matched_point_ids=["p1"],
        # Seeded so the route's pass-through of these two is provable: with
        # both null, an assertion on them holds under any implementation that
        # drops the field.
        review_reason="low confidence",
        topic="Forces",
    )
    correction = CorrectionResult(
        metadata=ExamMetadata(
            subject_code="0580",
            session_month="May/June",
            session_year=2024,
            paper_number=2,
            paper_variant=1,
        ),
        questions=[question],
    )
    return AccuracyReport(
        correction=correction,
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=GradePrediction(
            awarded_marks=1,
            maximum_marks=3,
            percentage=33.33,
            grade="E",
            confidence=ConfidenceBand.LOW,
        ),
    )


def seed_attempt(
    sm: sessionmaker[Session], student_id: str, *, with_scheme: bool = True
) -> tuple[str, str]:
    """Persist :func:`low_confidence_report` for ``student_id``; return ``(attempt_id, qr_id)``."""
    attempt_id = AttemptRepository(sm).persist_correction(
        user_id=student_id,
        report=low_confidence_report(),
        mark_scheme=_scheme() if with_scheme else None,
    )
    with sm() as session:
        qr_id = session.scalars(
            select(QuestionResult.id).where(QuestionResult.attempt_id == attempt_id)
        ).one()
    return str(attempt_id), str(qr_id)
