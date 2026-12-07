"""A student's marking run is fenced by its claim token (issue #296).

``claim_run`` hands the run ``uploads.run_started_at``; every later write of that run is
conditional on it. A run whose claim was taken over (it went quiet for the stale window and
a retry claimed the paper) must not write a status, persist an attempt, settle its hold or
take the one marking slot. Real Postgres on a throwaway database: the fence is the
conditional ``UPDATE``, and a stand-in would prove the stand-in.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa

from lemely.core.metered_actions import MeteredAction
from lemely.core.schemas import ExamMetadata
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.models.usage import UsageJobStatus
from lemely.db.upload_repo import RunClaimLostError, StudentUploadRepository
from lemely.io import run_cap
from lemely.io.gemini import paid_call_guard, run_paid_call_guard
from lemely.runtime.errors import RunStopError
from lemely.web.deps import AuthContext
from lemely.web.usage import request_from_auth
from tests.marking_fixtures import wait_for_lock_waiters
from tests.test_attempt_repo import _report
from tests.test_upload_repo_claim import STALE_AFTER, _age, _row, _upload, pg_sessionmaker
from tests.usage_helpers import enforcing_meter, give, jobs_for, seed_catalogue, seed_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

__all__ = ["pg_sessionmaker"]


def _claimed(
    sm: sessionmaker[Session],
) -> tuple[StudentUploadRepository, uuid.UUID, datetime]:
    repo = StudentUploadRepository(sm)
    upload_id = _upload(sm)
    token = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert token is not None
    return repo, upload_id, token


def _taken_over(
    sm: sessionmaker[Session],
) -> tuple[StudentUploadRepository, uuid.UUID, datetime, datetime]:
    """An upload whose first run went quiet and was claimed again: ``(repo, id, old, new)``."""
    repo, upload_id, old = _claimed(sm)
    _age(sm, upload_id, STALE_AFTER + timedelta(minutes=1))
    new = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert new is not None and new != old
    return repo, upload_id, old, new


def _attempts(sm: sessionmaker[Session], upload_id: uuid.UUID) -> int:
    with sm() as session:
        return (
            session.scalar(
                sa.select(sa.func.count())
                .select_from(Attempt)
                .where(Attempt.upload_id == upload_id)
            )
            or 0
        )


def _owner(sm: sessionmaker[Session], upload_id: uuid.UUID) -> str:
    return str(_row(sm, upload_id).user_id)


def test_a_run_that_confirms_its_claim_is_never_reclaimed(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A run waiting a long time for the marking slot confirms every minute, so it stays live."""
    repo, upload_id, token = _claimed(pg_sessionmaker)
    _age(pg_sessionmaker, upload_id, STALE_AFTER + timedelta(minutes=1))

    assert repo.confirm_run(upload_id, token) is True

    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) is None


def test_a_run_claimed_long_ago_stays_live_while_it_confirms_and_is_lost_when_it_stops(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The window measures silence, not the run's age (issue #296, a run past the window)."""
    repo, upload_id, _first = _claimed(pg_sessionmaker)
    token = datetime.now(UTC) - 3 * STALE_AFTER
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == upload_id).values(run_started_at=token)
        )

    # The run has been going for three windows and confirmed a minute ago.
    _age(pg_sessionmaker, upload_id, timedelta(minutes=1))
    assert repo.confirm_run(upload_id, token) is True
    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) is None
    assert _row(pg_sessionmaker, upload_id).run_started_at == token

    # It stops confirming for the whole window: now a retry may take the paper.
    _age(pg_sessionmaker, upload_id, STALE_AFTER + timedelta(minutes=1))
    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) not in (None, token)


