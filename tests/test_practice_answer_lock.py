"""A checked practice answer is locked: a later autosave is refused (L3)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from lemely.db import practice_run_repo
from lemely.db.class_repo import ClassService
from lemely.db.models.practice_runs import (
    CHECK_STALE_AFTER,
    PracticeCheckStatus,
    PracticeQuestionState,
)
from lemely.db.practice_run_repo import PracticeRunService
from lemely.db.quiz_taking_repo import QuizTakingService, QuizTakingValidationError
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import fake_correction, seed_practice_set

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

# Re-exported by attribute: a plain import makes every `pg_sessionmaker`
# parameter an F811 redefinition (same convention as test_practice_run_repo).
pg_sessionmaker = _fixtures.pg_sessionmaker


def test_saving_a_checked_answer_is_refused_and_others_still_save(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job)

    with pytest.raises(QuizTakingValidationError, match="locked"):
        taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="B")
    row = taking.save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
    )
    assert row.answer_text == "9.22"


def test_a_failed_check_unlocks_the_answer_for_a_retry(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)

    def _boom(**_kwargs: Any) -> Any:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(practice_run_repo, "correct_paper", _boom)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    service.perform_check(job)

    row = taking.save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
    )
    assert row.answer_text == "9.22"


def test_a_fresh_checking_row_still_locks_the_answer(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)

    with pytest.raises(QuizTakingValidationError, match="locked"):
        taking.save_answer(
            seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
        )


def test_a_stale_checking_row_is_editable_like_a_failed_one(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9")
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    with pg_sessionmaker.begin() as session:
        row = session.scalars(
            select(PracticeQuestionState).where(PracticeQuestionState.id == job.state_id)
        ).one()
        assert row.check_started_at is not None
        row.check_started_at = row.check_started_at - CHECK_STALE_AFTER * 2

    row_after = taking.save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
    )
    assert row_after.answer_text == "9.22"


def test_submit_retires_a_stale_check_lease(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    now = datetime.now(UTC)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker), now=lambda: now)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None, now=lambda: now)
    args = (seeded.student_id, seeded.assignment_id)
    taking.save_answer(*args, seeded.typed_ref, answer_text="9")
    job = service.begin_check(*args, seeded.typed_ref)
    now += CHECK_STALE_AFTER * 2
    taking.submit(*args)
    with pg_sessionmaker() as session:
        row = session.get(PracticeQuestionState, job.state_id)
        assert row is not None
        assert row.check_status == PracticeCheckStatus.failed
        assert row.check_started_at is None


def test_stale_worker_cannot_relock_an_accepted_working_edit(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    now = datetime.now(UTC)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker), now=lambda: now)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None, now=lambda: now)
    args = (seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    taking.save_answer(*args, answer_text="9", working_text="original")
    job = service.begin_check(*args)

    def mark(**_kwargs: Any) -> Any:
        nonlocal now
        now += CHECK_STALE_AFTER * 2
        taking.save_answer(*args, working_text="revised")
        return fake_correction(seeded.typed_ref, 0, 3)

    monkeypatch.setattr(practice_run_repo, "correct_paper", mark)
    service.perform_check(job)
    assert service.get_check(*args).status == "failed"
    assert taking.save_answer(*args, working_text="revised again").working_text == "revised again"


def test_check_expiry_boundary_agrees_between_read_and_save(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    now = datetime.now(UTC)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker), now=lambda: now)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None, now=lambda: now)
    args = (seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    taking.save_answer(*args, answer_text="9")
    service.begin_check(*args)
    now += CHECK_STALE_AFTER
    assert service.get_check(*args).status == "checking"
    with pytest.raises(QuizTakingValidationError, match="locked"):
        taking.save_answer(*args, answer_text="9.22")


def test_submit_waits_for_in_flight_check(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = QuizTakingService(pg_sessionmaker, ClassService(pg_sessionmaker))
    service = PracticeRunService(pg_sessionmaker, gemini_client=None)
    args = (seeded.student_id, seeded.assignment_id)
    taking.save_answer(*args, seeded.typed_ref, answer_text="9")
    job = service.begin_check(*args, seeded.typed_ref)

    rejected = False

    def mark(**_kwargs: Any) -> Any:
        nonlocal rejected
        try:
            taking.submit(*args)
        except QuizTakingValidationError as exc:
            rejected = "still being checked" in str(exc)
        return fake_correction(seeded.typed_ref, 0, 3)

    monkeypatch.setattr(practice_run_repo, "correct_paper", mark)
    service.perform_check(job)
    assert rejected, "accepted submit while the model was still marking"
    taking.submit(*args)
