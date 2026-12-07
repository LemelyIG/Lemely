"""A failing claim check stops the whole marking run: no marks, no events, nothing written.

The real ``mark_submission`` and the real ``correct_paper`` run here; only the provider, the
session and the attempt writer are fakes. The check before each paid call reads the database, so
it can fail two ways: the claim was taken over, or the read itself failed. ``correct_paper`` turns
a model failure into an unmarked question and carries on, and neither of these is one: a run that
carried on would commit fabricated zeros (read failure) or walk the paper under the run that now
owns it (takeover).
"""

from __future__ import annotations

import contextlib
import json
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from lemely.db.models.enums import QuizKind, QuizSubmissionStatus
from lemely.db.models.quizzes import (
    Quiz,
    QuizAnswer,
    QuizAssignment,
    QuizQuestion,
    QuizSubmission,
)
from lemely.db.quiz_marking_repo import MarkingClaimLostError, QuizMarkingService
from lemely.io import run_cap
from lemely.io.gemini import GeminiClient, paid_call_guard, run_paid_call_guard
from lemely.runtime.config import PathsSettings, load_settings
from lemely.runtime.errors import CostCeilingError, PaidCallGuardError, RunStopError
from lemely.runtime.events import EventType, bus
from lemely.web.routers.internal_tasks import _run_inline, _run_quiz_marking_outcome
from tests.gemini_fakes import pin_pre_flip

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

TOKEN = datetime(2026, 12, 1, 9, 30, 0, 123456, tzinfo=UTC)
#: What a driver error carries and no student, teacher or event may ever see.
LEAK = "db-host.internal"
HELD = object()


