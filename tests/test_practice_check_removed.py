"""The practice run has no per-question check: one submit marks every question (owner, 2026-12-06).

The run is submitted and marked once at the end, billed by the existing
``mark_quiz`` hold. These tests pin both halves: the check routes are gone,
and a stored check row (left behind by an earlier build) is never reused.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from lemely.db import quiz_marking_repo
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import QuizSubmissionStatus, Role
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.practice_runs import PracticeCheckStatus, PracticeQuestionState
from lemely.db.models.quizzes import QuizQuestion, QuizSubmission
from lemely.db.quiz_marking_repo import STUDENT_FLAG_REVIEW_REASON, QuizMarkingService
from lemely.db.quiz_taking_repo import QuizTakingService
from lemely.web import create_app
from lemely.web.deps import AuthContext, get_auth_context, get_practice_run_service
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import fake_correction, seed_practice_set

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.schemas import CorrectionResult
    from tests.practice_run_fixtures import SeededSet

# Re-exported by attribute: a plain import makes every `pg_sessionmaker`
# parameter an F811 redefinition (same convention as test_practice_run_repo).
pg_sessionmaker = _fixtures.pg_sessionmaker


class _NoService:
    """A run service no check route may touch: any use is a failure."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the check route reached the service: {name}")


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(uuid.uuid4()), role=Role.student.value
    )
    app.dependency_overrides[get_practice_run_service] = _NoService
    # A route that still exists answers 500 here (the stub raises) instead of crashing the test.
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_the_check_route_is_gone(client: TestClient, method: str) -> None:
    url = f"/api/student/practice/{uuid.uuid4()}/questions/q1/check"
    res = client.request(method, url, json={"answerText": "A"} if method == "POST" else None)
    assert res.status_code in {404, 405}, res.text


def test_the_published_api_has_no_practice_check_path() -> None:
    paths = create_app().openapi()["paths"]
    assert [p for p in paths if "/practice/" in p and p.rstrip("/").endswith("/check")] == []
    # The paths this run still serves, so the filter above cannot pass on an empty table.
    assert "/api/student/practice/{assignment_id}/run" in paths


def _store_a_check(
    sm: sessionmaker[Session], seeded: SeededSet, ref: str, answer: str, *, flagged: bool = False
) -> None:
    """Leave a ``checked`` row of the kind an earlier build stored."""
    corrected = fake_correction(ref, 3 if ref == seeded.typed_ref else 1, 3).questions[0]
    with sm() as session, session.begin():
        submission = session.scalars(select(QuizSubmission)).one()
        question = session.scalars(
            select(QuizQuestion).where(
                QuizQuestion.quiz_id == seeded.quiz_id, QuizQuestion.question_ref == ref
            )
        ).one()
        session.add(
            PracticeQuestionState(
                submission_id=submission.id,
                quiz_question_id=question.id,
                flagged=flagged,
                check_status=PracticeCheckStatus.checked,
                checked_answer_text=answer,
                awarded_marks=corrected.awarded_marks,
                corrected=corrected.model_dump(mode="json"),
            )
        )


def _marker(
    monkeypatch: pytest.MonkeyPatch, seeded: SeededSet, awarded: dict[str, int]
) -> list[list[str]]:
    """Patch submit-time marking: record each call's question ids, return ``awarded`` marks."""
    seen: list[list[str]] = []

    def _spy(**kwargs: Any) -> CorrectionResult:
        ids = [q.id for q in kwargs["mark_scheme"].questions]
        seen.append(ids)
        # Like the real marker, return nothing for a question it skips (zero marks).
        questions = [
            fake_correction(i, awarded[i], 1 if i == seeded.mcq_ref else 3).questions[0]
            for i in ids
            if i in awarded
        ]
        return fake_correction(seeded.typed_ref, 0, 3).model_copy(update={"questions": questions})

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _spy)
    return seen


def _mark(sm: sessionmaker[Session], submission_id: uuid.UUID) -> Any:
    """Mark a submission; the marker itself is patched, so no model client is needed."""
    marking = QuizMarkingService(sm, AttemptRepository(sm), gemini_client=None)  # type: ignore[arg-type]
    return marking.mark_submission(submission_id)


def _answer_and_submit(sm: sessionmaker[Session], seeded: SeededSet) -> Any:
    taking = QuizTakingService(sm, ClassService(sm))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    submitted = taking.submit(seeded.student_id, seeded.assignment_id)
    return _mark(sm, submitted.submission_id)


def test_submit_marks_every_question_even_when_a_check_row_is_stored(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    _store_a_check(pg_sessionmaker, seeded, seeded.typed_ref, "9")
    _store_a_check(pg_sessionmaker, seeded, seeded.mcq_ref, "A")
    seen = _marker(monkeypatch, seeded, {seeded.typed_ref: 1, seeded.mcq_ref: 0})

    submitted = taking.submit(seeded.student_id, seeded.assignment_id)
    result = _mark(pg_sessionmaker, submitted.submission_id)

    assert result.status == QuizSubmissionStatus.marked
    assert len(seen) == 1
    assert sorted(seen[0]) == sorted([seeded.typed_ref, seeded.mcq_ref])
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, result.attempt_id)
        assert attempt is not None
        # The stored rows said 3 and 1; the fresh marks are 1 and 0.
        assert attempt.awarded_marks == 1


