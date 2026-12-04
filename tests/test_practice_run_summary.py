"""PracticeRunService.summary (L3): the numbers the result screen shows."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models.attempts import Attempt, QuestionResult, WeaknessRecord
from lemely.db.models.engagement import XpEvent
from lemely.db.models.enums import (
    AttemptOrigin,
    ConfidenceBand,
    MarkerSource,
    QuizKind,
    XpSource,
)
from lemely.db.models.quizzes import Quiz, QuizQuestion
from lemely.db.practice_run_repo import (
    PracticeRunNotFoundError,
    PracticeRunOwnershipError,
    PracticeRunService,
    PracticeSummaryRow,
)
from lemely.db.quiz_marking_repo import QuizMarkingService
from lemely.db.quiz_taking_repo import QuizTakingService
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import SUBJECT, TOPIC, SeededSet, seed_practice_set, seed_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

# Re-exported by attribute: a plain import makes every `pg_sessionmaker`
# parameter an F811 redefinition (same convention as test_practice_run_repo).
pg_sessionmaker = _fixtures.pg_sessionmaker


def _no_call_gemini() -> MagicMock:
    """Satisfies the marker's "a client is required" check for a paper with a blank typed answer."""
    return MagicMock()


def _paper_with_losses(
    sm: sessionmaker[Session], student: uuid.UUID, losses: dict[str, int]
) -> uuid.UUID:
    attempt_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=student,
                subject_code=SUBJECT,
                awarded_marks=40,
                maximum_marks=80,
                percentage=50.0,
                recorded_at=datetime(2026, 11, 1, tzinfo=UTC),
                origin=AttemptOrigin.past_paper,
            )
        )
        for topic, lost in losses.items():
            session.add(
                WeaknessRecord(
                    user_id=student,
                    attempt_id=attempt_id,
                    topic=topic,
                    lost_marks=lost,
                    maximum_marks=lost + 2,
                    accuracy=2 / (lost + 2),
                    question_ids=[],
                )
            )
    return attempt_id


def test_unmarked_summary_carries_no_scores(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker)).get_take(
        seeded.student_id, seeded.assignment_id
    )
    summary = PracticeRunService(pg_sessionmaker, gemini_client=None).summary(
        seeded.student_id, seeded.assignment_id
    )
    assert summary.marked is False
    assert summary.awarded_marks is None and summary.marks_back is None
    assert summary.question_count == 2


@pytest.mark.parametrize("legacy_xp_key", [False, True])
def test_marked_summary_reports_marks_back_mastery_next_topic_and_xp(
    pg_sessionmaker: sessionmaker[Session],
    legacy_xp_key: bool,
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _paper_with_losses(pg_sessionmaker, seeded.student_id, {TOPIC: 3, "2 Waves": 7})
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job)
    submitted = taking.submit(seeded.student_id, seeded.assignment_id)
    QuizMarkingService(
        pg_sessionmaker,
        AttemptRepository(pg_sessionmaker),
        gemini_client=_no_call_gemini(),  # type: ignore[arg-type]
    ).mark_submission(submitted.submission_id)
    with pg_sessionmaker.begin() as session:
        session.add(
            XpEvent(
                user_id=seeded.student_id,
                source=XpSource.quiz_completed,
                amount=30,
                awarded_on=date(2026, 11, 15),
                subject_code=SUBJECT,
                dedupe_key=(
                    str(seeded.assignment_id).upper()
                    if legacy_xp_key
                    else str(seeded.assignment_id)
                ),
                event_metadata={},
            )
        )

    summary = service.summary(seeded.student_id, seeded.assignment_id)

    assert summary.marked is True
    assert (summary.awarded_marks, summary.maximum_marks) == (1, 4)
    assert summary.marks_to_win == 3
    assert summary.marks_back == 1
    assert summary.best_combo == 1
    assert summary.xp_awarded == 30
    assert summary.focus_topic == TOPIC
    assert summary.next_topic is not None
    assert (summary.next_topic.topic, summary.next_topic.marks_lost) == ("2 Waves", 7)
    assert summary.mastery is not None
    assert summary.mastery.topic == TOPIC
    assert summary.mastery.after == 0.25  # 1 of 4 on this topic, the only results so far
    assert summary.mastery.before is None


