"""Retention purge of a batch's shared mark scheme (cover linking, Task 7 amendment).

A bulk-upload batch stores one mark scheme and copies its key onto every paper that has none, so
many ``teacher_papers`` rows (and the batch row) name one object. The purge of an expired paper
must delete that object only when nothing else still names it, delete it once nothing does, and
do both safely against an insert that reuses the key. Real Postgres (migrated throwaway
database) and the recording fake storage.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from structlog.testing import capture_logs

from lemely.core.deletion import RETENTION_DAYS
from lemely.core.object_keys import sibling_scheme_key
from lemely.db.models import TeacherPaper, User
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.session import INCLUDE_DELETED
from lemely.runtime.errors import ExternalServiceError
from lemely.web.purge import purge_expired_teacher_papers
from tests.test_purge_job import FailingStorage, RecordingStorage

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

BUCKET = "lemely-uploads-test"
NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
EXPIRED = NOW - timedelta(days=RETENTION_DAYS + 2)
INSIDE_WINDOW = NOW - timedelta(days=2)


@pytest.fixture
def sm(migrated_sessionmaker: sessionmaker[Session]) -> sessionmaker[Session]:
    return migrated_sessionmaker


@pytest.fixture
def owner(sm: sessionmaker[Session]) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=Role.teacher))
    return uid


@pytest.fixture
def storage() -> RecordingStorage:
    return RecordingStorage()


def _batch(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    *,
    scheme: bool = True,
    created_at: datetime | None = None,
) -> tuple[uuid.UUID, str | None]:
    bid = uuid.uuid4()
    key = f"teacher/{owner}/batches/{bid.hex}/mark_scheme.pdf" if scheme else None
    with sm.begin() as session:
        session.add(TeacherUploadBatch(id=bid, uploaded_by=owner, scheme_storage_path=key))
        session.flush()
        if created_at is not None:
            session.execute(
                sa.update(TeacherUploadBatch)
                .where(TeacherUploadBatch.id == bid)
                .values(created_at=created_at)
            )
    return bid, key


def _paper(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    batch: uuid.UUID | None,
    scheme: str | None,
    *,
    deleted_at: datetime | None = None,
) -> uuid.UUID:
    pid = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            TeacherPaper(
                id=pid,
                uploaded_by=owner,
                batch_id=batch,
                storage_path=f"teacher/{owner}/{pid.hex}/scan.pdf",
                scheme_storage_path=scheme,
                original_filename="scan.pdf",
                status=UploadStatus.complete,
                deleted_at=deleted_at,
            )
        )
    return pid


def _store(storage: RecordingStorage, sm: sessionmaker[Session], *papers: uuid.UUID) -> None:
    """Put every paper's scan and scheme object (and each distinct scheme once) in storage."""
    with sm() as session:
        rows = session.scalars(
            select(TeacherPaper)
            .where(TeacherPaper.id.in_(papers))
            .execution_options(**{INCLUDE_DELETED: True})
        )
        for row in rows:
            storage.upload(BUCKET, row.storage_path, b"scan", "application/pdf")
            if row.scheme_storage_path is not None and not storage.holds(row.scheme_storage_path):
                storage.upload(BUCKET, row.scheme_storage_path, b"scheme", "application/pdf")


def _gone(
    sm: sessionmaker[Session], model: type[TeacherPaper] | type[TeacherUploadBatch], pk: uuid.UUID
) -> bool:
    with sm() as session:
        found = session.scalars(
            select(model.id).where(model.id == pk).execution_options(**{INCLUDE_DELETED: True})
        ).one_or_none()
    return found is None


def _purge(sm: sessionmaker[Session], storage: RecordingStorage, *, limit: int = 100) -> int:
    return purge_expired_teacher_papers(sm, storage, BUCKET, now=NOW, limit=limit)


# -- the plan's four cases ---------------------------------------------------------------------


