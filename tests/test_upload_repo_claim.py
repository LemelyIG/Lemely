"""``StudentUploadRepository.claim_run``: one run per upload, decided by the database (issue #296).

Real Postgres on a throwaway database, because the whole point is the conditional
``UPDATE``: a stand-in would prove the stand-in. The claim hands back the run's token
(``uploads.run_started_at``); what the token fences is in ``tests/test_upload_run_fence.py``,
and the route's use of the claim (a lost claim is a 409 that holds nothing) is in
``tests/test_student_correct_claim.py``.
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
from lemely.db.session import INCLUDE_DELETED
from lemely.db.upload_repo import StudentUploadRepository
from tests import test_student_correct as _student_correct

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

# The fixture is re-exported by attribute so pytest finds it here (the same reason
# as in tests/test_usage_student_correct.py).
pg_sessionmaker = _student_correct.pg_sessionmaker

#: The window the route claims with, so these tests run on the one production uses.
STALE_AFTER: timedelta = _student_correct.student.MARKING_RUN_STALE_AFTER


def _upload(sm: sessionmaker[Session], *, status: UploadStatus = UploadStatus.pending) -> uuid.UUID:
    """One upload row for a freshly seeded student, in ``status``."""
    owner = _student_correct._seed_user(sm)
    upload_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Upload(
                id=upload_id,
                user_id=uuid.UUID(owner),
                storage_path=f"{owner}/{upload_id}/scan.pdf",
                original_filename="scan.pdf",
                status=status,
            )
        )
    return upload_id


def _row(sm: sessionmaker[Session], upload_id: uuid.UUID) -> Upload:
    with sm() as session:
        return session.scalars(
            sa.select(Upload)
            .where(Upload.id == upload_id)
            .execution_options(**{INCLUDE_DELETED: True})
        ).one()


def _age(sm: sessionmaker[Session], upload_id: uuid.UUID, by: timedelta) -> None:
    """Make ``updated_at`` ``by`` old, as a run that stopped writing long ago would be."""
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == upload_id)
            .values(updated_at=datetime.now(UTC) - by)
        )


@pytest.mark.parametrize(
    "status", [UploadStatus.pending, UploadStatus.failed, UploadStatus.complete]
)
def test_a_paper_that_is_not_running_is_claimed_once_and_the_token_is_stored(
    pg_sessionmaker: sessionmaker[Session], status: UploadStatus
) -> None:
    repo = StudentUploadRepository(pg_sessionmaker)
    upload_id = _upload(pg_sessionmaker, status=status)

    token = repo.claim_run(upload_id, stale_after=STALE_AFTER)

    assert isinstance(token, datetime)
    row = _row(pg_sessionmaker, upload_id)
    assert (row.status, row.run_started_at) == (UploadStatus.processing, token)
    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) is None


def test_a_live_run_is_not_claimed_and_its_row_is_left_alone(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo = StudentUploadRepository(pg_sessionmaker)
    upload_id = _upload(pg_sessionmaker)
    token = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    _age(pg_sessionmaker, upload_id, STALE_AFTER - timedelta(minutes=1))
    before = _row(pg_sessionmaker, upload_id)

    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) is None

    after = _row(pg_sessionmaker, upload_id)
    assert (after.status, after.updated_at, after.run_started_at) == (
        UploadStatus.processing,
        before.updated_at,
        token,
    )


def test_a_lost_run_is_reclaimed_under_a_new_token(pg_sessionmaker: sessionmaker[Session]) -> None:
    repo = StudentUploadRepository(pg_sessionmaker)
    upload_id = _upload(pg_sessionmaker)
    first = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    _age(pg_sessionmaker, upload_id, STALE_AFTER + timedelta(minutes=1))
    before = _row(pg_sessionmaker, upload_id)

    second = repo.claim_run(upload_id, stale_after=STALE_AFTER)

    assert isinstance(second, datetime) and second != first
    after = _row(pg_sessionmaker, upload_id)
    assert (after.status, after.run_started_at) == (UploadStatus.processing, second)
    # The new run is live from now: a third attempt is refused, not reclaimed again.
    assert after.updated_at > before.updated_at
    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) is None


def test_a_deleted_or_unknown_upload_is_never_claimed(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    repo = StudentUploadRepository(pg_sessionmaker)
    upload_id = _upload(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == upload_id).values(deleted_at=datetime.now(UTC))
        )

    assert repo.claim_run(upload_id, stale_after=STALE_AFTER) is None
    row = _row(pg_sessionmaker, upload_id)
    assert (row.status, row.run_started_at) == (UploadStatus.pending, None)
    assert repo.claim_run(uuid.uuid4(), stale_after=STALE_AFTER) is None


def test_two_simultaneous_claims_yield_exactly_one_token(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """Two requests (or instances) claiming the same paper at once cannot both win."""
    repo = StudentUploadRepository(pg_sessionmaker)
    upload_id = _upload(pg_sessionmaker)
    contenders = 8
    start = threading.Barrier(contenders, timeout=30)
    results: list[datetime | None] = []
    lock = threading.Lock()

    def claim() -> None:
        start.wait()
        token = repo.claim_run(upload_id, stale_after=STALE_AFTER)
        with lock:
            results.append(token)

    threads = [threading.Thread(target=claim) for _ in range(contenders)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert not any(thread.is_alive() for thread in threads)
    assert len(results) == contenders
    assert sum(token is not None for token in results) == 1
    assert _row(pg_sessionmaker, upload_id).run_started_at in results
