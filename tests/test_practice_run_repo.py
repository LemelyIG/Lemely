"""PracticeRunService (L3): run payload, ownership, the per-question check, flags."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from lemely.db import practice_run_repo
from lemely.db.class_repo import ClassService
from lemely.db.models.practice_runs import (
    CHECK_STALE_AFTER,
    PracticeCheckStatus,
    PracticeQuestionState,
)
from lemely.db.practice_run_repo import (
    CHECK_ATTEMPT_LIMIT,
    PracticeRunLimitError,
    PracticeRunNotFoundError,
    PracticeRunOwnershipError,
    PracticeRunService,
    PracticeRunValidationError,
)
from lemely.db.quiz_taking_repo import QuizTakingService
from lemely.io import correction_ai
from lemely.runtime.errors import ExternalServiceError
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import (
    TYPED_POINTS,
    fake_correction,
    seed_practice_set,
    seed_user,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

# Re-exported by attribute: a plain import makes every `pg_sessionmaker`
# parameter an F811 redefinition (same convention as test_student_deletion_routes).
pg_sessionmaker = _fixtures.pg_sessionmaker


def _service(sm: sessionmaker[Session]) -> PracticeRunService:
    return PracticeRunService(sm, gemini_client=None)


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
    assert (run.combo, run.best_combo, run.won_marks) == (0, 0, 0)
    assert all(q.check is None and not q.flagged for q in run.questions)
    # No field anywhere on the row could carry the answer key.
    assert "mcq_answer" not in practice_run_repo.PracticeRunQuestion.__slots__
    assert "mark_scheme_points" not in practice_run_repo.PracticeRunQuestion.__slots__


def test_another_students_set_is_403_and_an_unknown_id_is_404(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    stranger = seed_user(pg_sessionmaker)
    with pytest.raises(PracticeRunOwnershipError):
        _service(pg_sessionmaker).run(stranger, seeded.assignment_id)
    with pytest.raises(PracticeRunNotFoundError):
        _service(pg_sessionmaker).run(seeded.student_id, uuid.uuid4())


def test_an_mcq_check_is_marked_deterministically_and_counts_for_the_combo(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    assert job.start and job.is_mcq
    service.perform_check(job)

    check = service.get_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    assert check is not None
    assert check.status == "checked"
    assert (check.awarded_marks, check.maximum_marks) == (1, 1)
    assert check.correct_option == "A"
    assert (check.combo, check.best_combo, check.won_marks) == (1, 1, 1)


def test_a_typed_check_stores_the_marker_result_and_its_points(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    calls: list[Any] = []

    def _fake_correct_paper(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return fake_correction(
            seeded.typed_ref,
            2,
            3,
            verdicts=[("p1", "awarded"), ("p2", "awarded"), ("p3", "withheld")],
        )

    monkeypatch.setattr(practice_run_repo, "correct_paper", _fake_correct_paper)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id,
        seeded.assignment_id,
        seeded.typed_ref,
        answer_text="sqrt(85)",
        working_text="2a = (6, 8)",
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert job.start and not job.is_mcq
    pending = service.get_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert pending is not None and pending.status == "checking" and pending.points == ()

    service.perform_check(job)

    assert len(calls) == 1
    assert calls[0]["expects_pages"] is False
    scheme = calls[0]["mark_scheme"]
    assert [q.id for q in scheme.questions] == [seeded.typed_ref]
    answers = calls[0]["extracted_answers"].answers
    assert (answers[0].answer, answers[0].working_out) == ("sqrt(85)", "2a = (6, 8)")

    check = service.get_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert check is not None and check.status == "checked"
    assert (check.awarded_marks, check.maximum_marks) == (2, 3)
    assert [p.text for p in check.points] == TYPED_POINTS
    assert [p.verdict for p in check.points] == ["awarded", "awarded", "withheld"]
    assert check.correct_option is None
    assert check.combo == 0


def test_a_marker_failure_marks_the_check_failed_and_it_can_be_restarted(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)

    def _boom(**_kwargs: Any) -> Any:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(practice_run_repo, "correct_paper", _boom)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    service.perform_check(job)
    failed = service.get_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert failed is not None and failed.status == "failed" and failed.failed

    again = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert again.start and again.state_id == job.state_id


def test_a_marker_transport_failure_fallback_is_a_failed_check_not_a_checked_one(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    # correct_paper swallows a per-question marker failure into a 0-mark
    # "AI marking failed" row and returns normally. That is not a check.
    seeded = seed_practice_set(pg_sessionmaker)
    monkeypatch.setattr(
        correction_ai.AICorrector,
        "mark_question",
        MagicMock(side_effect=ExternalServiceError("injected marker transport failure")),
    )

    @contextmanager
    def cost_scope(_key: str) -> Any:
        yield {"marker": 0.02}

    service = PracticeRunService(pg_sessionmaker, gemini_client=MagicMock(), cost_scope=cost_scope)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    service.perform_check(job)

    check = service.get_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert check is not None and check.status == "failed" and check.failed
    assert check.awarded_marks is None
    assert (check.combo, check.won_marks) == (0, 0)
    with pg_sessionmaker() as session:
        row = session.get(PracticeQuestionState, job.state_id)
        assert row is not None
        assert row.corrected is None and row.awarded_marks is None and row.checked_at is None
        assert row.check_error is not None
        assert "injected marker transport failure" in row.check_error
        assert row.cost_usd == pytest.approx(0.02)
    again = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert again.start


def _persist_fallback_check(
    sm: sessionmaker[Session], seeded: _fixtures.SeededSet, answer_text: str
) -> uuid.UUID:
    """A row an earlier build stored as ``checked`` from the marker's 0-mark fallback."""
    _taking(sm).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text=answer_text
    )
    job = _service(sm).begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    with sm() as session, session.begin():
        row = session.get(PracticeQuestionState, job.state_id)
        assert row is not None
        row.check_status = PracticeCheckStatus.checked
        row.awarded_marks = 0
        row.corrected = _fixtures.fallback_corrected(seeded.typed_ref, 3)
        row.checked_at = datetime.now(UTC)
    return job.state_id