def test_one_expired_paper_of_three_keeps_the_batch_scheme(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    expired = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    live = [_paper(sm, owner, batch, key) for _ in range(2)]
    _store(storage, sm, expired, *live)
    assert key is not None

    assert _purge(sm, storage) == 1

    assert _gone(sm, TeacherPaper, expired)
    assert not any(_gone(sm, TeacherPaper, p) for p in live)
    assert not _gone(sm, TeacherUploadBatch, batch)
    assert storage.holds(key)
    assert (BUCKET, key) not in storage.deleted
    assert len(storage.deleted) == 1  # only the expired paper's scan


def test_the_last_paper_to_expire_releases_the_scheme_and_the_batch(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    papers = [_paper(sm, owner, batch, key, deleted_at=EXPIRED) for _ in range(3)]
    _store(storage, sm, *papers)
    assert key is not None

    # One paper a pass: the scheme survives the first two and goes with the third.
    assert _purge(sm, storage, limit=1) == 1
    assert storage.holds(key)
    assert _purge(sm, storage, limit=1) == 1
    assert storage.holds(key)
    assert not _gone(sm, TeacherUploadBatch, batch)

    assert _purge(sm, storage, limit=1) == 1

    assert not storage.holds(key)
    assert storage.deleted.count((BUCKET, key)) == 1
    assert all(_gone(sm, TeacherPaper, p) for p in papers)
    assert _gone(sm, TeacherUploadBatch, batch)


def test_all_expired_in_one_pass_deletes_the_scheme_once(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    papers = [_paper(sm, owner, batch, key, deleted_at=EXPIRED) for _ in range(3)]
    _store(storage, sm, *papers)
    assert key is not None

    assert _purge(sm, storage) == 3

    assert storage.deleted.count((BUCKET, key)) == 1
    assert not storage.holds(key)
    assert _gone(sm, TeacherUploadBatch, batch)


def test_a_soft_deleted_sibling_inside_the_window_keeps_the_scheme(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    expired = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    recent = _paper(sm, owner, batch, key, deleted_at=INSIDE_WINDOW)  # restorable: still holds it
    _store(storage, sm, expired, recent)
    assert key is not None

    assert _purge(sm, storage) == 1

    assert _gone(sm, TeacherPaper, expired)
    assert not _gone(sm, TeacherPaper, recent)
    assert not _gone(sm, TeacherUploadBatch, batch)
    assert storage.holds(key)


def test_a_batch_left_with_no_papers_is_cleaned_up_with_its_scheme(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    only = _paper(
        sm, owner, batch, None, deleted_at=EXPIRED
    )  # its own scheme: none; the batch's is unused
    _store(storage, sm, only)
    assert key is not None
    storage.upload(BUCKET, key, b"scheme", "application/pdf")

    assert _purge(sm, storage) == 1

    assert _gone(sm, TeacherUploadBatch, batch)
    assert not storage.holds(key)


def test_a_batch_without_a_scheme_is_still_removed_with_its_last_paper(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, _ = _batch(sm, owner, scheme=False)
    only = _paper(sm, owner, batch, None, deleted_at=EXPIRED)
    _store(storage, sm, only)

    assert _purge(sm, storage) == 1

    assert _gone(sm, TeacherUploadBatch, batch)
    assert len(storage.deleted) == 1


# -- what else names a key ----------------------------------------------------------------------


def test_a_papers_own_unshared_scheme_goes_with_it_and_the_batch_scheme_stays(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, batch_key = _batch(sm, owner)
    pid = uuid.uuid4()
    own = f"teacher/{owner}/{pid.hex}/mark_scheme.pdf"
    mine = _paper(sm, owner, batch, own, deleted_at=EXPIRED)
    other = _paper(sm, owner, batch, batch_key)
    _store(storage, sm, mine, other)
    assert batch_key is not None

    assert _purge(sm, storage) == 1

    assert not storage.holds(own)
    assert storage.holds(batch_key)
    assert not _gone(sm, TeacherUploadBatch, batch)


def test_a_key_shared_by_batchless_papers_is_kept_while_one_still_names_it(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    key = f"teacher/{owner}/shared/mark_scheme.pdf"
    expired = _paper(sm, owner, None, key, deleted_at=EXPIRED)
    live = _paper(sm, owner, None, key)
    _store(storage, sm, expired, live)

    assert _purge(sm, storage) == 1

    assert storage.holds(key)
    assert not _gone(sm, TeacherPaper, live)


def test_a_student_upload_beside_the_key_keeps_it(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    """``uploads`` reads ``<dirname(storage_path)>/mark_scheme.pdf`` as its own scheme."""
    key = f"teacher/{owner}/shared/mark_scheme.pdf"
    paper = _paper(sm, owner, None, key, deleted_at=EXPIRED)
    upload_path = f"teacher/{owner}/shared/scan.pdf"
    assert sibling_scheme_key(upload_path) == key
    with sm.begin() as session:
        session.add(
            Upload(
                id=uuid.uuid4(),
                user_id=owner,
                storage_path=upload_path,
                idempotency_key=f"scan-{uuid.uuid4()}",
            )
        )
    _store(storage, sm, paper)

    assert _purge(sm, storage) == 1

    assert storage.holds(key)


def test_a_soft_deleted_upload_beside_the_key_keeps_it(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    key = f"teacher/{owner}/shared/mark_scheme.pdf"
    paper = _paper(sm, owner, None, key, deleted_at=EXPIRED)
    with sm.begin() as session:
        session.add(
            Upload(
                id=uuid.uuid4(),
                user_id=owner,
                storage_path=f"teacher/{owner}/shared/scan.pdf",
                deleted_at=INSIDE_WINDOW,
            )
        )
    _store(storage, sm, paper)

    assert _purge(sm, storage) == 1

    assert storage.holds(key)


def test_a_batchless_paper_whose_scheme_nobody_else_names_loses_it(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    pid = uuid.uuid4()
    key = f"teacher/{owner}/{pid.hex}/mark_scheme.pdf"
    paper = _paper(sm, owner, None, key, deleted_at=EXPIRED)
    _store(storage, sm, paper)

    assert _purge(sm, storage) == 1

    assert not storage.holds(key)
    assert _gone(sm, TeacherPaper, paper)


# -- failures keep the rows for the next pass -----------------------------------------------------


def test_a_failed_scheme_delete_keeps_the_last_paper_and_the_batch_for_the_next_pass(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    only = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    assert key is not None

    class FailsOnTheScheme(RecordingStorage):
        def delete(self, bucket: str, object_path: str) -> None:
            if object_path == key:
                raise ExternalServiceError("GCS unavailable")
            super().delete(bucket, object_path)

    broken = FailsOnTheScheme()
    _store(broken, sm, only)

    assert _purge(sm, broken) == 0
    assert not _gone(sm, TeacherPaper, only)
    assert not _gone(sm, TeacherUploadBatch, batch)
    assert broken.holds(key)

    healthy = RecordingStorage()
    _store(healthy, sm, only)
    assert _purge(sm, healthy) == 1
    assert not healthy.holds(key)
    assert _gone(sm, TeacherUploadBatch, batch)


def test_a_storage_failure_on_the_scan_keeps_everything(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    only = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    storage = FailingStorage()
    _store(storage, sm, only)

    assert _purge(sm, storage) == 0

    assert not _gone(sm, TeacherPaper, only)
    assert not _gone(sm, TeacherUploadBatch, batch)


# -- a concurrent insert that reuses the key -----------------------------------------------------


def _insert_into(
    sm: sessionmaker[Session], owner: uuid.UUID, batch: uuid.UUID, key: str | None
) -> None:
    """One paper inserted into ``batch`` by another connection; gives up after 300 ms."""
    pid = uuid.uuid4()
    with sm.begin() as session:
        session.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
        session.add(
            TeacherPaper(
                id=pid,
                uploaded_by=owner,
                batch_id=batch,
                storage_path=f"teacher/{owner}/{pid.hex}/scan.pdf",
                scheme_storage_path=key,
                original_filename="late.pdf",
                status=UploadStatus.pending,
            )
        )


def test_an_insert_into_the_batch_cannot_slip_in_while_its_scheme_is_deleted(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    only = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    assert key is not None
    outcome: list[str] = []

    def on_delete(_bucket: str, path: str) -> None:
        if path != key:
            return
        try:
            _insert_into(sm, owner, batch, key)
        except OperationalError:
            outcome.append(
                "blocked"
            )  # the purge holds the batch row; the insert waits, then times out
        else:
            outcome.append("inserted")

    storage = RecordingStorage(on_delete=on_delete)
    _store(storage, sm, only)

    assert _purge(sm, storage) == 1

    assert outcome == ["blocked"]
    assert _gone(sm, TeacherUploadBatch, batch)
    # Once the batch is gone, a late insert is refused outright (no paper names a deleted key).
    with pytest.raises(IntegrityError):
        _insert_into(sm, owner, batch, key)


def test_a_paper_inserted_into_the_batch_before_the_purge_keeps_the_scheme(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    expired = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    _store(storage, sm, expired)
    assert key is not None
    late = _paper(sm, owner, batch, key)  # a late sibling, in the batch before the purge locks it

    assert _purge(sm, storage) == 1

    assert not _gone(sm, TeacherPaper, late)
    assert storage.holds(key)
    assert not _gone(sm, TeacherUploadBatch, batch)


def test_an_unexpected_change_between_the_phases_is_logged_and_nothing_else_is_deleted(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    """A sibling that appears after the scan is gone: the row stays and the error is logged."""
    batch, key = _batch(sm, owner)
    only = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    assert key is not None

    def on_delete(_bucket: str, _path: str) -> None:
        # Runs while the first scan is being deleted, with no lock held by the purge.
        with sm.begin() as session:
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == only)
                .values(deleted_at=None)  # a restore that should not be possible, but is
                .execution_options(**{INCLUDE_DELETED: True})
            )

    storage = RecordingStorage(on_delete=on_delete)
    _store(storage, sm, only)

    with capture_logs() as logs:
        assert _purge(sm, storage) == 0

    assert not _gone(sm, TeacherPaper, only)
    assert not _gone(sm, TeacherUploadBatch, batch)
    assert storage.holds(key)
    assert any(e["event"] == "purge_teacher_paper_changed_after_object_delete" for e in logs)


# -- a batch that never received a paper (retention amendment) -------------------------------------


def _hold_scheme(storage: RecordingStorage, key: str | None) -> None:
    assert key is not None
    storage.upload(BUCKET, key, b"scheme", "application/pdf")


def test_a_paperless_batch_past_the_cutoff_goes_with_its_scheme(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner, created_at=EXPIRED)
    _hold_scheme(storage, key)

    assert _purge(sm, storage) == 0  # no paper was removed; the batch sweep is its own count

    assert _gone(sm, TeacherUploadBatch, batch)
    assert not storage.holds(key or "")
    assert storage.deleted == [(BUCKET, key)]


def test_a_recent_paperless_batch_is_kept_with_its_scheme(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    """An upload may still be on its way: only a batch older than the cutoff is abandoned."""
    batch, key = _batch(sm, owner, created_at=INSIDE_WINDOW)
    _hold_scheme(storage, key)

    _purge(sm, storage)

    assert not _gone(sm, TeacherUploadBatch, batch)
    assert storage.holds(key or "")
    assert storage.deleted == []


def test_a_paperless_batch_without_a_scheme_loses_only_its_row(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, _ = _batch(sm, owner, scheme=False, created_at=EXPIRED)

    _purge(sm, storage)

    assert _gone(sm, TeacherUploadBatch, batch)
    assert storage.deleted == []


def test_an_old_batch_with_a_live_paper_is_kept(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner, created_at=EXPIRED)
    live = _paper(sm, owner, batch, key)
    _store(storage, sm, live)

    _purge(sm, storage)

    assert not _gone(sm, TeacherUploadBatch, batch)
    assert not _gone(sm, TeacherPaper, live)
    assert storage.holds(key or "")


def test_an_old_batch_whose_only_paper_is_soft_deleted_inside_the_window_is_kept(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    """A soft-deleted paper is still a row: it can be restored, and it names the scheme."""
    batch, key = _batch(sm, owner, created_at=EXPIRED)
    recent = _paper(sm, owner, batch, key, deleted_at=INSIDE_WINDOW)
    _store(storage, sm, recent)

    _purge(sm, storage)

    assert not _gone(sm, TeacherUploadBatch, batch)
    assert not _gone(sm, TeacherPaper, recent)
    assert storage.holds(key or "")
    assert (BUCKET, key) not in storage.deleted


def test_a_paperless_batchs_scheme_is_kept_while_another_row_names_the_key(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    """The paper path's "nothing else names the key" rule: the row goes, the object stays."""
    batch, key = _batch(sm, owner, created_at=EXPIRED)
    elsewhere = _paper(sm, owner, None, key)  # a batchless paper that names the batch's key
    _store(storage, sm, elsewhere)

    _purge(sm, storage)

    assert _gone(sm, TeacherUploadBatch, batch)
    assert not _gone(sm, TeacherPaper, elsewhere)
    assert storage.holds(key or "")
    assert (BUCKET, key) not in storage.deleted


def test_a_failed_scheme_delete_keeps_the_paperless_batch_for_the_next_pass(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner, created_at=EXPIRED)

    class FailsOnTheScheme(RecordingStorage):
        def delete(self, bucket: str, object_path: str) -> None:
            if object_path == key:
                raise ExternalServiceError("GCS unavailable")
            super().delete(bucket, object_path)

    broken = FailsOnTheScheme()
    _hold_scheme(broken, key)

    with capture_logs() as logs:
        _purge(sm, broken)

    assert not _gone(sm, TeacherUploadBatch, batch)
    assert broken.holds(key or "")
    assert any(e["event"] == "purge_teacher_object_delete_failed" for e in logs)

    healthy = RecordingStorage()
    _hold_scheme(healthy, key)
    _purge(sm, healthy)
    assert _gone(sm, TeacherUploadBatch, batch)
    assert not healthy.holds(key or "")


def test_an_insert_into_a_paperless_batch_cannot_slip_in_while_its_scheme_is_deleted(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner, created_at=EXPIRED)
    outcome: list[str] = []

    def on_delete(_bucket: str, path: str) -> None:
        if path != key:
            return
        try:
            _insert_into(sm, owner, batch, key)
        except OperationalError:
            outcome.append("blocked")  # the purge holds the batch row, so the insert waits
        else:
            outcome.append("inserted")

    storage = RecordingStorage(on_delete=on_delete)
    _hold_scheme(storage, key)

    _purge(sm, storage)

    assert outcome == ["blocked"]
    assert _gone(sm, TeacherUploadBatch, batch)
    with pytest.raises(IntegrityError):
        _insert_into(sm, owner, batch, key)


def test_a_batch_that_got_a_paper_after_it_was_picked_is_not_purged(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    """The candidate list is stale by the time the lock is taken: the paper check is redone."""
    from lemely.web import purge

    batch, key = _batch(sm, owner, created_at=EXPIRED)
    late = _paper(sm, owner, batch, key)
    _store(storage, sm, late)

    assert purge._purge_empty_batch(sm, storage, BUCKET, batch, NOW - timedelta(days=1)) is False

    assert not _gone(sm, TeacherUploadBatch, batch)
    assert not _gone(sm, TeacherPaper, late)  # the batch FK cascades: deleting it would take this
    assert storage.holds(key or "")
    assert storage.deleted == []


def test_a_batch_whose_paper_was_soft_deleted_after_it_was_picked_is_not_purged(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    """The paper check under the lock counts a soft-deleted row too: it can be restored."""
    from lemely.web import purge

    batch, key = _batch(sm, owner, created_at=EXPIRED)
    recent = _paper(sm, owner, batch, key, deleted_at=INSIDE_WINDOW)
    _store(storage, sm, recent)

    assert purge._purge_empty_batch(sm, storage, BUCKET, batch, NOW - timedelta(days=1)) is False

    assert not _gone(sm, TeacherUploadBatch, batch)
    assert not _gone(sm, TeacherPaper, recent)
    assert storage.holds(key or "")
    assert storage.deleted == []


def test_the_paperless_sweep_respects_the_pass_limit(
    sm: sessionmaker[Session], storage: RecordingStorage, owner: uuid.UUID
) -> None:
    first, _ = _batch(sm, owner, scheme=False, created_at=EXPIRED)
    second, _ = _batch(sm, owner, scheme=False, created_at=EXPIRED + timedelta(seconds=1))

    _purge(sm, storage, limit=1)
    assert _gone(sm, TeacherUploadBatch, first)
    assert not _gone(sm, TeacherUploadBatch, second)

    _purge(sm, storage, limit=1)
    assert _gone(sm, TeacherUploadBatch, second)
