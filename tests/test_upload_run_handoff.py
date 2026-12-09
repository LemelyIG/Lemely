"""``StudentUploadRepository.hand_off_run``: a queued run's one-winner claim swap.

A paper marked on the worker queue is claimed in the request (``claim_run``) and the task
carries that token. The worker's delivery swaps it for its own token in one conditional
``UPDATE`` before any paid call. Cloud Tasks may deliver a task twice, or again after a crash,
so the swap is what lets exactly one delivery spend money. Real Postgres on a throwaway
database, because the swap is the database's decision: a stand-in would prove the stand-in.

``_deliver`` is the contract the worker route (slice S3) builds on: a paid call only after a
hand-off that returned a token. These tests go red when the token swap is removed (every
delivery then wins), when the ``run_started_at = :token`` predicate is dropped (a task for a
re-claimed paper wins), when the ``status = 'processing'`` predicate is dropped (a task for a
finished paper wins), and when the new token may equal or precede the old one.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.db.models.attempts import Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.upload_repo import RunClaimLostError, StudentUploadRepository
from tests.test_upload_repo_claim import STALE_AFTER, _age, _row, _upload, pg_sessionmaker

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

__all__ = ["pg_sessionmaker"]


def _claimed(sm: sessionmaker[Session]) -> tuple[StudentUploadRepository, uuid.UUID, datetime]:
    """An upload claimed as the request does: ``(repo, upload id, the token the task carries)``."""
    repo = StudentUploadRepository(sm)
    upload_id = _upload(sm)
    token = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert token is not None
    return repo, upload_id, token


class _PaidCalls:
    """Counts the paid model calls a set of deliveries made."""

    def __init__(self) -> None:
        self.count = 0
        self._lock = threading.Lock()

    def __call__(self) -> None:
        with self._lock:
            self.count += 1


def _deliver(
    repo: StudentUploadRepository, upload_id: uuid.UUID, token: datetime, paid: _PaidCalls
) -> str:
    """One delivery of the task: a paid call only when the hand-off hands this delivery a token."""
    owned = repo.hand_off_run(upload_id, token)
    if owned is None:
        return "skipped"
    paid()
    return "ran"


def test_the_hand_off_swaps_the_token_and_the_new_token_owns_the_run(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, queued = _claimed(pg_sessionmaker)

    owned = repo.hand_off_run(upload_id, queued)

    assert isinstance(owned, datetime)
    assert owned > queued
    row = _row(pg_sessionmaker, upload_id)
    assert (row.status, row.run_started_at) == (UploadStatus.processing, owned)
    # Every fenced write now answers to the new token, and the queued one is dead.
    assert repo.confirm_run(upload_id, queued) is False
    assert repo.confirm_run(upload_id, owned) is True
    with pytest.raises(RunClaimLostError):
        repo.require_run(upload_id, queued)
    closed: list[str] = []
    assert (
        repo.set_status(
            upload_id, UploadStatus.failed, queued, before_commit=lambda _s: closed.append("old")
        )
        is False
    )
    assert closed == []


def test_the_old_token_cannot_complete_the_paper_but_the_new_one_can(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    owned = repo.hand_off_run(upload_id, queued)
    assert owned is not None

    with pytest.raises(RunClaimLostError), pg_sessionmaker.begin() as session:
        repo.complete_run_in(session, upload_id, queued)
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.processing

    with pg_sessionmaker.begin() as session:
        repo.complete_run_in(session, upload_id, owned)
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.complete


def test_a_redelivery_after_a_win_makes_no_paid_call(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    paid = _PaidCalls()

    assert _deliver(repo, upload_id, queued, paid) == "ran"
    token_after_win = _row(pg_sessionmaker, upload_id).run_started_at
    assert _deliver(repo, upload_id, queued, paid) == "skipped"
    assert _deliver(repo, upload_id, queued, paid) == "skipped"

    assert paid.count == 1
    # The losing deliveries changed nothing: the winner still owns the run.
    row = _row(pg_sessionmaker, upload_id)
    assert (row.status, row.run_started_at) == (UploadStatus.processing, token_after_win)


def test_a_redelivery_after_the_paper_finished_makes_no_paid_call(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    paid = _PaidCalls()
    owned = repo.hand_off_run(upload_id, queued)
    assert owned is not None
    with pg_sessionmaker.begin() as session:
        repo.complete_run_in(session, upload_id, owned)

    assert _deliver(repo, upload_id, queued, paid) == "skipped"
    # Even a delivery that holds the winner's own token finds the paper finished.
    assert _deliver(repo, upload_id, owned, paid) == "skipped"

    assert paid.count == 0
    assert _row(pg_sessionmaker, upload_id).status is UploadStatus.complete


def test_two_deliveries_racing_for_the_same_task_exactly_one_runs(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    paid = _PaidCalls()
    contenders = 8
    start = threading.Barrier(contenders, timeout=30)
    outcomes: list[str] = []
    lock = threading.Lock()

    def deliver() -> None:
        start.wait()
        outcome = _deliver(repo, upload_id, queued, paid)
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=deliver) for _ in range(contenders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert not any(thread.is_alive() for thread in threads)
    assert sorted(outcomes) == ["ran"] + ["skipped"] * (contenders - 1)
    assert paid.count == 1
    assert _row(pg_sessionmaker, upload_id).run_started_at > queued


def test_a_task_for_a_paper_claimed_again_is_skipped_and_leaves_the_new_run_alone(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A re-POST after the stale window gives a new token; the first run's task finds it gone."""
    repo, upload_id, old = _claimed(pg_sessionmaker)
    _age(pg_sessionmaker, upload_id, STALE_AFTER + timedelta(minutes=1))
    new = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert new is not None and new != old
    before = _row(pg_sessionmaker, upload_id)

    assert repo.hand_off_run(upload_id, old) is None

    after = _row(pg_sessionmaker, upload_id)
    assert (after.status, after.run_started_at, after.updated_at) == (
        UploadStatus.processing,
        new,
        before.updated_at,
    )
    # The new run's own task still hands off.
    assert repo.hand_off_run(upload_id, new) is not None


