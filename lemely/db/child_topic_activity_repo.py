"""What a child is doing about each costly topic (lane L11, "What they are doing").

Read-only, keyed by a child id the caller has already authorised through the
parent link (:func:`lemely.web.routers.parent._authorized_child`). Three
signals, one query each:

* **In this week's plan:** a session on the topic in the child's active
  (``superseded_at IS NULL``) study plan for the current ISO week.
* **Flashcards due:** cards due now in the child's decks whose ``topic``
  matches.
* **Assigned:** an open teacher quiz (``kind = teacher``, ``status =
  assigned``, not closed) that targets the child directly or one of the
  child's classes, includes the topic, and has no submitted or marked
  submission from the child. The earliest due date wins.

Topic matching is case-insensitive (study-plan and deck topics are typed by
different code paths). The teacher's name is ``users.display_name`` only, never
the email fallback ``ClassService.display_name_for`` uses, so a teacher's
address never reaches a parent.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, or_, select

from lemely.core.parent_topics import PRACTICE_WINDOW, PracticeTally
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import (
    AttemptOrigin,
    QuizKind,
    QuizQuestionStatus,
    QuizStatus,
    QuizSubmissionStatus,
)
from lemely.db.models.flashcards import Flashcard, FlashcardDeck
from lemely.db.models.orgs import ClassEnrollment
from lemely.db.models.quizzes import Quiz, QuizAssignment, QuizQuestion, QuizSubmission
from lemely.db.models.study_plan import StudyPlan, StudyPlanSession
from lemely.db.models.users import User

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session, sessionmaker

TopicKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class TopicAssignment:
    teacher_name: str | None
    due_at: datetime | None


@dataclass(frozen=True, slots=True)
class TopicActivity:
    in_plan_this_week: bool = False
    flashcards_due: int = 0
    assignment: TopicAssignment | None = None


def _fold(key: TopicKey) -> TopicKey:
    return (key[0], key[1].casefold())


class ChildTopicActivityReader:
    """Reads plan, flashcard and assignment activity for one child."""

    def __init__(self, sessionmaker: sessionmaker[Session]) -> None:
        self._sessionmaker = sessionmaker

    def practice_evidence_for(
        self, child_id: str, *, now: datetime, subject_code: str | None = None
    ) -> dict[str, dict[str, PracticeTally]]:
        """Aggregate complete question marks by child attempt and topic."""
        stmt = (
            select(QuestionResult)
            .join(Attempt, Attempt.id == QuestionResult.attempt_id)
            .where(
                Attempt.user_id == uuid.UUID(child_id),
                Attempt.origin != AttemptOrigin.past_paper,
                Attempt.recorded_at.between(now - PRACTICE_WINDOW, now),
            )
        )
        if subject_code is not None:
            stmt = stmt.where(Attempt.subject_code == subject_code)
        evidence: dict[str, dict[str, PracticeTally]] = {}
        with self._sessionmaker() as session:
            for result in session.scalars(stmt):
                topics = evidence.setdefault(str(result.attempt_id), {})
                if result.topic is None:
                    continue
                prior = topics.get(result.topic, PracticeTally())
                topics[result.topic] = PracticeTally(
                    count=1,
                    awarded_marks=prior.awarded_marks + result.effective_marks,
                    maximum_marks=prior.maximum_marks + result.maximum_marks,
                )
        return evidence

    def activity_for(
        self, child_id: uuid.UUID | str, keys: Iterable[TopicKey], *, now: datetime
    ) -> dict[TopicKey, TopicActivity]:
        wanted = list(dict.fromkeys(keys))
        if not wanted:
            return {}
        child = child_id if isinstance(child_id, uuid.UUID) else uuid.UUID(str(child_id))
        subjects = sorted({subject for subject, _ in wanted})
        week_start = now.date() - timedelta(days=now.weekday())

        with self._sessionmaker() as session:
            plan_rows = session.execute(
                select(StudyPlan.subject_code, StudyPlanSession.topic)
                .join(StudyPlanSession, StudyPlanSession.plan_id == StudyPlan.id)
                .where(
                    StudyPlan.user_id == child,
                    StudyPlan.week_start == week_start,
                    StudyPlan.superseded_at.is_(None),
                    StudyPlan.subject_code.in_(subjects),
                )
            ).all()
            card_rows = session.execute(
                select(FlashcardDeck.subject_code, FlashcardDeck.topic, func.count(Flashcard.id))
                .join(Flashcard, Flashcard.deck_id == FlashcardDeck.id)
                .where(
                    FlashcardDeck.user_id == child,
                    FlashcardDeck.subject_code.in_(subjects),
                    FlashcardDeck.topic.is_not(None),
                    Flashcard.due_at <= now,
                )
                .group_by(FlashcardDeck.subject_code, FlashcardDeck.topic)
            ).all()
            class_ids = select(ClassEnrollment.class_id).where(ClassEnrollment.student_id == child)
            finished = select(QuizSubmission.assignment_id).where(
                QuizSubmission.student_id == child,
                QuizSubmission.status.in_(
                    [QuizSubmissionStatus.submitted, QuizSubmissionStatus.marked]
                ),
            )
            assignment_rows = session.execute(
                select(
                    Quiz.subject_code,
                    QuizQuestion.topic,
                    QuizAssignment.due_at,
                    User.display_name,
                )
                .join(QuizAssignment, QuizAssignment.quiz_id == Quiz.id)
                .join(QuizQuestion, QuizQuestion.quiz_id == Quiz.id)
                .join(User, User.id == QuizAssignment.assigned_by)
                .where(
                    Quiz.kind == QuizKind.teacher,
                    QuizQuestion.status == QuizQuestionStatus.included,
                    Quiz.status == QuizStatus.assigned,
                    Quiz.subject_code.in_(subjects),
                    or_(QuizAssignment.student_id == child, QuizAssignment.class_id.in_(class_ids)),
                    or_(QuizAssignment.closes_at.is_(None), QuizAssignment.closes_at > now),
                    QuizAssignment.id.not_in(finished),
                )
                .order_by(QuizAssignment.due_at.asc().nulls_last())
            ).all()

        in_plan = {_fold((subject, topic)) for subject, topic in plan_rows}
        due_cards: dict[TopicKey, int] = {}
        for subject, topic, count in card_rows:
            key = _fold((subject, topic))
            due_cards[key] = due_cards.get(key, 0) + int(count)
        assigned: dict[TopicKey, TopicAssignment] = {}
        for subject, topic, due_at, teacher_name in assignment_rows:
            if topic is not None:
                assigned.setdefault(
                    _fold((subject, topic)),
                    TopicAssignment(teacher_name=teacher_name, due_at=due_at),
                )

        return {
            key: TopicActivity(
                in_plan_this_week=_fold(key) in in_plan,
                flashcards_due=due_cards.get(_fold(key), 0),
                assignment=assigned.get(_fold(key)),
            )
            for key in wanted
        }


__all__ = ["ChildTopicActivityReader", "TopicActivity", "TopicAssignment", "TopicKey"]
