"""PracticeRunService.summary (L3): the numbers the result screen shows."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models.attempts import Attempt, WeaknessRecord
from lemely.db.models.engagement import XpEvent
from lemely.db.models.enums import AttemptOrigin, XpSource
from lemely.db.practice_run_repo import PracticeRunService
from lemely.db.quiz_marking_repo import QuizMarkingService
from lemely.db.quiz_taking_repo import QuizTakingService
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import SUBJECT, TOPIC, seed_practice_set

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


def test_marked_summary_reports_marks_back_mastery_next_topic_and_xp(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _paper_with_losses(pg_sessionmaker, seeded.student_id, {TOPIC: 3, "2 Waves": 7})
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job.state_id)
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
                dedupe_key=str(seeded.assignment_id),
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
    assert summary.marks_back == 1
