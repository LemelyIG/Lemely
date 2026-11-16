"""mark_submission reuses the practice run's stored checks (L3)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from lemely.db import practice_run_repo, quiz_marking_repo
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import QuizSubmissionStatus
from lemely.db.models.quizzes import QuizAnswer
from lemely.db.practice_run_repo import PracticeRunService
from lemely.db.quiz_marking_repo import STUDENT_FLAG_REVIEW_REASON, QuizMarkingService
from lemely.db.quiz_taking_repo import QuizTakingService
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import fake_correction, seed_practice_set

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from tests.practice_run_fixtures import SeededSet

# Re-exported by attribute: a plain import makes every `pg_sessionmaker`
# parameter an F811 redefinition (same convention as test_practice_run_repo).
pg_sessionmaker = _fixtures.pg_sessionmaker


def _check_both(
    sm: sessionmaker[Session], seeded: SeededSet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        practice_run_repo,
        "correct_paper",
        lambda **_kw: fake_correction(seeded.typed_ref, 2, 3),
    )
    taking = QuizTakingService(sm, ClassService(sm))
    service = PracticeRunService(sm, gemini_client=None)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    # The MCQ check runs the real deterministic path; un-patch for it.
    for ref in (seeded.typed_ref,):
        job = service.begin_check(seeded.student_id, seeded.assignment_id, ref)
        service.perform_check(job.state_id)
    monkeypatch.undo()
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job.state_id)


def _submit_and_mark(sm: sessionmaker[Session], seeded: SeededSet) -> Any:
    taking = QuizTakingService(sm, ClassService(sm))
    submitted = taking.submit(seeded.student_id, seeded.assignment_id)
    marking = QuizMarkingService(sm, AttemptRepository(sm), gemini_client=None)  # type: ignore[arg-type]
    return marking.mark_submission(submitted.submission_id)


def test_every_question_checked_means_no_marker_call_at_submit(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _check_both(pg_sessionmaker, seeded, monkeypatch)

    def _must_not_run(**_kwargs: Any) -> Any:
        raise AssertionError("correct_paper must not run for checked answers")

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _must_not_run)
    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, result.attempt_id)
        assert attempt is not None
        assert (attempt.awarded_marks, attempt.maximum_marks) == (3, 4)


def test_only_unchecked_questions_reach_the_marker(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job.state_id)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")

    seen: list[list[str]] = []

    def _spy(**kwargs: Any) -> Any:
        seen.append([q.id for q in kwargs["mark_scheme"].questions])
        return fake_correction(seeded.typed_ref, 1, 3)

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _spy)
    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert seen == [[seeded.typed_ref]]
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, result.attempt_id)
        assert attempt is not None and attempt.awarded_marks == 2


def test_a_flagged_question_goes_to_review(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _check_both(pg_sessionmaker, seeded, monkeypatch)
    PracticeRunService(pg_sessionmaker, gemini_client=None).set_flag(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, True
    )
    result = _submit_and_mark(pg_sessionmaker, seeded)

    with pg_sessionmaker() as session:
        rows = {
            r.question_id: r
            for r in session.scalars(
                select(QuestionResult).where(QuestionResult.attempt_id == result.attempt_id)
            ).all()
        }
    assert rows[seeded.typed_ref].needs_teacher_review is True
    assert rows[seeded.typed_ref].review_reason == STUDENT_FLAG_REVIEW_REASON
    assert rows[seeded.mcq_ref].needs_teacher_review is False


def test_an_answer_edited_after_its_check_is_marked_again(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _check_both(pg_sessionmaker, seeded, monkeypatch)
    # The student's saved answer now differs from the text that was checked.
    with pg_sessionmaker() as session, session.begin():
        for row in session.scalars(select(QuizAnswer)).all():
            if row.answer_text == "9":
                row.answer_text = "10"

    seen: list[list[str]] = []

    def _spy(**kwargs: Any) -> Any:
        seen.append([q.id for q in kwargs["mark_scheme"].questions])
        return fake_correction(seeded.typed_ref, 0, 3)

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _spy)
    _submit_and_mark(pg_sessionmaker, seeded)
    assert seen == [[seeded.typed_ref]]
