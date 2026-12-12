"""Missing pages B8 slice S5: purge and the deleted list for an upload with no attempt (v17 §5.2).

The pinned purge nominates deleted *attempts* only, so an upload deleted with no attempt (the new
upload-addressed delete) would never be purged. It now also nominates uploads with
``deleted_at <= cutoff`` and no attempt row, takes the existing upload-then-attempts lock, decides
under it before any object is touched and decides again before the row goes. Objects (scan and
scheme file) go first, then the upload row, and the feature rows (generations, publications,
scheme versions) go with it through their foreign keys.

Every read-back is a fresh session with deleted rows included.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
import structlog.testing

from lemely.core.deletion import PURGE_GRACE, RETENTION_DAYS
from lemely.db.deletion_repo import PaperDeletionService
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import MarkingGeneration, ResultPublication, UploadSchemeVersion
from lemely.runtime.errors import ExternalServiceError
from lemely.web import purge as purge_module
from lemely.web.purge import purge_expired_papers
from tests.mp_s5_support import (
    UploadWorld,
    count_rows,
    generation,
    now,
    progress_row,
    seed_attempt,
    throwaway_database,
    upload_row,
    upload_world,
)
from tests.storage_fakes import FakeStorageBackend

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.orm import Session, sessionmaker

BUCKET = "lemely-uploads-test"
_EXPIRED = timedelta(days=RETENTION_DAYS + 2)


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    with throwaway_database() as maker:
        yield maker


class Storage(FakeStorageBackend):
    """The shared fake, recording deletes and optionally running a hook before each one."""

    def __init__(self, on_delete: Callable[[], None] | None = None) -> None:
        super().__init__()
        self.deleted: list[str] = []
        self._on_delete = on_delete

    def delete(self, bucket: str, object_path: str) -> None:
        if self._on_delete is not None:
            self._on_delete()
        self.deleted.append(object_path)
        super().delete(bucket, object_path)

    def holds(self, object_path: str) -> bool:
        try:
            self.download(BUCKET, object_path)
        except KeyError:
            return False
        return True


class FailingStorage(Storage):
    def delete(self, bucket: str, object_path: str) -> None:
        raise ExternalServiceError(f"GCS unavailable deleting {bucket}/{object_path}")


def _scheme_path(upload_path: str) -> str:
    return upload_path.rsplit("/", 1)[0] + "/mark_scheme.pdf"


def _expired_upload(
    sm: sessionmaker[Session], storage: Storage, *, age: timedelta = _EXPIRED
) -> UploadWorld:
    """A no-attempt upload deleted ``age`` ago, with a result, a scheme version and its objects."""
    w = upload_world(sm)
    generation(sm, upload=w.upload, state="draft", number=2, lane="side")
    path = upload_row(sm, w.upload).storage_path
    storage.upload(BUCKET, path, b"scan", "application/pdf")
    storage.upload(BUCKET, _scheme_path(path), b"scheme", "application/pdf")
    service = PaperDeletionService(sm)
    service.delete_upload(str(w.owner), str(w.upload))
    stamp = now() - age
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == w.upload).values(deleted_at=stamp))
        session.execute(
            sa.update(ResultPublication)
            .where(ResultPublication.upload_id == w.upload)
            .values(retired_at=stamp)
        )
    return w


def _purge(sm: sessionmaker[Session], storage: Storage, **kw: object) -> int:
    return purge_expired_papers(sm, storage, BUCKET, **kw)  # type: ignore[arg-type]


def _feature_rows(sm: sessionmaker[Session], w: UploadWorld) -> tuple[int, int, int]:
    return (
        count_rows(sm, MarkingGeneration, upload_id=w.upload),
        count_rows(sm, ResultPublication, upload_id=w.upload),
        count_rows(sm, UploadSchemeVersion, upload_id=w.upload),
    )


def _present(sm: sessionmaker[Session], w: UploadWorld) -> bool:
    return count_rows(sm, Upload, id=w.upload) == 1


def test_an_expired_no_attempt_upload_loses_its_objects_row_and_feature_rows(
    sm: sessionmaker[Session],
) -> None:
    storage = Storage()
    w = _expired_upload(sm, storage)
    path = upload_row(sm, w.upload).storage_path
    assert all(n > 0 for n in _feature_rows(sm, w))  # the fixture does carry each kind of row
    assert _purge(sm, storage) >= 1
    assert not storage.holds(path)
    assert not storage.holds(_scheme_path(path))
    assert not _present(sm, w)
    assert _feature_rows(sm, w) == (0, 0, 0)


def test_a_purged_upload_takes_its_marking_progress_row_with_it(sm: sessionmaker[Session]) -> None:
    """The progress row has no foreign key and must be removed with the upload."""
    storage = Storage()
    w = _expired_upload(sm, storage)
    assert progress_row(sm, w.upload) is not None  # the fixture does carry one
    assert _purge(sm, storage) >= 1
    assert not _present(sm, w)
    assert progress_row(sm, w.upload) is None


def test_a_purged_attempt_upload_takes_its_marking_progress_row_with_it(
    sm: sessionmaker[Session],
) -> None:
    storage = Storage()
    w = _expired_attempt_upload(sm, storage, age=_EXPIRED)
    assert progress_row(sm, w.upload) is not None
    _hold_back_every_other_deleted_row(sm, [w.upload])
    assert _purge(sm, storage) >= 1
    assert not _present(sm, w)
    assert progress_row(sm, w.upload) is None


def test_a_purge_leaves_a_progress_row_that_belongs_to_a_teacher_paper(
    sm: sessionmaker[Session],
) -> None:
    """A progress id names an upload or a teacher paper: only a student row is the upload's."""
    storage = Storage()
    w = _expired_upload(sm, storage)
    with sm.begin() as session:
        session.execute(
            sa.update(MarkingProgress)
            .where(MarkingProgress.paper_id == w.upload)
            .values(owner_kind="teacher")
        )
    assert _purge(sm, storage) >= 1
    assert not _present(sm, w)
    kept = progress_row(sm, w.upload)
    assert kept is not None
    assert kept.owner_kind == "teacher"