def test_submit_marks_every_question_when_nothing_was_checked(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    seen = _marker(monkeypatch, seeded, {seeded.typed_ref: 2, seeded.mcq_ref: 1})

    result = _answer_and_submit(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    assert [sorted(ids) for ids in seen] == [sorted([seeded.typed_ref, seeded.mcq_ref])]
    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, result.attempt_id)
        assert attempt is not None and attempt.awarded_marks == 3


def test_a_flagged_question_still_goes_to_review(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    with pg_sessionmaker() as session, session.begin():
        submission = session.scalars(select(QuizSubmission)).one()
        typed = session.scalars(
            select(QuizQuestion).where(
                QuizQuestion.quiz_id == seeded.quiz_id,
                QuizQuestion.question_ref == seeded.typed_ref,
            )
        ).one()
        session.add(
            PracticeQuestionState(
                submission_id=submission.id, quiz_question_id=typed.id, flagged=True
            )
        )
    _marker(monkeypatch, seeded, {seeded.typed_ref: 2, seeded.mcq_ref: 1})

    result = _answer_and_submit(pg_sessionmaker, seeded)

    with pg_sessionmaker() as session:
        rows = {
            r.question_id: r
            for r in session.scalars(
                select(QuestionResult).where(QuestionResult.attempt_id == result.attempt_id)
            ).all()
        }
        queued = session.scalars(
            select(ReviewQueueItem.question_result_id).where(
                ReviewQueueItem.attempt_id == result.attempt_id
            )
        ).all()
    assert rows[seeded.typed_ref].needs_teacher_review is True
    assert rows[seeded.typed_ref].review_reason == STUDENT_FLAG_REVIEW_REASON
    assert rows[seeded.mcq_ref].needs_teacher_review is False
    assert queued == [rows[seeded.typed_ref].id]


def test_a_flagged_zero_mark_question_still_reaches_review(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The marker skips zero-mark questions, but a flag on one must still reach review."""
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    with pg_sessionmaker() as session, session.begin():
        submission = session.scalars(select(QuizSubmission)).one()
        typed = session.scalars(
            select(QuizQuestion).where(
                QuizQuestion.quiz_id == seeded.quiz_id,
                QuizQuestion.question_ref == seeded.typed_ref,
            )
        ).one()
        typed.total_marks = 0
        typed.mark_scheme_points = []
        session.add(
            PracticeQuestionState(
                submission_id=submission.id, quiz_question_id=typed.id, flagged=True
            )
        )
    _marker(monkeypatch, seeded, {seeded.mcq_ref: 1})

    result = _answer_and_submit(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    with pg_sessionmaker() as session:
        flagged = session.scalars(
            select(QuestionResult).where(
                QuestionResult.attempt_id == result.attempt_id,
                QuestionResult.question_id == seeded.typed_ref,
            )
        ).one()
        assert flagged.review_reason == STUDENT_FLAG_REVIEW_REASON
        assert session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.question_result_id == flagged.id)
        ).one()


@pytest.mark.parametrize("status", [PracticeCheckStatus.checked, PracticeCheckStatus.checking])
def test_a_stored_check_row_no_longer_locks_the_answer_or_the_submit(
    pg_sessionmaker: sessionmaker[Session], status: PracticeCheckStatus
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    _store_a_check(pg_sessionmaker, seeded, seeded.typed_ref, "9")
    with pg_sessionmaker() as session, session.begin():
        row = session.scalars(select(PracticeQuestionState)).one()
        row.check_status = status
        row.check_started_at = datetime.now(UTC)

    saved = taking.save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="10"
    )
    submitted = taking.submit(seeded.student_id, seeded.assignment_id)

    assert saved.answer_text == "10"
    assert submitted.submission_status == QuizSubmissionStatus.submitted


def test_a_flagged_blank_question_is_queued(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every flagged question goes to review whatever its marks, a blank included."""
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    with pg_sessionmaker() as session, session.begin():
        submission = session.scalars(select(QuizSubmission)).one()
        typed = session.scalars(
            select(QuizQuestion).where(
                QuizQuestion.quiz_id == seeded.quiz_id,
                QuizQuestion.question_ref == seeded.typed_ref,
            )
        ).one()
        session.add(
            PracticeQuestionState(
                submission_id=submission.id, quiz_question_id=typed.id, flagged=True
            )
        )

    def _blank_marker(**kwargs: Any) -> CorrectionResult:
        questions = []
        for q in kwargs["mark_scheme"].questions:
            marked = fake_correction(q.id, 0, 1 if q.id == seeded.mcq_ref else 3).questions[0]
            questions.append(marked.model_copy(update={"marker_source": "blank"}))
        return fake_correction(seeded.typed_ref, 0, 3).model_copy(update={"questions": questions})

    monkeypatch.setattr(quiz_marking_repo, "correct_paper", _blank_marker)
    result = _answer_and_submit_remaining(pg_sessionmaker, seeded)

    assert result.status == QuizSubmissionStatus.marked
    with pg_sessionmaker() as session:
        queued = session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.attempt_id == result.attempt_id)
        ).all()
    assert len(queued) == 1


def _answer_and_submit_remaining(sm: sessionmaker[Session], seeded: SeededSet) -> Any:
    """Submit with the typed question left blank, then mark."""
    taking = QuizTakingService(sm, ClassService(sm))
    submitted = taking.submit(seeded.student_id, seeded.assignment_id)
    return _mark(sm, submitted.submission_id)