def test_a_persisted_fallback_check_reads_as_failed_and_does_not_count(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _persist_fallback_check(pg_sessionmaker, seeded, "9.22")
    service = _service(pg_sessionmaker)

    check = service.get_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert check is not None and check.status == "failed" and check.failed
    assert check.awarded_marks is None
    assert (check.combo, check.best_combo, check.won_marks) == (0, 0, 0)


def test_a_persisted_fallback_check_can_be_restarted_and_its_answer_edited(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    state_id = _persist_fallback_check(pg_sessionmaker, seeded, "9.22")
    service = _service(pg_sessionmaker)

    # The answer is not locked by a result that was never a mark.
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.2"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert job.start and job.state_id == state_id


def test_begin_check_restarts_a_persisted_fallback_check_without_a_fresh_save(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    # save_answer would retire the row. begin_check alone must not reuse it.
    seeded = seed_practice_set(pg_sessionmaker)
    state_id = _persist_fallback_check(pg_sessionmaker, seeded, "9.22")

    job = _service(pg_sessionmaker).begin_check(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref
    )
    assert job.start
    assert job.state_id == state_id


def test_a_second_begin_while_checked_does_not_restart(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="B"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job)
    repeat = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    assert not repeat.start


def test_an_empty_answer_cannot_be_checked(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="   "
    )
    with pytest.raises(PracticeRunValidationError, match="empty_answer"):
        _service(pg_sessionmaker).begin_check(
            seeded.student_id, seeded.assignment_id, seeded.typed_ref
        )


def test_an_unknown_question_ref_is_rejected(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _taking(pg_sessionmaker).get_take(seeded.student_id, seeded.assignment_id)
    with pytest.raises(PracticeRunValidationError, match="unknown_question"):
        _service(pg_sessionmaker).begin_check(seeded.student_id, seeded.assignment_id, "q99")


def test_a_flag_is_stored_and_shows_in_the_run(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _taking(pg_sessionmaker).get_take(seeded.student_id, seeded.assignment_id)
    service = _service(pg_sessionmaker)
    assert service.set_flag(seeded.student_id, seeded.assignment_id, seeded.typed_ref, True)
    run = service.run(seeded.student_id, seeded.assignment_id)
    assert [q.flagged for q in run.questions if q.question_ref == seeded.typed_ref] == [True]
    assert not service.set_flag(seeded.student_id, seeded.assignment_id, seeded.typed_ref, False)


def test_resume_moves_past_checked_questions(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    service.perform_check(job)
    run = service.run(seeded.student_id, seeded.assignment_id)
    mcq_index = next(i for i, q in enumerate(run.questions) if q.question_ref == seeded.mcq_ref)
    expected = 1 if mcq_index == 0 else 0
    assert run.resume_index == expected
    assert run.won_marks == 1


def test_a_stale_checking_row_reads_as_failed(pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    with pg_sessionmaker.begin() as session:
        row = session.get(PracticeQuestionState, job.state_id)
        assert row is not None and row.check_status == PracticeCheckStatus.checking
        assert row.check_started_at is not None
        row.check_started_at = row.check_started_at - practice_run_repo.CHECK_STALE_AFTER * 2
    check = service.get_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert check is not None and check.status == "failed"


@pytest.mark.parametrize("marker_fails", [False, True])
def test_a_late_result_from_a_superseded_check_is_discarded(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, marker_fails: bool
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)

    @contextmanager
    def cost_scope(_key: str) -> Any:
        yield {"marker": 0.02}

    service = PracticeRunService(pg_sessionmaker, gemini_client=None, cost_scope=cost_scope)
    taking = _taking(pg_sessionmaker)
    taking.save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="old answer"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)

    def _restart_while_the_old_worker_is_marking(**_kwargs: Any) -> Any:
        # The first worker is still inside the model call: its row goes stale,
        # the student edits the answer and a second check restarts the row.
        with pg_sessionmaker.begin() as session:
            row = session.get(PracticeQuestionState, job.state_id)
            assert row is not None and row.check_started_at is not None
            row.check_started_at = row.check_started_at - practice_run_repo.CHECK_STALE_AFTER * 2
        taking.save_answer(
            seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="new answer"
        )
        again = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
        assert again.start and again.state_id == job.state_id
        if marker_fails:
            raise RuntimeError("superseded error")
        return fake_correction(seeded.typed_ref, 3, 3)

    monkeypatch.setattr(
        practice_run_repo, "correct_paper", _restart_while_the_old_worker_is_marking
    )
    service.perform_check(job)

    with pg_sessionmaker() as session:
        row = session.get(PracticeQuestionState, job.state_id)
        assert row is not None
        assert row.check_status == PracticeCheckStatus.checking
        assert row.awarded_marks is None and row.corrected is None
        assert row.checked_answer_text == "new answer"
        assert row.cost_usd == pytest.approx(0.02)


@pytest.mark.parametrize("expired", [False, True])
def test_completion_obeys_the_lease_boundary(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, expired: bool
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    now = datetime(2026, 11, 15, tzinfo=UTC)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None, now=lambda: now)
    args = (seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    job = service.begin_check(*args, submitted_answer=("answer", None))

    def mark(**_kwargs: Any) -> Any:
        nonlocal now
        now += CHECK_STALE_AFTER + timedelta(microseconds=int(expired))
        return fake_correction(seeded.typed_ref, 0, 3)

    monkeypatch.setattr(practice_run_repo, "correct_paper", mark)
    service.perform_check(job)
    check = service.get_check(*args)
    assert check is not None
    assert check.status == ("failed" if expired else "checked")
    assert check.awarded_marks == (None if expired else 0)


def test_a_delayed_worker_does_not_mark_its_replacement(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    service = _service(pg_sessionmaker)
    taking = _taking(pg_sessionmaker)
    args = (seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    taking.save_answer(*args, answer_text="old")
    job = service.begin_check(*args)
    with pg_sessionmaker.begin() as session:
        row = session.get(PracticeQuestionState, job.state_id)
        assert row is not None and row.check_started_at is not None
        row.check_started_at -= practice_run_repo.CHECK_STALE_AFTER * 2
    taking.save_answer(*args, answer_text="new")
    assert service.begin_check(*args).start
    marked: list[str] = []

    def mark(**kwargs: Any) -> Any:
        marked.append(kwargs["extracted_answers"].answers[0].answer)
        return fake_correction(seeded.typed_ref, 3, 3)

    monkeypatch.setattr(practice_run_repo, "correct_paper", mark)
    service.perform_check(job)
    assert marked == []


def test_a_billed_marker_failure_records_the_cost(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)

    @contextmanager
    def cost_scope(_key: str) -> Any:
        yield {"marker": 0.02}

    def fail(**_kwargs: Any) -> Any:
        raise RuntimeError("provider response could not be parsed")

    monkeypatch.setattr(practice_run_repo, "correct_paper", fail)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None, cost_scope=cost_scope)
    args = (seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    _taking(pg_sessionmaker).save_answer(*args, answer_text="9")
    job = service.begin_check(*args)
    service.perform_check(job)
    with pg_sessionmaker() as session:
        state = session.get(PracticeQuestionState, job.state_id)
        assert state is not None and state.check_status == PracticeCheckStatus.failed
        assert state.cost_usd == pytest.approx(0.02)


def test_cost_accumulates_across_restarted_checks(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)

    @contextmanager
    def cost_scope(_key: str) -> Any:
        yield {"marker": 0.02}

    def fail(**_kwargs: Any) -> Any:
        raise RuntimeError("provider response could not be parsed")

    monkeypatch.setattr(practice_run_repo, "correct_paper", fail)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None, cost_scope=cost_scope)
    args = (seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    _taking(pg_sessionmaker).save_answer(*args, answer_text="9")
    for _ in range(2):
        service.perform_check(service.begin_check(*args))
    with pg_sessionmaker() as session:
        state = session.query(PracticeQuestionState).one()
        assert state.cost_usd == pytest.approx(0.04)


def test_a_worker_whose_lease_expired_before_it_started_makes_no_model_call(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    now = datetime.now(UTC)
    service = PracticeRunService(pg_sessionmaker, gemini_client=None, now=lambda: now)
    args = (seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    _taking(pg_sessionmaker).save_answer(*args, answer_text="9")
    job = service.begin_check(*args)
    now += CHECK_STALE_AFTER * 2
    called: list[object] = []

    def mark(**_kwargs: Any) -> Any:
        called.append(1)
        return fake_correction(seeded.typed_ref, 3, 3)

    monkeypatch.setattr(practice_run_repo, "correct_paper", mark)
    service.perform_check(job)
    assert called == [], "a stale lease still paid for a model call"


def test_the_fourth_typed_check_makes_no_model_call_and_hits_the_limit(
    pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    calls: list[int] = []

    def _boom(**_kwargs: Any) -> Any:
        calls.append(1)
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(practice_run_repo, "correct_paper", _boom)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.typed_ref, answer_text="9.22"
    )
    assert CHECK_ATTEMPT_LIMIT == 3
    for _ in range(CHECK_ATTEMPT_LIMIT):
        job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
        assert job.start
        service.perform_check(job)
    assert len(calls) == 3

    with pytest.raises(PracticeRunLimitError, match="check_limit_reached"):
        service.begin_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert len(calls) == 3
    row = service.get_check(seeded.student_id, seeded.assignment_id, seeded.typed_ref)
    assert row is not None and row.status == "failed"


def test_mcq_checks_are_not_counted_against_the_limit(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    service = _service(pg_sessionmaker)
    _taking(pg_sessionmaker).save_answer(
        seeded.student_id, seeded.assignment_id, seeded.mcq_ref, answer_text="A"
    )
    job = service.begin_check(seeded.student_id, seeded.assignment_id, seeded.mcq_ref)
    assert job.is_mcq and job.start
    with pg_sessionmaker() as session:
        state = session.get(PracticeQuestionState, job.state_id)
        assert state is not None and state.check_attempts == 0