def test_the_scan_object_goes_before_the_row(sm: sessionmaker[Session]) -> None:
    storage = Storage()
    w = _expired_upload(sm, storage)
    seen: list[bool] = []
    storage._on_delete = lambda: seen.append(_present(sm, w))
    _purge(sm, storage)
    assert seen
    assert all(seen)  # the row was still there for every object delete


def test_a_storage_failure_leaves_every_row_for_the_next_pass(sm: sessionmaker[Session]) -> None:
    storage = Storage()
    w = _expired_upload(sm, storage)
    assert _purge(sm, FailingStorage()) == 0
    assert _present(sm, w)
    assert all(n > 0 for n in _feature_rows(sm, w))
    assert progress_row(sm, w.upload) is not None
    assert _purge(sm, storage) >= 1  # the next pass takes it
    assert not _present(sm, w)


def test_purging_twice_is_a_no_op(sm: sessionmaker[Session]) -> None:
    storage = Storage()
    w = _expired_upload(sm, storage)
    first = _purge(sm, storage)
    assert first >= 1
    assert _purge(sm, storage) == 0
    assert not _present(sm, w)


def test_an_upload_inside_the_window_is_untouched_listed_and_restorable(
    sm: sessionmaker[Session],
) -> None:
    storage = Storage()
    w = _expired_upload(sm, storage, age=timedelta(days=1))
    path = upload_row(sm, w.upload).storage_path
    _purge(sm, storage)
    assert storage.holds(path)
    assert _present(sm, w)
    service = PaperDeletionService(sm)
    assert [r.upload_id for r in service.list_deleted_uploads(str(w.owner))] == [w.upload]
    service.restore_upload(str(w.owner), str(w.upload), current_input_revision="rev")
    assert upload_row(sm, w.upload).deleted_at is None


def test_an_upload_inside_the_grace_gap_is_untouched(sm: sessionmaker[Session]) -> None:
    storage = Storage()
    w = _expired_upload(sm, storage, age=timedelta(days=RETENTION_DAYS) + PURGE_GRACE / 2)
    _purge(sm, storage)
    assert _present(sm, w)


def test_a_live_upload_with_no_attempt_is_untouched(sm: sessionmaker[Session]) -> None:
    storage = Storage()
    w = upload_world(sm)
    path = upload_row(sm, w.upload).storage_path
    storage.upload(BUCKET, path, b"scan", "application/pdf")
    _purge(sm, storage)
    assert storage.holds(path)
    assert _present(sm, w)


def test_a_deleted_upload_with_a_live_attempt_is_untouched(sm: sessionmaker[Session]) -> None:
    """Never cascade past a live attempt: the invariant holds even for a hand-broken row."""
    storage = Storage()
    w = _expired_upload(sm, storage)
    seed_attempt(sm, w.owner, w.upload)
    path = upload_row(sm, w.upload).storage_path
    _purge(sm, storage)
    assert storage.holds(path)
    assert _present(sm, w)
    assert all(n > 0 for n in _feature_rows(sm, w))