def test_a_taken_over_claim_rejects_the_old_token_everywhere(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, old, new = _taken_over(pg_sessionmaker)

    assert repo.confirm_run(upload_id, old) is False
    with pytest.raises(RunClaimLostError):
        repo.require_run(upload_id, old)
    assert repo.confirm_run(upload_id, new) is True
    repo.require_run(upload_id, new)


def test_the_old_token_cannot_write_a_status_or_close_a_hold(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, old, new = _taken_over(pg_sessionmaker)
    closed: list[str] = []

    stale_write = repo.set_status(
        upload_id, UploadStatus.failed, old, before_commit=lambda _s: closed.append("old")
    )

    assert stale_write is False
    assert closed == []
    row = _row(pg_sessionmaker, upload_id)
    assert (row.status, row.run_started_at) == (UploadStatus.processing, new)

    assert repo.set_status(
        upload_id, UploadStatus.failed, new, before_commit=lambda _s: closed.append("new")
    )
    assert closed == ["new"]
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.failed


def test_the_old_token_cannot_persist_an_attempt_or_settle(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, old, _new = _taken_over(pg_sessionmaker)
    attempts = AttemptRepository(pg_sessionmaker)
    settled: list[uuid.UUID] = []

    def commit(session: Session, attempt_id: uuid.UUID) -> None:
        repo.complete_run_in(session, upload_id, old)
        settled.append(attempt_id)

    with pytest.raises(RunClaimLostError):
        attempts.persist_correction(
            user_id=_owner(pg_sessionmaker, upload_id),
            report=_report(),
            upload_id=upload_id,
            before_commit=commit,
        )

    assert settled == []
    assert _attempts(pg_sessionmaker, upload_id) == 0
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.processing


def test_the_owner_stores_the_attempt_completes_the_paper_and_settles_together(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, token = _claimed(pg_sessionmaker)
    attempts = AttemptRepository(pg_sessionmaker)
    settled: list[uuid.UUID] = []

    def commit(session: Session, attempt_id: uuid.UUID) -> None:
        repo.complete_run_in(session, upload_id, token)
        settled.append(attempt_id)

    attempt_id = attempts.persist_correction(
        user_id=_owner(pg_sessionmaker, upload_id),
        report=_report(),
        upload_id=upload_id,
        before_commit=commit,
    )

    assert settled == [attempt_id]
    assert _attempts(pg_sessionmaker, upload_id) == 1
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.complete


def test_a_failure_while_settling_takes_the_attempt_and_the_status_back(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, token = _claimed(pg_sessionmaker)
    attempts = AttemptRepository(pg_sessionmaker)

    def commit(session: Session, _attempt_id: uuid.UUID) -> None:
        repo.complete_run_in(session, upload_id, token)
        raise RuntimeError("the ledger is down")

    with pytest.raises(RuntimeError):
        attempts.persist_correction(
            user_id=_owner(pg_sessionmaker, upload_id),
            report=_report(),
            upload_id=upload_id,
            before_commit=commit,
        )

    assert _attempts(pg_sessionmaker, upload_id) == 0
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.processing


def test_a_paper_deleted_mid_run_is_still_the_runs_to_end(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """Deleting a paper in flight ends ``processing`` itself (``PaperDeletionService.delete``).

    The run keeps its claim all the same: nothing can claim a deleted paper, and it ends
    at persist with the deleted-paper error and gives its hold back, as it did before the
    claim existed. Its status write leaves the deleted row exactly as the delete left it.
    """
    repo, upload_id, token = _claimed(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == upload_id)
            .values(status=UploadStatus.complete, deleted_at=datetime.now(UTC))
        )
    closed: list[str] = []

    assert repo.confirm_run(upload_id, token) is True
    assert repo.set_status(
        upload_id, UploadStatus.failed, token, before_commit=lambda _s: closed.append("hold")
    )

    assert closed == ["hold"]
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.complete


def test_the_run_card_starts_from_the_claim_not_from_the_last_heartbeat(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, token = _claimed(pg_sessionmaker)
    _age(pg_sessionmaker, upload_id, timedelta(minutes=3))
    assert repo.confirm_run(upload_id, token)

    run = repo.get_run(user_id=_owner(pg_sessionmaker, upload_id), upload_id=str(upload_id))

    assert run is not None
    assert run.started_at == token
    assert _row(pg_sessionmaker, upload_id).updated_at > token


class _Slots:
    """A marking slot that is taken after ``busy_ticks`` timed waits."""

    def __init__(self, busy_ticks: int) -> None:
        self.busy_ticks = busy_ticks
        self.acquires: list[Any] = []

    def acquire(self, *args: object, **kwargs: object) -> bool:
        self.acquires.append((args, kwargs))
        return len(self.acquires) > self.busy_ticks

    def release(self) -> None:
        pass


def test_a_superseded_waiter_exits_without_taking_the_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    slots = _Slots(busy_ticks=10)
    monkeypatch.setattr(run_cap, "_slots", slots)

    def lost() -> None:
        raise RunClaimLostError("claim lost")

    with pytest.raises(RunStopError), paid_call_guard(lost), run_cap.marking_run_slot():
        pytest.fail("a superseded run must not enter the slot")

    # The free-slot try failed; the first queue tick's check ended the wait.
    assert len(slots.acquires) == 1


def test_a_live_waiter_confirms_its_claim_on_every_queue_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slots = _Slots(busy_ticks=3)  # the free try and two timed waits fail, the third wait gets it
    monkeypatch.setattr(run_cap, "_slots", slots)
    confirmed: list[int] = []

    with paid_call_guard(lambda: confirmed.append(len(slots.acquires))), run_cap.marking_run_slot():
        pass

    # Before each timed wait (after 1, 2 and 3 tries), and once more holding the slot.
    assert confirmed == [1, 2, 3, 4]


def test_a_run_cannot_fail_or_unhold_a_paper_it_already_completed(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A paper completed and charged stays so, whatever its own run raises afterwards.

    The attempt, ``complete`` and the settlement committed together; a raise after that point
    (presentation, a notification) reaches the run's failure handler. That write must find the
    paper already ended: otherwise ``complete`` becomes ``failed``, the retry card offers a new
    run (``claim_run`` takes a ``failed`` paper) and the student is charged a second time.
    """
    repo, upload_id, token = _claimed(pg_sessionmaker)
    attempts = AttemptRepository(pg_sessionmaker)
    attempts.persist_correction(
        user_id=_owner(pg_sessionmaker, upload_id),
        report=_report(),
        upload_id=upload_id,
        before_commit=lambda session, _attempt_id: repo.complete_run_in(session, upload_id, token),
    )
    closed: list[str] = []

    assert (
        repo.set_status(
            upload_id, UploadStatus.failed, token, before_commit=lambda _s: closed.append("hold")
        )
        is False
    )
    assert (
        repo.set_status(upload_id, None, token, before_commit=lambda _s: closed.append("x"))
        is False
    )

    assert closed == []
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.complete
    assert _attempts(pg_sessionmaker, upload_id) == 1


class _Abort(BaseException):
    """What is neither an ``Exception`` nor a ``RunStopError``: ``SystemExit``, a cancellation."""


def test_a_base_exception_leaves_the_guard_as_itself_and_resets_it() -> None:
    def lost() -> None:
        raise RunClaimLostError("claim lost")

    with pytest.raises(_Abort), paid_call_guard(lost):
        with pytest.raises(RunStopError):
            run_paid_call_guard()  # the guard has recorded its stop
        raise _Abort

    run_paid_call_guard()  # the guard is gone: outside one this is a no-op


def test_a_base_exception_in_a_fenced_run_settles_nothing_and_leaves_the_hold_for_the_sweeper(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    sm = pg_sessionmaker
    seed_catalogue(sm)
    student = seed_user(sm)
    give(sm, student, units=1000)
    meter = enforcing_meter(sm)
    job = meter.reserve(
        meter.authorize(
            request_from_auth(
                AuthContext(user_id=str(student), role="student"), MeteredAction.MARK_PAPER
            )
        )
    )

    with pytest.raises(_Abort), job.run(fenced=True):
        raise _Abort

    (row,) = jobs_for(sm, student)
    assert (row.status, row.charged) == (UsageJobStatus.open, 0)


_DETECTED = ExamMetadata(
    subject_code="0580",
    session_month="May/June",
    session_year=2024,
    paper_number=2,
    paper_variant=1,
)


def test_a_detected_exam_is_stored_only_for_the_current_run_and_only_once(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The paper check's detection is fenced on the claim token and never overwrites an exam."""
    repo, upload_id, old, new = _taken_over(pg_sessionmaker)

    # Taken over: the late detection of the older run is dropped.
    assert repo.set_metadata_if_unset(upload_id, _DETECTED, old) is False
    assert repo.get_metadata(upload_id) is None

    assert repo.set_metadata_if_unset(upload_id, _DETECTED, new) is True
    assert repo.get_metadata(upload_id) == _DETECTED

    # Already set (a student's choice or an earlier detection): never overwritten.
    other = _DETECTED.model_copy(update={"paper_variant": 3})
    assert repo.set_metadata_if_unset(upload_id, other, new) is False
    assert repo.get_metadata(upload_id) == _DETECTED


def test_a_detected_exam_waits_for_a_concurrent_takeover_and_then_is_dropped(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A write that only *checked* the token first would sail through on the old value."""
    sm = pg_sessionmaker
    repo, upload_id, old = _claimed(sm)
    outcome: dict[str, Any] = {}

    def write() -> None:
        try:
            outcome["value"] = repo.set_metadata_if_unset(upload_id, _DETECTED, old)
        except BaseException as exc:  # handed back to the test thread
            outcome["error"] = exc

    writer = threading.Thread(target=write, daemon=True)
    with sm.begin() as taking_over:
        # A second run's claim, not yet committed: the token changes under the writer's feet.
        taking_over.execute(
            sa.update(Upload).where(Upload.id == upload_id).values(run_started_at=sa.func.now())
        )
        writer.start()
        assert wait_for_lock_waiters(sm, 1), "the write never waited on the upload row"
    writer.join(15)
    assert not writer.is_alive(), "the write never finished after the takeover committed"

    assert outcome == {"value": False}
    assert repo.get_metadata(upload_id) is None


def test_a_detection_outside_a_run_is_unfenced_but_still_never_overwrites(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The paper check passes no token: it stores a detection while no exam is set."""
    repo, upload_id, _token = _claimed(pg_sessionmaker)

    assert repo.set_metadata_if_unset(upload_id, _DETECTED) is True
    assert (
        repo.set_metadata_if_unset(upload_id, _DETECTED.model_copy(update={"paper_number": 4}))
        is False
    )
    assert repo.get_metadata(upload_id) == _DETECTED
