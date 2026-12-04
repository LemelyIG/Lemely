"""mark_submission reuses the practice run's stored checks (L3)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from lemely.db import practice_run_repo, quiz_marking_repo
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import QuizSubmissionStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.practice_runs import (
    CHECK_STALE_AFTER,
    PracticeCheckStatus,
    PracticeQuestionState,
)
from lemely.db.models.quizzes import QuizAnswer, QuizQuestion
from lemely.db.practice_run_repo import PracticeRunService
from lemely.db.quiz_marking_repo import STUDENT_FLAG_REVIEW_REASON, QuizMarkingService
from lemely.db.quiz_taking_repo import QuizTakingService
from lemely.io import correction_ai
from lemely.runtime.errors import ExternalServiceError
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
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    service.perform_check(job)
    monkeypatch.undo()
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job)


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
    service.perform_check(job)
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
    with pg_sessionmaker() as session:
        queued = session.scalars(
            select(ReviewQueueItem.question_result_id).where(
                ReviewQueueItem.attempt_id == result.attempt_id
            )
        ).all()
    assert queued == [rows[seeded.typed_ref].id]


@pytest.mark.parametrize("field", ["answer_text", "working_text"])
def test_an_answer_edited_after_its_check_is_marked_again(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _check_both(pg_sessionmaker, seeded, monkeypatch)
    # The student's saved answer now differs from the text that was checked.
    with pg_sessionmaker() as session, session.begin():
        for row in session.scalars(select(QuizAnswer)).all():
            if row.answer_text == "9":
                setattr(row, field, "10")

    seen: list[list[str]] = []

    def _spy(**kwargs: Any) -> Any:
        seen.append([q.id for q in kwargs["mark_scheme"].questions])
        return fake_correction(seeded.typed_ref, 0, 3)

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _spy)
    _submit_and_mark(pg_sessionmaker, seeded)
    assert seen == [[seeded.typed_ref]]


def test_a_flagged_blank_question_is_queued(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every flagged question goes to review whatever its marks, a blank included."""
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job)
    service.set_flag(seeded.student_id, seeded.assignment_id, seeded.typed_ref, True)

    def _blank(**_kw: Any) -> Any:
        correction = fake_correction(seeded.typed_ref, 0, 3)
        blank = correction.questions[0].model_copy(update={"marker_source": "blank"})
        return correction.model_copy(update={"questions": [blank]})

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _blank)
    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    with pg_sessionmaker() as session:
        queued = session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.attempt_id == result.attempt_id)
        ).all()
    assert len(queued) == 1