@pytest.fixture(autouse=True)
def _no_taxonomy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The topic lookup opens its own database session; here no subject has a taxonomy."""
    monkeypatch.setattr("lemely.db.attempt_repo.get_taxonomy", lambda _subject: None)


def _db_error() -> OperationalError:
    return OperationalError(
        "SELECT quiz_submissions.id FROM quiz_submissions", {}, Exception(f"connect {LEAK} failed")
    )


class _Session:
    """Answers ``mark_submission``'s loads; ``claim_reads`` scripts each claim check in turn."""

    def __init__(self, submission_id: uuid.UUID, claim_reads: list[object]) -> None:
        assignment_id, quiz_id = uuid.uuid4(), uuid.uuid4()
        self.questions = [
            SimpleNamespace(
                id=uuid.uuid4(),
                question_ref=ref,
                total_marks=3,
                question_type="explanation",
                topic=None,
                mark_scheme_points=["names the force"],
                mcq_answer=None,
            )
            for ref in ("q1", "q2", "q3")
        ]
        self._rows: dict[type, object] = {
            QuizSubmission: SimpleNamespace(
                id=submission_id,
                status=QuizSubmissionStatus.submitted,
                assignment_id=assignment_id,
                student_id=uuid.uuid4(),
                attempt_id=None,
                marking_error=None,
            ),
            QuizAssignment: SimpleNamespace(id=assignment_id, quiz_id=quiz_id),
            Quiz: SimpleNamespace(id=quiz_id, subject_code="0625", kind=QuizKind.teacher),
        }
        self._claim_reads = list(claim_reads)
        self.claim_checks = 0
        self.writes: list[dict[str, Any]] = []

    def get(self, model: type, _key: object, **_kw: object) -> object:
        return self._rows.get(model)

    def scalars(self, stmt: Any) -> SimpleNamespace:
        entity = stmt.column_descriptions[0]["entity"]
        rows: list[object] = []
        if entity is QuizQuestion:
            rows = list(self.questions)
        elif entity is QuizAnswer:
            rows = [
                SimpleNamespace(quiz_question_id=q.id, answer_text="gravity", working_text=None)
                for q in self.questions
            ]
        return SimpleNamespace(all=lambda: rows)

    def scalar(self, _stmt: object) -> object:
        self.claim_checks += 1
        reads = self._claim_reads
        answer = reads.pop(0) if len(reads) > 1 else reads[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def execute(self, stmt: Any) -> SimpleNamespace:
        self.writes.append(dict(stmt.compile().params))
        return SimpleNamespace(rowcount=1)


class _Persist:
    def __init__(self, session: _Session) -> None:
        self._session = session
        self.committed: list[Any] = []

    def persist_quiz_correction(self, **kwargs: Any) -> uuid.UUID:
        attempt_id = uuid.uuid4()
        kwargs["before_commit"](self._session, attempt_id)
        self.committed.append(kwargs["correction"])
        return attempt_id


def _reply() -> MagicMock:
    body = {"awarded_marks": 3, "confidence": 0.97, "matched_point_ids": [], "feedback": "ok"}
    return MagicMock(
        text=json.dumps(body),
        candidates=[MagicMock(finish_reason=MagicMock(__str__=lambda s: "STOP"))],
        usage_metadata=MagicMock(prompt_token_count=10, candidates_token_count=20),
    )


class _Run:
    """One submission wired to the real marker, a mocked provider and a scripted claim."""

    def __init__(self, tmp_path: Path, claim_reads: list[object]) -> None:
        self.submission_id = uuid.uuid4()
        self.session = _Session(self.submission_id, claim_reads)
        self.persist = _Persist(self.session)
        self.genai = MagicMock()
        self.genai.models.generate_content.return_value = _reply()
        settings = pin_pre_flip(load_settings(toml_path=None, cwd=tmp_path))
        settings = settings.model_copy(
            update={
                "paths": PathsSettings(
                    cache_dir=tmp_path / ".cache", output_dir=tmp_path / "outputs"
                )
            }
        )
        sessions = MagicMock()
        for ctx in (sessions.return_value, sessions.begin.return_value):
            ctx.__enter__ = MagicMock(return_value=self.session)
            ctx.__exit__ = MagicMock(return_value=False)
        self.service = QuizMarkingService(
            sessions,
            self.persist,  # type: ignore[arg-type]
            GeminiClient(settings, _genai_client=self.genai, ledger=None),
        )

    @property
    def paid_calls(self) -> int:
        return self.genai.models.generate_content.call_count


@contextmanager
def _error_events() -> Iterator[list[str]]:
    seen: list[str] = []

    def record(**payload: Any) -> None:
        seen.append(str(payload))

    bus.subscribe(EventType.ERROR, record)
    try:
        yield seen
    finally:
        bus.unsubscribe(EventType.ERROR, record)


def test_a_held_claim_marks_every_question(tmp_path: Path) -> None:
    """The harness itself marks: the failures below are the claim check's, not the fakes'."""
    run = _Run(tmp_path, [HELD])
    result = run.service.mark_submission(run.submission_id, claim=TOKEN)
    assert result.status == QuizSubmissionStatus.marked
    (correction,) = run.persist.committed
    assert [q.awarded_marks for q in correction.questions] == [3, 3, 3]
    assert run.paid_calls == 3


# --- C1: a database error in the claim check ------------------------------------------------


@pytest.mark.parametrize("held_calls", [0, 1])
def test_a_db_error_in_the_claim_check_never_becomes_marks(tmp_path: Path, held_calls: int) -> None:
    # One read is the start check; then ``held_calls`` paid calls pass, then the database fails.
    run = _Run(tmp_path, [HELD] * (1 + held_calls) + [_db_error()])
    with _error_events() as events, pytest.raises(PaidCallGuardError) as stopped:
        run.service.mark_submission(run.submission_id, claim=TOKEN)
    assert run.persist.committed == []
    assert run.session.writes == []  # not marked, and no error text on the row
    assert run.paid_calls == held_calls
    assert run.session.claim_checks == 2 + held_calls  # stopped at once
    assert events == []
    assert LEAK not in str(stopped.value) and "SELECT" not in str(stopped.value)


def test_a_db_error_in_the_claim_check_answers_failed_to_the_queue(tmp_path: Path) -> None:
    """The delivery is not re-tried (200); the claim lapses and the sweep takes the job over."""
    run = _Run(tmp_path, [_db_error()])
    run.session._claim_reads = [HELD, _db_error()]
    run.service.acquire_marking_claim = lambda _sid: TOKEN  # type: ignore[method-assign]
    assert _run_quiz_marking_outcome(str(run.submission_id), run.service) == "failed"
    assert run.session.writes == []


def test_inline_marking_records_the_stop_because_no_sweep_recovers_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _Run(tmp_path, [HELD, _db_error()])
    run.service.acquire_marking_claim = lambda _sid: TOKEN  # type: ignore[method-assign]
    monkeypatch.setattr(
        "lemely.web.routers.internal_tasks.get_quiz_marking_service", lambda: run.service
    )
    _run_inline({"submissionId": str(run.submission_id)})
    (write,) = run.session.writes
    assert TOKEN in write.values()  # fenced on this run's claim
    assert QuizSubmissionStatus.marked not in write.values()
    assert not any(LEAK in str(v) or "SELECT" in str(v) for v in write.values())
    assert run.persist.committed == []


def test_a_db_error_while_saving_leaves_no_driver_text_on_the_row(tmp_path: Path) -> None:
    run = _Run(tmp_path, [HELD])

    def boom(**_kwargs: object) -> uuid.UUID:
        raise _db_error()

    run.persist.persist_quiz_correction = boom  # type: ignore[method-assign]
    result = run.service.mark_submission(run.submission_id, claim=TOKEN)
    assert result.status == QuizSubmissionStatus.submitted
    assert result.marking_error
    assert LEAK not in result.marking_error and "SELECT" not in result.marking_error
    (write,) = run.session.writes
    assert result.marking_error in write.values()


# --- I2: a superseded run --------------------------------------------------------------------


@pytest.mark.parametrize("held_calls", [0, 1])
def test_a_superseded_run_stops_at_once(tmp_path: Path, held_calls: int) -> None:
    run = _Run(tmp_path, [HELD] * (1 + held_calls) + [None])
    with _error_events() as events:
        result = run.service.mark_submission(run.submission_id, claim=TOKEN)
    assert result.claim_lost is True
    assert run.paid_calls == held_calls
    assert run.session.claim_checks == 2 + held_calls  # the remaining questions are not walked
    assert events == []
    assert run.persist.committed == []
    assert run.session.writes == []


class _BusySlots:
    """A marking slot that stays taken for ``busy_ticks`` tries (the free try and timed waits)."""

    def __init__(self, busy_ticks: int) -> None:
        self.busy_ticks = busy_ticks
        self.tries = 0

    def acquire(self, *_args: object, **_kwargs: object) -> bool:
        self.tries += 1
        return self.tries > self.busy_ticks

    def release(self) -> None:
        pass


def _waits_for_the_marking_slot(**_kwargs: object) -> None:
    """Stands in for a marking step that queues for the one slot (``marking_run_slot``)."""
    with run_cap.marking_run_slot():
        raise PaidCallGuardError("reached the slot")


def test_a_superseded_quiz_run_stops_waiting_at_its_next_queue_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quiz claim is the paid-call guard, and a queued run confirms it on every tick."""
    slots = _BusySlots(busy_ticks=10)
    monkeypatch.setattr(run_cap, "_slots", slots)
    monkeypatch.setattr("lemely.db.quiz_marking_repo.correct_paper", _waits_for_the_marking_slot)
    # The start check and the first tick hold the claim; the second tick finds it taken over.
    run = _Run(tmp_path, [HELD, HELD, None])

    result = run.service.mark_submission(run.submission_id, claim=TOKEN)

    assert result.claim_lost is True
    assert slots.tries == 2  # the free try and one timed wait: never the slot
    assert run.session.claim_checks == 3
    assert run.persist.committed == []
    assert run.session.writes == []


def test_a_live_quiz_run_confirms_its_claim_on_every_tick_and_again_holding_the_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots = _BusySlots(
        busy_ticks=3
    )  # the free try and two timed waits fail, the third wait gets it
    monkeypatch.setattr(run_cap, "_slots", slots)
    monkeypatch.setattr("lemely.db.quiz_marking_repo.correct_paper", _waits_for_the_marking_slot)
    run = _Run(tmp_path, [HELD])

    with pytest.raises(PaidCallGuardError, match="reached the slot"):
        run.service.mark_submission(run.submission_id, claim=TOKEN)

    # The start check, a check before each of the three timed waits, and one holding the slot.
    assert run.session.claim_checks == 5
    assert slots.tries == 4


# --- The guard itself: one failure ends the block, whoever swallows it ------------------------


def test_a_swallowed_guard_failure_still_ends_the_block() -> None:
    checks = 0

    def lost() -> None:
        nonlocal checks
        checks += 1
        raise MarkingClaimLostError("taken over")

    with pytest.raises(MarkingClaimLostError), paid_call_guard(lost):
        for _question in range(3):
            # A broad handler nobody taught about the guard.
            with contextlib.suppress(Exception):
                run_paid_call_guard()
    assert checks == 1  # latched: no further claim reads


def test_a_guard_failure_replaced_by_another_error_still_ends_the_block_as_the_stop() -> None:
    def failing() -> None:
        raise _db_error()

    with pytest.raises(PaidCallGuardError), paid_call_guard(failing):
        try:
            run_paid_call_guard()
        except Exception as exc:
            raise RuntimeError("re-mark failed") from exc


def test_an_error_inside_the_block_with_a_passing_guard_is_unchanged() -> None:
    with pytest.raises(ValueError, match="mine"), paid_call_guard(lambda: None):
        run_paid_call_guard()
        raise ValueError("mine")


def test_every_stop_is_one_family_the_handlers_share() -> None:
    assert issubclass(CostCeilingError, RunStopError)
    assert issubclass(PaidCallGuardError, RunStopError)
    assert issubclass(MarkingClaimLostError, RunStopError)
