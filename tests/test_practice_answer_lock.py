"""A checked practice answer is locked: a later autosave is refused (L3)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from lemely.db import practice_run_repo
from lemely.db.class_repo import ClassService
from lemely.db.models.practice_runs import CHECK_STALE_AFTER, PracticeQuestionState
from lemely.db.practice_run_repo import PracticeRunService
from lemely.db.quiz_taking_repo import QuizTakingService, QuizTakingValidationError
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import seed_practice_set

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
    service.perform_check(job.state_id)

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
    service.perform_check(job.state_id)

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
