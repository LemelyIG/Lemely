# ruff: noqa: F811
"""Retired subjects get no new AI generation: quiz, flashcards, study plan, placement (A4)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from lemely.db.catalogue_repo import InactiveSubjectError
from lemely.db.flashcard_repo import FlashcardService, FlashcardValidationError
from lemely.db.models import Subject, User
from lemely.db.models.enums import Role
from lemely.db.models.flashcards import DeckOrigin
from lemely.db.placement_repo import PlacementService
from lemely.db.quiz_repo import QuizService, QuizValidationError
from lemely.db.study_plan_repo import StudyPlanService
from tests.test_inactive_subject_upload import _seed_subject, _user
from tests.test_student_correct import pg_sessionmaker  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def test_placement_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    with pytest.raises(InactiveSubjectError):
        PlacementService(pg_sessionmaker).create(_user(pg_sessionmaker), "0606")


def test_study_plan_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    with pytest.raises(InactiveSubjectError):
        StudyPlanService(pg_sessionmaker).generate(_user(pg_sessionmaker), "0606")


def test_flashcards_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    service = FlashcardService(pg_sessionmaker, generator=MagicMock())
    with pytest.raises(FlashcardValidationError, match="no longer offered"):
        service.start_generation(
            _user(pg_sessionmaker),
            subject_code="0606",
            origin=DeckOrigin.topic,
            count=5,
            topic="1.1",
        )


def test_quiz_generation_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606")
    import uuid

    teacher = uuid.uuid4()
    with pg_sessionmaker.begin() as session:
        session.add(User(id=teacher, email=f"{teacher}@example.com", role=Role.teacher))
    service = QuizService(pg_sessionmaker, MagicMock(), MagicMock())
    quiz = service.create_quiz(teacher, "0606", "Quiz")
    with pg_sessionmaker.begin() as session:
        session.execute(sa.update(Subject).where(Subject.code == "0606").values(active=False))
    with pytest.raises(QuizValidationError, match="no longer offered"):
        service.generate_questions(teacher, quiz.quiz_id)


def test_quiz_submission_refused_before_state_or_hold(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    from lemely.db.models.enums import QuizSubmissionStatus
    from lemely.db.models.quizzes import QuizSubmission
    from lemely.db.quiz_taking_repo import QuizTakingService, QuizTakingValidationError
    from tests.usage_helpers import quiz_with_assignment

    _seed_subject(pg_sessionmaker, "0606", active=False)
    assigned = quiz_with_assignment(pg_sessionmaker, subject="0606", included=2)
    service = QuizTakingService(pg_sessionmaker, MagicMock())
    service.get_take(assigned.owner, assigned.assignment_id)
    hold = MagicMock()

    with pytest.raises(QuizTakingValidationError, match="no longer offered"):
        service.submit(assigned.owner, assigned.assignment_id, before_commit=hold)

    hold.assert_not_called()
    with pg_sessionmaker() as session:
        status = session.scalars(sa.select(QuizSubmission.status)).one()
    assert status is QuizSubmissionStatus.in_progress
    assert service.get_take(assigned.owner, assigned.assignment_id).questions
