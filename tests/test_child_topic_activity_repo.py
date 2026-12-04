"""Postgres-backed tests for :mod:`lemely.db.child_topic_activity_repo` (lane L11)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from lemely.db.child_topic_activity_repo import (
    ChildTopicActivityReader,
    TopicActivity,
    TopicAssignment,
)
from lemely.db.class_repo import ClassService
from lemely.db.models.enums import (
    QuestionDifficulty,
    QuizKind,
    QuizQuestionStatus,
    QuizStatus,
    QuizSubmissionStatus,
    Role,
)
from lemely.db.models.flashcards import CardSource, DeckOrigin, Flashcard, FlashcardDeck
from lemely.db.models.quizzes import Quiz, QuizAssignment, QuizQuestion, QuizSubmission
from lemely.db.models.study_plan import StudyPlan, StudyPlanActivityType, StudyPlanSession
from tests.test_web_parent import _seed_user, pg_sessionmaker  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)  # a Wednesday
MONDAY = date(2026, 11, 16)


def _plan(
    sm: sessionmaker[Session],
    child: uuid.UUID,
    topic: str,
    *,
    week: date = MONDAY,
    superseded: bool = False,
    subject: str = "0580",
) -> None:
    with sm.begin() as s:
        plan = StudyPlan(
            user_id=child,
            subject_code=subject,
            week_start=week,
            weekly_hours=3.0,
            available=True,
            generated_at=NOW,
            superseded_at=NOW if superseded else None,
        )
        s.add(plan)
        s.flush()
        s.add(
            StudyPlanSession(
                plan_id=plan.id,
                date=week + timedelta(days=2),
                topic=topic,
                activity_type=StudyPlanActivityType.practice,
                duration_minutes=20,
                focus="Practice",
            )
        )


def _deck(sm: sessionmaker[Session], child: uuid.UUID, topic: str, due_offsets: list[int]) -> None:
    with sm.begin() as s:
        deck = FlashcardDeck(
            user_id=child, subject_code="0580", topic=topic, title=topic, origin=DeckOrigin.topic
        )
        s.add(deck)
        s.flush()
        for i, offset in enumerate(due_offsets):
            s.add(
                Flashcard(
                    deck_id=deck.id,
                    front=f"f{i}",
                    back=f"b{i}",
                    position=i,
                    source=CardSource.manual,
                    due_at=NOW + timedelta(days=offset),
                )
            )


def _assign(
    sm: sessionmaker[Session],
    teacher: uuid.UUID,
    topics: list[str],
    *,
    class_id: uuid.UUID | None = None,
    student_id: uuid.UUID | None = None,
    due: datetime | None = None,
    closes: datetime | None = None,
    status: QuizStatus = QuizStatus.assigned,
) -> uuid.UUID:
    with sm.begin() as s:
        quiz = Quiz(
            teacher_id=teacher,
            kind=QuizKind.teacher,
            subject_code="0580",
            title="Set",
            status=status,
            included_topics=["Removed topic"],
        )
        s.add(quiz)
        s.flush()
        for i, topic in enumerate([*topics, "Removed topic"]):
            s.add(
                QuizQuestion(
                    quiz_id=quiz.id,
                    question_ref=f"q{i + 1}",
                    position=i,
                    topic=topic,
                    status=QuizQuestionStatus.removed
                    if i == len(topics)
                    else QuizQuestionStatus.included,
                    difficulty=QuestionDifficulty.standard,
                    question_type="structured",
                    prompt="Question",
                    total_marks=1,
                )
            )
        assignment = QuizAssignment(
            quiz_id=quiz.id,
            class_id=class_id,
            student_id=student_id,
            assigned_by=teacher,
            due_at=due,
            closes_at=closes,
        )
        s.add(assignment)
        s.flush()
        return assignment.id


def test_unknown_activity_reads_as_all_defaults_for_every_key(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    child = _seed_user(pg_sessionmaker, Role.student)
    reader = ChildTopicActivityReader(pg_sessionmaker)
    keys = [("0580", "Vectors"), ("0625", "Waves")]
    assert reader.activity_for(child, keys, now=NOW) == {k: TopicActivity() for k in keys}
    assert reader.activity_for(child, [], now=NOW) == {}


def test_this_weeks_active_plan_marks_the_topic_case_insensitively(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    child = _seed_user(pg_sessionmaker, Role.student)
    _plan(pg_sessionmaker, child, "vectors")
    _plan(pg_sessionmaker, child, "Algebra", week=MONDAY - timedelta(days=7))  # last week
    _plan(pg_sessionmaker, child, "Trigonometry", superseded=True)
    got = ChildTopicActivityReader(pg_sessionmaker).activity_for(
        child, [("0580", "Vectors"), ("0580", "Algebra"), ("0580", "Trigonometry")], now=NOW
    )
    assert got[("0580", "Vectors")].in_plan_this_week is True
    assert got[("0580", "Algebra")].in_plan_this_week is False
    assert got[("0580", "Trigonometry")].in_plan_this_week is False


def test_flashcards_due_counts_only_cards_due_now_in_topic_decks(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    child = _seed_user(pg_sessionmaker, Role.student)
    other = _seed_user(pg_sessionmaker, Role.student)
    _deck(pg_sessionmaker, child, "Algebra", [-1, 0, 3])
    _deck(pg_sessionmaker, other, "Algebra", [-1])
    got = ChildTopicActivityReader(pg_sessionmaker).activity_for(
        child, [("0580", "Algebra")], now=NOW
    )
    assert got[("0580", "Algebra")].flashcards_due == 2


def test_open_class_assignment_names_the_teacher_and_due_date(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher, display_name="Ms Adel")
    child = _seed_user(pg_sessionmaker, Role.student)
    classes = ClassService(pg_sessionmaker)
    cls = classes.create_class(teacher, "Maths 10B", subject_code="0580")
    assert cls.join_code is not None
    classes.join_by_code(child, cls.join_code)
    due = NOW + timedelta(days=2)
    _assign(pg_sessionmaker, teacher, ["Vectors"], class_id=cls.class_id, due=due)
    got = ChildTopicActivityReader(pg_sessionmaker).activity_for(
        child, [("0580", "Vectors"), ("0580", "Removed topic")], now=NOW
    )
    assert got[("0580", "Removed topic")].assignment is None
    assert got[("0580", "Vectors")].assignment == TopicAssignment(
        teacher_name="Ms Adel", due_at=due
    )


def test_submitted_closed_draft_and_other_childs_assignments_are_ignored(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher, display_name="Ms Adel")
    child = _seed_user(pg_sessionmaker, Role.student)
    stranger = _seed_user(pg_sessionmaker, Role.student)
    done = _assign(pg_sessionmaker, teacher, ["Vectors"], student_id=child)
    with pg_sessionmaker.begin() as s:
        s.add(
            QuizSubmission(
                assignment_id=done, student_id=child, status=QuizSubmissionStatus.submitted
            )
        )
    _assign(pg_sessionmaker, teacher, ["Algebra"], student_id=child, closes=NOW - timedelta(days=1))
    _assign(pg_sessionmaker, teacher, ["Moments"], student_id=child, status=QuizStatus.draft)
    _assign(pg_sessionmaker, teacher, ["Waves"], student_id=stranger)
    got = ChildTopicActivityReader(pg_sessionmaker).activity_for(
        child,
        [("0580", "Vectors"), ("0580", "Algebra"), ("0580", "Moments"), ("0580", "Waves")],
        now=NOW,
    )
    assert all(a.assignment is None for a in got.values())


def test_teacher_without_display_name_reads_as_none_never_an_email(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    child = _seed_user(pg_sessionmaker, Role.student)
    _assign(pg_sessionmaker, teacher, ["Vectors"], student_id=child)
    got = ChildTopicActivityReader(pg_sessionmaker).activity_for(
        child, [("0580", "Vectors")], now=NOW
    )
    assignment = got[("0580", "Vectors")].assignment
    assert assignment is not None
    assert assignment.teacher_name is None
