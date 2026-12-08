"""PR #385 review round: a purge closes a batch to uploads before it deletes the batch scheme.

The scheme object is deleted under the batch lock, but a lock does not outlive a rollback: if
the row delete (or the commit) then fails, an open batch whose scheme is gone would take the
next upload. The batch is closed in a commit of its own first, so the failure leaves a closed
batch the next pass finishes. Real Postgres (migrated throwaway database).
"""

from __future__ import annotations

# Imported pytest fixtures have the same names as test parameters.
# ruff: noqa: F811
import uuid
from typing import TYPE_CHECKING

from sqlalchemy.exc import OperationalError

from lemely.db.models import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.upload_batch_repo import BatchReleasedError, UploadBatchRepository
from tests.test_purge_batch_scheme import (  # noqa: F401
    BUCKET,
    EXPIRED,
    _batch,
    _gone,
    _hold_scheme,
    _paper,
    _purge,
    _store,
    owner,
    sm,
    storage,
)
from tests.test_purge_job import RecordingStorage

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


class DeletesThenTheDatabaseFails(RecordingStorage):
    """The scheme object really goes, then the surrounding transaction fails (rolls back)."""

    def __init__(self, key: str) -> None:
        super().__init__()
        self._key = key

    def delete(self, bucket: str, object_path: str) -> None:
        super().delete(bucket, object_path)
        if object_path == self._key:
            raise OperationalError("DELETE", {}, Exception("connection lost"))


def _closed_to_uploads(sm: sessionmaker[Session], batch: uuid.UUID, owner: uuid.UUID) -> bool:
    try:
        UploadBatchRepository(sm).get_for_upload(batch, actor_id=owner)
    except BatchReleasedError:
        return True
    return False


def test_a_paperless_batch_stays_closed_when_its_row_delete_fails_after_the_scheme_went(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner, created_at=EXPIRED)
    assert key is not None
    broken = DeletesThenTheDatabaseFails(key)
    _hold_scheme(broken, key)

    _purge(sm, broken)

    assert not _gone(sm, TeacherUploadBatch, batch)  # the row delete rolled back
    assert not broken.holds(key)
    assert _closed_to_uploads(sm, batch, owner)

    healthy = RecordingStorage()
    _purge(sm, healthy)  # the next pass finishes what the failed one began
    assert _gone(sm, TeacherUploadBatch, batch)


def test_the_last_papers_batch_stays_closed_when_its_row_delete_fails_after_the_scheme_went(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    batch, key = _batch(sm, owner)
    only = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    assert key is not None
    broken = DeletesThenTheDatabaseFails(key)
    _store(broken, sm, only)

    assert _purge(sm, broken) == 0

    assert not _gone(sm, TeacherPaper, only)
    assert not _gone(sm, TeacherUploadBatch, batch)
    assert not broken.holds(key)
    assert _closed_to_uploads(sm, batch, owner)

    healthy = RecordingStorage()
    _store(healthy, sm, only)
    assert _purge(sm, healthy) == 1
    assert _gone(sm, TeacherUploadBatch, batch)


def test_a_batch_that_keeps_its_scheme_is_not_closed_by_a_purge(
    sm: sessionmaker[Session], owner: uuid.UUID
) -> None:
    """Only a purge that is about to delete the scheme closes the batch."""
    batch, key = _batch(sm, owner)
    expired = _paper(sm, owner, batch, key, deleted_at=EXPIRED)
    live = _paper(sm, owner, batch, key)
    storage = RecordingStorage()
    _store(storage, sm, expired, live)

    assert _purge(sm, storage) == 1

    assert not _closed_to_uploads(sm, batch, owner)
    assert storage.holds(key or "")