def test_an_upload_restored_between_nomination_and_lock_is_untouched(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = Storage()
    w = _expired_upload(sm, storage)
    path = upload_row(sm, w.upload).storage_path
    real = purge_module._candidates

    def nominate_then_restore(*args: object, **kw: object):
        nominated = real(*args, **kw)  # type: ignore[arg-type]
        with sm.begin() as session:
            session.execute(sa.update(Upload).where(Upload.id == w.upload).values(deleted_at=None))
        return nominated

    monkeypatch.setattr(purge_module, "_candidates", nominate_then_restore)
    _purge(sm, storage)
    assert storage.holds(path)
    assert storage.deleted == []
    assert _present(sm, w)
    assert all(n > 0 for n in _feature_rows(sm, w))


def test_an_upload_restored_after_its_objects_go_keeps_its_row_and_logs_it(
    sm: sessionmaker[Session],
) -> None:
    """The decision is taken again before the row (v17 §5.2): a restore in between wins."""

    def restore() -> None:
        with sm.begin() as session:
            session.execute(sa.update(Upload).where(Upload.id == w.upload).values(deleted_at=None))

    storage = Storage(on_delete=restore)
    w = _expired_upload(sm, storage)
    with structlog.testing.capture_logs() as logs:
        assert _purge(sm, storage) == 0
    assert _present(sm, w)
    assert all(n > 0 for n in _feature_rows(sm, w))
    assert progress_row(sm, w.upload) is not None
    assert any(e["event"] == "purge_paper_changed_after_object_delete" for e in logs)


def test_an_attempt_added_after_the_objects_go_keeps_the_row(sm: sessionmaker[Session]) -> None:
    def add_attempt() -> None:
        if not added:
            added.append(seed_attempt(sm, w.owner, w.upload))

    added: list[uuid.UUID] = []
    storage = Storage(on_delete=add_attempt)
    w = _expired_upload(sm, storage)
    assert _purge(sm, storage) == 0
    assert _present(sm, w)
    assert all(n > 0 for n in _feature_rows(sm, w))


def _expired_attempt_upload(
    sm: sessionmaker[Session], storage: Storage, *, age: timedelta
) -> UploadWorld:
    """An upload deleted through its attempt ``age`` ago: the purge's existing kind of candidate."""
    w = upload_world(sm, publish=False)
    attempt = seed_attempt(sm, w.owner, w.upload)
    path = upload_row(sm, w.upload).storage_path
    storage.upload(BUCKET, path, b"scan", "application/pdf")
    PaperDeletionService(sm).delete(str(w.owner), str(attempt))
    stamp = now() - age
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == w.upload).values(deleted_at=stamp))
        session.execute(sa.update(Attempt).where(Attempt.id == attempt).values(deleted_at=stamp))
    return w


def _hold_back_every_other_deleted_row(sm: sessionmaker[Session], keep: list[uuid.UUID]) -> None:
    """Other tests' leftovers are older or newer than the rows under test: make them recent."""
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.deleted_at.is_not(None), Upload.id.not_in(keep))
            .values(deleted_at=now())
        )
        session.execute(
            sa.update(Attempt)
            .where(Attempt.deleted_at.is_not(None), Attempt.upload_id.not_in(keep))
            .values(deleted_at=now())
        )


def test_no_attempt_uploads_go_oldest_first_within_the_limit(sm: sessionmaker[Session]) -> None:
    storage = Storage()
    oldest = _expired_upload(sm, storage, age=timedelta(days=RETENTION_DAYS + 9))
    middle = _expired_upload(sm, storage, age=timedelta(days=RETENTION_DAYS + 5))
    newest = _expired_upload(sm, storage, age=timedelta(days=RETENTION_DAYS + 3))
    _hold_back_every_other_deleted_row(sm, [oldest.upload, middle.upload, newest.upload])
    assert _purge(sm, storage, limit=2) == 2
    assert not _present(sm, oldest)
    assert not _present(sm, middle)
    assert _present(sm, newest)


def test_both_kinds_of_candidate_share_one_limit_oldest_first(sm: sessionmaker[Session]) -> None:
    """Each kind alone fits the limit, so only the merge decides which two go: the two oldest."""
    storage = Storage()
    oldest = _expired_attempt_upload(sm, storage, age=timedelta(days=RETENTION_DAYS + 9))
    middle = _expired_upload(sm, storage, age=timedelta(days=RETENTION_DAYS + 5))
    newest = _expired_upload(sm, storage, age=timedelta(days=RETENTION_DAYS + 3))
    _hold_back_every_other_deleted_row(sm, [oldest.upload, middle.upload, newest.upload])
    assert _purge(sm, storage, limit=2) == 2
    assert not _present(sm, oldest)
    assert not _present(sm, middle)
    assert _present(sm, newest)
