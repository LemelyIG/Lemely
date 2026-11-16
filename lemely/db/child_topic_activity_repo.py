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

from lemely.db.models.enums import QuizKind, QuizStatus, QuizSubmissionStatus
from lemely.db.models.flashcards import Flashcard, FlashcardDeck
from lemely.db.models.orgs import ClassEnrollment
from lemely.db.models.quizzes import Quiz, QuizAssignment, QuizSubmission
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
                    Quiz.included_topics,
                    QuizAssignment.due_at,
                    User.display_name,
                )
                .join(QuizAssignment, QuizAssignment.quiz_id == Quiz.id)
                .join(User, User.id == QuizAssignment.assigned_by)
                .where(
                    Quiz.kind == QuizKind.teacher,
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
        for subject, topics, due_at, teacher_name in assignment_rows:
            for topic in topics or []:
                if isinstance(topic, str):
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