@pytest.mark.parametrize(
    "status", [UploadStatus.pending, UploadStatus.failed, UploadStatus.complete]
)
def test_a_task_for_a_paper_that_is_not_processing_is_skipped(
    pg_sessionmaker: sessionmaker[Session], status: UploadStatus
) -> None:
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == upload_id).values(status=status))
    before = _row(pg_sessionmaker, upload_id)

    assert repo.hand_off_run(upload_id, queued) is None

    after = _row(pg_sessionmaker, upload_id)
    assert (after.status, after.run_started_at) == (status, queued)
    assert after.updated_at == before.updated_at


def test_a_task_for_a_deleted_or_unknown_paper_is_skipped(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == upload_id).values(deleted_at=datetime.now(UTC))
        )

    assert repo.hand_off_run(upload_id, queued) is None
    assert _row(pg_sessionmaker, upload_id).run_started_at == queued
    assert repo.hand_off_run(uuid.uuid4(), queued) is None


def test_the_new_token_is_later_than_the_old_even_when_the_clock_stepped_back(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A token ahead of the database's clock (a step back) is still replaced by a later one."""
    repo, upload_id, _claimed_token = _claimed(pg_sessionmaker)
    ahead = datetime.now(UTC) + timedelta(hours=1)
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == upload_id).values(run_started_at=ahead)
        )

    owned = repo.hand_off_run(upload_id, ahead)

    assert owned is not None
    assert owned > ahead
    assert repo.confirm_run(upload_id, ahead) is False
    assert repo.confirm_run(upload_id, owned) is True


def test_the_hand_off_restarts_the_stale_clock(pg_sessionmaker: sessionmaker[Session]) -> None:
    """A task delivered past the window with no re-claim in between hands off into a live run."""
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    _age(pg_sessionmaker, upload_id, STALE_AFTER + timedelta(minutes=1))
    aged = _row(pg_sessionmaker, upload_id).updated_at

    assert repo.hand_off_run(upload_id, queued) is not None

    assert _row(pg_sessionmaker, upload_id).updated_at > aged
    # Without the restart the run would still look stale and a re-POST could take it over.
    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) is None


@pytest.mark.parametrize("round_", range(6))
def test_a_reclaim_racing_a_hand_off_has_exactly_one_winner(
    pg_sessionmaker: sessionmaker[Session], round_: int
) -> None:
    """A stale paper re-claimed (a re-POST, or a missing-pages claim) while its task is delivered.

    The re-claim and the hand-off both rewrite ``run_started_at`` on one row, so the database
    lets one through: the run that was handed off, or the new claim, never both. The loser is
    refused cleanly and the row carries the winner's token.
    """
    repo, upload_id, queued = _claimed(pg_sessionmaker)
    _age(pg_sessionmaker, upload_id, STALE_AFTER + timedelta(minutes=1))
    start = threading.Barrier(2, timeout=30)
    results: dict[str, datetime | None] = {}

    def reclaim() -> None:
        start.wait()
        results["reclaim"] = repo.claim_run(upload_id, stale_after=STALE_AFTER)

    def hand_off() -> None:
        start.wait()
        results["hand_off"] = repo.hand_off_run(upload_id, queued)

    threads = [threading.Thread(target=reclaim), threading.Thread(target=hand_off)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert not any(thread.is_alive() for thread in threads)
    winners = [name for name, token in results.items() if token is not None]
    assert len(winners) == 1, results
    row = _row(pg_sessionmaker, upload_id)
    assert row.status is UploadStatus.processing
    assert row.run_started_at == results[winners[0]]
    assert row.run_started_at != queued