@pytest.mark.parametrize("flagged", [False, True])
def test_reuse_handles_questions_the_marker_skips_at_zero_maximum_marks(
    pg_sessionmaker: sessionmaker[Session], flagged: bool
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        question = session.scalars(
            select(QuizQuestion).where(
                QuizQuestion.quiz_id == seeded.quiz_id,
                QuizQuestion.question_ref == seeded.typed_ref,
            )
        ).one()
        question.total_marks = 0
        question.mark_scheme_points = []
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    job = service.begin_check(
        seeded.student_id, seeded.assignment_id, seeded.mcq_ref, submitted_answer=("A", None)
    )
    service.perform_check(job)
    if flagged:
        service.set_flag(seeded.student_id, seeded.assignment_id, seeded.typed_ref, True)

    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    with pg_sessionmaker() as session:
        question_result = session.scalars(
            select(QuestionResult).where(
                QuestionResult.attempt_id == result.attempt_id,
                QuestionResult.question_id == seeded.typed_ref,
            )
        ).one_or_none()
        if flagged:
            assert question_result is not None
            assert question_result.review_reason == STUDENT_FLAG_REVIEW_REASON
            assert session.scalars(
                select(ReviewQueueItem).where(
                    ReviewQueueItem.question_result_id == question_result.id
                )
            ).one()
        else:
            assert question_result is None


def _spy_marker(seeded: SeededSet, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    seen: list[list[str]] = []

    def _spy(**kwargs: Any) -> Any:
        seen.append([q.id for q in kwargs["mark_scheme"].questions])
        questions = [
            fake_correction(q.id, 1, 3).questions[0] for q in kwargs["mark_scheme"].questions
        ]
        return fake_correction(seeded.typed_ref, 1, 3).model_copy(update={"questions": questions})

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _spy)
    return seen


def test_a_stored_check_that_no_longer_validates_is_marked_fresh(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _check_both(pg_sessionmaker, seeded, monkeypatch)
    with pg_sessionmaker() as session, session.begin():
        for state in session.scalars(select(PracticeQuestionState)).all():
            state.corrected = {}
    seen = _spy_marker(seeded, monkeypatch)
    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    assert len(seen) == 1
    assert sorted(seen[0]) == sorted([seeded.typed_ref, seeded.mcq_ref])


@pytest.mark.parametrize("status", [PracticeCheckStatus.failed, PracticeCheckStatus.checking])
def test_a_failed_or_stale_check_is_marked_fresh(
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    status: PracticeCheckStatus,
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _check_both(pg_sessionmaker, seeded, monkeypatch)
    with pg_sessionmaker() as session, session.begin():
        for state in session.scalars(select(PracticeQuestionState)).all():
            if state.corrected is not None and state.checked_answer_text == "9":
                state.check_status = status
                assert state.check_started_at is not None
                state.check_started_at -= CHECK_STALE_AFTER * 2
    seen = _spy_marker(seeded, monkeypatch)
    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    assert seen == [[seeded.typed_ref]]


def _fresh_marker(
    seeded: SeededSet, monkeypatch: pytest.MonkeyPatch, awarded: int
) -> list[list[str]]:
    """Patch submit-time marking to give the typed question ``awarded``/3; record each call."""
    seen: list[list[str]] = []

    def _fresh(**kwargs: Any) -> Any:
        seen.append([q.id for q in kwargs["mark_scheme"].questions])
        return fake_correction(seeded.typed_ref, awarded, 3)

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _fresh)
    return seen


def _marks(sm: sessionmaker[Session], attempt_id: Any) -> tuple[int, int]:
    with sm() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        return attempt.awarded_marks, attempt.maximum_marks


def test_a_transient_marker_failure_at_check_time_is_marked_fresh_at_submit(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    mcq_checker = PracticeRunService(pg_sessionmaker, gemini_client=None)
    mcq_checker.perform_check(
        mcq_checker.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    )
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    # The precheck's marker call fails; correct_paper turns that into a 0-mark fallback.
    with monkeypatch.context() as failing:
        failing.setattr(
            correction_ai.AICorrector,
            "mark_question",
            MagicMock(side_effect=ExternalServiceError("injected marker transport failure")),
        )
        checker = PracticeRunService(pg_sessionmaker, gemini_client=MagicMock())
        checker.perform_check(
            checker.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
        )
    seen = _fresh_marker(seeded, monkeypatch, awarded=3)
    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    assert seen == [[seeded.typed_ref]]
    assert _marks(pg_sessionmaker, result.attempt_id) == (4, 4)


def test_a_persisted_fallback_check_is_marked_fresh_at_submit(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _check_both(pg_sessionmaker, seeded, monkeypatch)
    # A row an earlier build stored as `checked` from the failure fallback.
    with pg_sessionmaker() as session, session.begin():
        for state in session.scalars(select(PracticeQuestionState)).all():
            if state.checked_answer_text == "9":
                state.awarded_marks = 0
                state.corrected = _fixtures.fallback_corrected(seeded.typed_ref, 3)
    seen = _fresh_marker(seeded, monkeypatch, awarded=3)
    result = _submit_and_mark(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    assert seen == [[seeded.typed_ref]]
    assert _marks(pg_sessionmaker, result.attempt_id) == (4, 4)
