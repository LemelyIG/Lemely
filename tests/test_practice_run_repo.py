"""PracticeRunService (L3): run payload, ownership, flags, resume."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from lemely.db import practice_run_repo
from lemely.db.class_repo import ClassService
from lemely.db.practice_run_repo import (
    PracticeRunNotFoundError,
    PracticeRunOwnershipError,
    PracticeRunService,
    PracticeRunValidationError,
)
from lemely.db.quiz_taking_repo import QuizTakingService
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import seed_practice_set, seed_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

# Re-exported by attribute: a plain import makes every `pg_sessionmaker`
# parameter an F811 redefinition (same convention as test_student_deletion_routes).
pg_sessionmaker = _fixtures.pg_sessionmaker


def _service(sm: sessionmaker[Session]) -> PracticeRunService:
    return PracticeRunService(sm)


def _taking(sm: sessionmaker[Session]) -> QuizTakingService:
    return QuizTakingService(sm, ClassService(sm))


def test_run_lists_questions_in_order_without_any_answer_key(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _taking(pg_sessionmaker).get_take(seeded.student_id, seeded.assignment_id)
    run = _service(pg_sessionmaker).run(seeded.student_id, seeded.assignment_id)

    assert [q.position for q in run.questions] == [1, 2]
    assert run.total_marks == 4
    assert run.focus_topic == "1 Motion"
    assert run.included_topics == ("1 Motion",)
    assert run.submission_status in {"not_started", "in_progress"}
    assert run.resume_index == 0
    assert all(not q.flagged for q in run.questions)
    # No field anywhere on the row could carry the answer key.
    slots = set(practice_run_repo.PracticeRunQuestion.__slots__)
    assert not {"mcq_answer", "mark_scheme_points", "check"} & slots
    assert not {"combo", "best_combo", "won_marks"} & set(
        practice_run_repo.PracticeRunRow.__slots__
    )


def test_another_students_set_is_403_and_an_unknown_id_is_404(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    stranger = seed_user(pg_sessionmaker)
    with pytest.raises(PracticeRunOwnershipError):
        _service(pg_sessionmaker).run(stranger, seeded.assignment_id)
    with pytest.raises(PracticeRunNotFoundError):
        _service(pg_sessionmaker).run(seeded.student_id, uuid.uuid4())


def test_the_service_has_no_check_api() -> None:
    for name in ("begin_check", "perform_check", "get_check"):
        assert not hasattr(PracticeRunService, name), name


def test_a_flag_is_stored_and_shows_in_the_run(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _taking(pg_sessionmaker).get_take(seeded.student_id, seeded.assignment_id)
    service = _service(pg_sessionmaker)
    assert service.set_flag(seeded.student_id, seeded.assignment_id, seeded.typed_ref, True)
    run = service.run(seeded.student_id, seeded.assignment_id)
    assert [q.flagged for q in run.questions if q.question_ref == seeded.typed_ref] == [True]
    assert not service.set_flag(seeded.student_id, seeded.assignment_id, seeded.typed_ref, False)


def test_an_unknown_question_ref_cannot_be_flagged(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _taking(pg_sessionmaker).get_take(seeded.student_id, seeded.assignment_id)
    with pytest.raises(PracticeRunValidationError, match="unknown_question"):
        _service(pg_sessionmaker).set_flag(seeded.student_id, seeded.assignment_id, "q99", True)


def test_a_submitted_set_cannot_be_flagged(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = _taking(pg_sessionmaker)
    taking.save_answer(seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A")
    taking.submit(seeded.student_id, seeded.assignment_id)
    with pytest.raises(PracticeRunValidationError, match="not_open"):
        _service(pg_sessionmaker).set_flag(
            seeded.student_id, seeded.assignment_id, seeded.typed_ref, True
        )


def _resume(sm: sessionmaker[Session], seeded: _fixtures.SeededSet) -> tuple[int, list[str]]:
    run = _service(sm).run(seeded.student_id, seeded.assignment_id)
    return run.resume_index, [q.question_ref for q in run.questions]


def test_resume_is_the_first_question_with_no_saved_answer(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = _taking(pg_sessionmaker)
    index, refs = _resume(pg_sessionmaker, seeded)
    assert index == 0
    # Answering the second question leaves the first one as the place to resume.
    taking.save_answer(seeded.student_id, seeded.assignment_id, refs[1], answer_text="9")
    assert _resume(pg_sessionmaker, seeded)[0] == 0
    taking.save_answer(seeded.student_id, seeded.assignment_id, refs[0], answer_text="A")
    # Everything answered: stay on the last question.
    assert _resume(pg_sessionmaker, seeded)[0] == len(refs) - 1


def test_resume_counts_working_alone_but_not_a_blank_answer(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    taking = _taking(pg_sessionmaker)
    _, refs = _resume(pg_sessionmaker, seeded)
    taking.save_answer(seeded.student_id, seeded.assignment_id, refs[0], answer_text="   ")
    assert _resume(pg_sessionmaker, seeded)[0] == 0
    taking.save_answer(seeded.student_id, seeded.assignment_id, refs[0], working_text="2a = (6, 8)")
    assert _resume(pg_sessionmaker, seeded)[0] == 1