def test_marks_back_is_capped_at_the_target(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _paper_with_losses(pg_sessionmaker, seeded.student_id, {TOPIC: 1})
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    with pg_sessionmaker.begin() as session:
        typed = session.scalars(
            sa.select(QuizQuestion).where(
                QuizQuestion.quiz_id == seeded.quiz_id,
                QuizQuestion.question_ref == seeded.typed_ref,
            )
        ).one()
        typed.question_type = "mcq"
        typed.mcq_answer = "B"
        typed.mcq_options = ["A", "B", "C", "D"]
        typed.total_marks = 1
        typed.mark_scheme_points = []
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="B")
    submitted = taking.submit(seeded.student_id, seeded.assignment_id)
    QuizMarkingService(
        pg_sessionmaker,
        AttemptRepository(pg_sessionmaker),
        gemini_client=_no_call_gemini(),  # type: ignore[arg-type]
    ).mark_submission(submitted.submission_id)
    summary = PracticeRunService(pg_sessionmaker, gemini_client=None).summary(
        seeded.student_id, seeded.assignment_id
    )
    assert summary.marks_to_win == 1
    assert summary.awarded_marks == 2 > summary.marks_to_win
    assert summary.marks_back == 1


def _mark_mcq_only(sm: sessionmaker[Session], seeded: SeededSet) -> None:
    taking = QuizTakingService(sm, ClassService(sm))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    submitted = taking.submit(seeded.student_id, seeded.assignment_id)
    QuizMarkingService(
        sm,
        AttemptRepository(sm),
        gemini_client=_no_call_gemini(),  # type: ignore[arg-type]
    ).mark_submission(submitted.submission_id)


def _summary(sm: sessionmaker[Session], seeded: SeededSet) -> PracticeSummaryRow:
    return PracticeRunService(sm, gemini_client=None).summary(
        seeded.student_id, seeded.assignment_id
    )


def test_unmarked_summary_skips_history_and_reports_zero_xp(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _paper_with_losses(pg_sessionmaker, seeded.student_id, {TOPIC: 3, "2 Waves": 7})
    QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker)).get_take(
        seeded.student_id, seeded.assignment_id
    )
    summary = _summary(pg_sessionmaker, seeded)
    assert summary.marked is False
    assert (summary.marks_to_win, summary.next_topic, summary.mastery) == (None, None, None)
    assert summary.xp_awarded == 0
    assert summary.focus_topic == TOPIC
    assert summary.included_topics == (TOPIC,)


def test_summary_is_scoped_to_the_owner_and_to_practice_sets(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    # tests/test_practice_run_repo.py covers run() ownership only, not summary().
    seeded = seed_practice_set(pg_sessionmaker)
    stranger = seed_user(pg_sessionmaker)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    with pytest.raises(PracticeRunOwnershipError):
        service.summary(stranger, seeded.assignment_id)
    with pytest.raises(PracticeRunNotFoundError):
        service.summary(seeded.student_id, uuid.uuid4())
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(Quiz).where(Quiz.id == seeded.quiz_id).values(kind=QuizKind.study_plan)
        )
    with pytest.raises(PracticeRunNotFoundError):
        service.summary(seeded.student_id, seeded.assignment_id)


def test_mastery_before_is_the_history_without_this_attempt(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    prior = _paper_with_losses(pg_sessionmaker, seeded.student_id, {TOPIC: 1})
    with pg_sessionmaker.begin() as session:
        session.add(
            QuestionResult(
                attempt_id=prior,
                question_id="prior-q1",
                awarded_marks=3,
                maximum_marks=4,
                confidence_band=ConfidenceBand.high,
                confidence_score=1.0,
                marker_source=MarkerSource.deterministic,
                topic=TOPIC,
            )
        )
    _mark_mcq_only(pg_sessionmaker, seeded)

    summary = _summary(pg_sessionmaker, seeded)

    assert summary.mastery is not None
    assert summary.mastery.before == 0.75  # 3 of 4 on the prior paper alone
    assert summary.mastery.after == 0.5  # (3 + 1) of (4 + 4) with this attempt


def test_next_topic_is_none_when_no_other_topic_lost_marks(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _paper_with_losses(pg_sessionmaker, seeded.student_id, {TOPIC: 4})  # only this set's topic
    _mark_mcq_only(pg_sessionmaker, seeded)
    assert _summary(pg_sessionmaker, seeded).next_topic is None


def test_next_topic_tie_goes_to_the_alphabetically_first(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _paper_with_losses(pg_sessionmaker, seeded.student_id, {"3 Heat": 5, "2 Waves": 5, TOPIC: 9})
    _mark_mcq_only(pg_sessionmaker, seeded)
    next_topic = _summary(pg_sessionmaker, seeded).next_topic
    assert next_topic is not None
    assert (next_topic.topic, next_topic.marks_lost) == ("2 Waves", 5)


def test_zero_maximum_marks_gives_no_mastery_and_no_target(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)  # no paper lost marks: no marks to win
    _mark_mcq_only(pg_sessionmaker, seeded)
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(QuestionResult).values(
                awarded_marks=0, maximum_marks=0, teacher_awarded_marks=None
            )
        )
    summary = _summary(pg_sessionmaker, seeded)
    assert summary.marked is True
    assert summary.mastery is None
    assert summary.marks_to_win is None
    assert summary.marks_back is None
