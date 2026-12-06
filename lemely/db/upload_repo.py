"""Student upload persistence for the self-mark flow (P2.1).

A student's scan (+ optional mark scheme) is uploaded to object storage
(:mod:`lemely.io.storage` — Google Cloud Storage in a deployment) by the
router (P2.5); this repository owns the :class:`~lemely.db.models.attempts.Upload`
row that records its storage object key, ownership, and processing status.
``storage_path`` holds the Storage object key, not a local filesystem path.
Ownership is always
keyed on the authenticated ``user_id`` — :meth:`get_owned_upload` returns
``None`` for an upload owned by anyone else, so the ``/correct`` endpoint can 404
a foreign paper before streaming.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import structlog
from pydantic import ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError

from lemely.core.schemas import ExamMetadata
from lemely.db.attempt_repo import UPLOAD_DELETED_MESSAGE, UploadDeletedError
from lemely.db.history_repo import parse_user_id
from lemely.db.marking_progress_repo import begin_attempt_statement
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.models.marking import MarkingProgress

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

log = structlog.get_logger(__name__)

#: How long a submitted ``Idempotency-Key`` still dedupes a retry. Enforced
#: above ``ux_uploads_user_idempotency`` (migration 0036), which has no time
#: bound of its own — see :meth:`StudentUploadRepository.create_upload`.
IDEMPOTENCY_KEY_WINDOW = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class OwnedUpload:
    """A detached snapshot of the upload fields the correct flow needs.

    Returned instead of a live ORM object so callers never touch an expired /
    session-bound instance after the session has closed.
    """

    id: uuid.UUID
    storage_path: str
    original_filename: str | None


@dataclass(frozen=True, slots=True)
class UploadRun:
    """A detached snapshot of what a *reader* needs to know about an upload.

    Distinct from :class:`OwnedUpload`, which carries what the marking pipeline
    needs to *do the work* (a storage key). This carries what a student's screen
    needs to answer "what is happening to my paper" after the browser that
    started the run has gone away.

    ``started_at`` is the row's ``updated_at``, the run clock. While the status is
    ``processing`` it is the moment the current run began: every run is admitted by
    :meth:`StudentUploadRepository.claim_run`, which writes ``processing`` and stamps the
    clock, and :meth:`StudentUploadRepository.set_status` restamps it the same way even
    when the row already read ``processing`` (a retry of a run that died).
    Metadata writes leave it alone (:data:`_KEEP_RUN_CLOCK`). It is meaningless for the
    other three states and is not read for them.
    """

    id: uuid.UUID
    status: UploadStatus
    original_filename: str | None
    started_at: datetime


@dataclass(frozen=True, slots=True)
class UploadDetail:
    """What the marking routes read about one owned upload."""

    id: uuid.UUID
    status: UploadStatus
    original_filename: str | None
    content_type: str | None
    storage_path: str
    metadata: ExamMetadata | None
    updated_at: datetime


class StudentUploadRepository:
    """CRUD for a student's :class:`Upload` rows, scoped to the owning user."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Bind the repository to a ``sessionmaker`` (one op = one transaction)."""
        self._sm = session_factory

    def create_upload(
        self,
        *,
        user_id: str,
        storage_path: str,
        original_filename: str | None,
        content_type: str | None,
        byte_size: int | None,
        upload_id: uuid.UUID | None = None,
        idempotency_key: str | None = None,
        page_crops: list[dict[str, object]] | None = None,
    ) -> uuid.UUID:
        """Insert a pending :class:`Upload` and return its id.

        ``page_crops`` (the per-page crops a phone capture produced) and the page count they
        imply are written in the same insert, so an upload never exists without them: a retry
        that finds the row by its idempotency key gets the winner's crops, never none.

        When ``upload_id`` is supplied it becomes the row's primary key (so the
        router can pre-generate the id, namespace the on-disk directory by it,
        and keep paperId == upload id); otherwise the DB assigns one.

        ``idempotency_key``, when given, is enforced unique per user by
        ``ux_uploads_user_idempotency`` (migration 0036). The router's own
        :meth:`find_by_idempotency_key` pre-check already excludes a match
        older than :data:`IDEMPOTENCY_KEY_WINDOW`, so an ``IntegrityError``
        reaching this insert is one of three things: a genuine concurrent
        duplicate of *this* request, still inside the window (hand back its
        id — closes the race two callers racing with the same key can hit,
        since both can miss the pre-check and both reach here, but only one
        insert can win the unique index); a stale key surviving from a
        prior, now-expired upload, which is released and the insert retried
        once so this upload gets its own new row (and, if a *second*
        concurrent request wins that retry, resolved the same way as the
        first case rather than left to raise); or an unrelated constraint
        violation with nothing to do with the idempotency key, which is
        re-raised as-is.

        Callers that write to another system before calling this (e.g. the
        router uploads the scan to object storage first) must compare the
        returned id against the ``upload_id`` they passed in: a mismatch
        means this call lost an idempotency race and returned an *existing*
        row's id — whatever the caller wrote under its own ``upload_id`` is
        now unreferenced by any row and must be cleaned up.
        """
        owner = parse_user_id(user_id)

        def _new_row() -> Upload:
            row = Upload(
                user_id=owner,
                storage_path=storage_path,
                original_filename=original_filename,
                content_type=content_type,
                byte_size=byte_size,
                status=UploadStatus.pending,
                idempotency_key=idempotency_key,
            )
            if page_crops:
                row.page_crops = page_crops
                row.page_count = len(page_crops)
            if upload_id is not None:
                row.id = upload_id
            return row

        try:
            with self._sm.begin() as session:
                row = _new_row()
                session.add(row)
                session.flush()
                return row.id
        except IntegrityError:
            if idempotency_key is None:
                raise
            since = datetime.now(UTC) - IDEMPOTENCY_KEY_WINDOW
            existing = self.find_by_idempotency_key(
                user_id=user_id, key=idempotency_key, since=since
            )
            if existing is not None:
                return existing.id
            if not self._idempotency_key_row_exists(owner=owner, key=idempotency_key):
                # Nothing with this key exists at all, fresh or stale — this
                # IntegrityError is about a different constraint entirely
                # (e.g. an unrelated ``upload_id`` collision). Nulling a key
                # that was never the conflicting one would only retry into
                # the same failure; surface the real error instead.
                raise
            return self._retry_after_releasing_stale_key(
                owner=owner,
                idempotency_key=idempotency_key,
                user_id=user_id,
                new_row=_new_row,
                since=since,
            )

    def _idempotency_key_row_exists(self, *, owner: uuid.UUID, key: str) -> bool:
        """Whether any row — fresh or stale — currently holds ``key`` for ``owner``.

        Only a genuinely existing row justifies treating an ``IntegrityError``
        as the idempotency-key race handled by :meth:`create_upload`; anything
        else means the conflict came from an unrelated constraint.
        """
        stmt = (
            select(Upload.id).where(Upload.user_id == owner, Upload.idempotency_key == key).limit(1)
        )
        with self._sm() as session:
            return session.scalars(stmt).first() is not None

    def _retry_after_releasing_stale_key(
        self,
        *,
        owner: uuid.UUID,
        idempotency_key: str,
        user_id: str,
        new_row: Callable[[], Upload],
        since: datetime,
    ) -> uuid.UUID:
        """Null out a stale idempotency key and retry the insert once.

        Only rows older than ``since`` are released — a fresh row must never
        have its key erased here, or a concurrent winner's own future
        dedupe lookups would silently stop matching it.

        A second, concurrent request can win the same race between the
        moment this releases the key and the moment it retries its own
        insert: its retry then raises a second ``IntegrityError``, this
        time against a fresh row. That is resolved exactly like the first
        race above, rather than left to escape as an unhandled 500.
        """
        try:
            with self._sm.begin() as session:
                session.execute(
                    update(Upload)
                    .where(
                        Upload.user_id == owner,
                        Upload.idempotency_key == idempotency_key,
                        Upload.created_at < since,
                    )
                    .values(idempotency_key=None)
                )
                row = new_row()
                session.add(row)
                session.flush()
                return row.id
        except IntegrityError:
            existing = self.find_by_idempotency_key(
                user_id=user_id, key=idempotency_key, since=since
            )
            if existing is not None:
                return existing.id
            raise

    def find_by_idempotency_key(
        self, *, user_id: str, key: str, since: datetime
    ) -> OwnedUpload | None:
        """Return the caller-owned upload already stored under ``key``, if any.

        Only a row created at or after ``since`` counts as a match — the
        24h dedupe window is enforced here, not by the unique index, which
        has no time bound of its own (see :meth:`create_upload`).
        """
        owner = parse_user_id(user_id)
        stmt = (
            select(Upload)
            .where(
                Upload.user_id == owner,
                Upload.idempotency_key == key,
                Upload.created_at >= since,
            )
            .order_by(Upload.created_at.desc())
            .limit(1)
        )
        with self._sm() as session:
            upload = session.scalars(stmt).one_or_none()
            if upload is None:
                return None
            return OwnedUpload(
                id=upload.id,
                storage_path=upload.storage_path,
                original_filename=upload.original_filename,
            )

    def get_owned_upload(self, *, user_id: str, upload_id: str) -> OwnedUpload | None:
        """Return the caller-owned upload, or ``None`` if missing or foreign.

        Both a malformed ``upload_id`` and an upload owned by another user yield
        ``None`` so the caller responds with a uniform 404 (no ownership oracle).
        """
        owner = parse_user_id(user_id)
        try:
            target = uuid.UUID(upload_id)
        except (ValueError, AttributeError, TypeError):
            return None
        stmt = select(Upload).where(Upload.id == target, Upload.user_id == owner)
        with self._sm() as session:
            upload = session.scalars(stmt).one_or_none()
            if upload is None:
                return None
            return OwnedUpload(
                id=upload.id,
                storage_path=upload.storage_path,
                original_filename=upload.original_filename,
            )

    def get_detail(
        self, *, user_id: str, upload_id: str, log_invalid: bool = False
    ) -> UploadDetail | None:
        """The caller-owned upload's detail, or ``None`` (malformed or foreign: one 404).

        Stored metadata that no longer validates reads as ``None``: a bad row must not
        turn every route that shows the paper into a 500. It is logged only when
        ``log_invalid`` is set, which the paper check's write paths (detect, choose)
        do. The progress routes read this every second per open stream and leave it
        off, or one bad row would log on every poll.
        """
        owner = parse_user_id(user_id)
        try:
            target = uuid.UUID(upload_id)
        except (ValueError, AttributeError, TypeError):
            return None
        stmt = select(Upload).where(Upload.id == target, Upload.user_id == owner)
        with self._sm() as session:
            upload = session.scalars(stmt).one_or_none()
            if upload is None:
                return None
            return UploadDetail(
                id=upload.id,
                status=upload.status,
                original_filename=upload.original_filename,
                content_type=upload.content_type,
                storage_path=upload.storage_path,
                metadata=_valid_metadata(upload.id, upload.metadata_json, log_invalid=log_invalid),
                updated_at=upload.updated_at,
            )

    def get_run(self, *, user_id: str, upload_id: str) -> UploadRun | None:
        """Return the caller-owned upload's *run state*, or ``None`` if foreign.

        Same ownership and malformed-id handling as :meth:`get_owned_upload`,
        for the same reason: a uniform ``None`` gives the router one 404 to
        return and no ownership oracle.
        """
        owner = parse_user_id(user_id)
        try:
            target = uuid.UUID(upload_id)
        except (ValueError, AttributeError, TypeError):
            return None
        stmt = select(Upload).where(Upload.id == target, Upload.user_id == owner)
        with self._sm() as session:
            upload = session.scalars(stmt).one_or_none()
            return None if upload is None else _to_run(upload)

    def get_active_run(self, *, user_id: str) -> UploadRun | None:
        """Return this student's marking run that is still going, if any.

        ``processing`` only, deliberately — **not** ``pending``. A ``pending``
        upload is a scan that was stored and never marked, which is what a
        student produces every time they choose a file and then change their
        mind. Counting those as "still going" is how you get a queue depth that
        only ever grows; see the note on :meth:`set_status`.

        Ordered newest-first and limited to one. More than one row can be
        ``processing`` only if a previous run's process died before writing a
        terminal status, and in that case the newest is the one the student is
        actually waiting on; the older ones are stale and answer as such through
        :meth:`get_run`.
        """
        owner = parse_user_id(user_id)
        stmt = (
            select(Upload)
            .where(Upload.user_id == owner, Upload.status == UploadStatus.processing)
            .order_by(Upload.updated_at.desc())
            .limit(1)
        )
        with self._sm() as session:
            upload = session.scalars(stmt).one_or_none()
            return None if upload is None else _to_run(upload)

    def claim_run(self, upload_id: uuid.UUID, *, stale_after: timedelta) -> int | None:
        """Admit one marking run for this upload: its attempt number, or ``None`` if refused.

        An upload has at most one live run. A run is live while the upload is
        ``processing`` and its clock (``updated_at``) is no older than ``stale_after``;
        past that it is lost, and a retry may take over. Admission is one transaction:

        1. the progress row is locked ``FOR UPDATE`` (when it exists), the order every
           fenced writer takes, so an older run's fenced write cannot slip in between;
        2. one conditional ``UPDATE ... RETURNING`` moves the upload to ``processing``
           and restamps its clock, but only if no live run holds it. Both the stale check
           and the new stamp read ``clock_timestamp()``, not ``now()``: ``now()`` is the
           transaction's start, so a claim that waited on the lock in step 1 would admit
           itself with a lease that began before the wait and may already be stale. Two claims
           racing on one upload serialise on the row lock that ``UPDATE`` takes, and Postgres
           re-checks the condition against the winner's committed row, so the loser
           matches nothing;
        3. the progress row's attempt is raised (:func:`begin_attempt_statement`), which
           fences off every writer of an older run.

        All three commit together or not at all: a claim that fails leaves the upload
        and its progress exactly as they were.

        Raises:
            UploadDeletedError: the upload is gone or soft-deleted.
        """
        with self._sm.begin() as session:
            session.execute(
                select(MarkingProgress.paper_id)
                .where(MarkingProgress.paper_id == upload_id)
                .with_for_update()
            )
            admitted = session.execute(
                update(Upload)
                .where(
                    Upload.id == upload_id,
                    Upload.deleted_at.is_(None),
                    or_(
                        Upload.status != UploadStatus.processing,
                        Upload.updated_at < func.clock_timestamp() - stale_after,
                    ),
                )
                .values(status=UploadStatus.processing, updated_at=func.clock_timestamp())
                .returning(Upload.id)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
            if admitted is None:
                if session.get(Upload, upload_id) is None:
                    raise UploadDeletedError(UPLOAD_DELETED_MESSAGE)
                return None
            attempt = session.execute(
                begin_attempt_statement(upload_id, owner_kind="student", stage=None)
            ).scalar_one()
            return int(attempt)

    def set_status(
        self, upload_id: uuid.UUID, status: UploadStatus, *, run_attempt: int | None = None
    ) -> bool:
        """Update a single upload's processing status; ``True`` when it was written.

        ``updated_at`` moves with every status change (``TimestampMixin.onupdate``), and
        the write of :attr:`UploadStatus.processing` always restamps it, even when the
        row was already ``processing``, so it is the record of when *this* run started.
        That is what lets a reload find a run in flight without a new column or a job table.

        ``run_attempt`` is the attempt the calling run got from :meth:`claim_run` (or
        :meth:`MarkingProgressRepository.reset`), the atomic "this run is now the current
        one" step. Two runs can overlap on one upload (a run the claim judged lost may
        still be marking when its retry starts), and a run that has been superseded must
        not overwrite the current run's status. With it, the progress row is locked
        ``FOR UPDATE`` and the status is written only if that row still carries this
        attempt, all in one transaction: a claim committing at the same moment either
        lands first and this write is refused, or waits for this one. A missing row also
        refuses. ``None`` writes unconditionally: it is for callers outside a marking
        run. A marking run never writes without an attempt (it stops if its claim fails).
        """
        with self._sm.begin() as session:
            if run_attempt is not None and not _holds_current_run(session, upload_id, run_attempt):
                return False
            upload = session.get(Upload, upload_id)
            if upload is None:
                return False
            upload.status = status
            if status is UploadStatus.processing:
                # A retry of a run that died writes the status the row already holds, which
                # is no change and so no UPDATE: ``onupdate`` would never fire and the new
                # run would inherit the dead one's clock, reading as lost from its first
                # second. Assigning a SQL expression is always emitted.
                upload.updated_at = func.now()
            return True

    def get_metadata(self, upload_id: uuid.UUID) -> ExamMetadata | None:
        """The exam the paper check stored for this upload, if any.

        Stored metadata that no longer validates reads as ``None`` (logged), like
        :meth:`get_detail`: the caller detects again instead of failing.
        """
        with self._sm() as session:
            upload = session.get(Upload, upload_id)
            if upload is None:
                return None
            return _valid_metadata(upload.id, upload.metadata_json)

    def set_metadata(self, upload_id: uuid.UUID, metadata: ExamMetadata) -> None:
        """Store an exam for this upload, whatever its status.

        Unconditional: a student's choice goes through :meth:`set_exam_choice`, which refuses a
        paper a run holds. Leaves ``updated_at`` alone (see :data:`_KEEP_RUN_CLOCK`). A
        soft-deleted upload is skipped, like every ORM read of it (a Core UPDATE is not filtered).
        """
        with self._sm.begin() as session:
            session.execute(
                update(Upload)
                .where(Upload.id == upload_id, Upload.deleted_at.is_(None))
                .values(metadata_json=metadata.model_dump(mode="json"), **_KEEP_RUN_CLOCK)
                .execution_options(synchronize_session=False)
            )

    def set_metadata_if_unset(
        self, upload_id: uuid.UUID, metadata: ExamMetadata, *, run_attempt: int | None = None
    ) -> bool:
        """Store a *detected* exam only while none is set; ``True`` when it was written.

        The row is locked ``FOR UPDATE`` so this cannot interleave with a student's
        choice: a detection that finishes after "No, change it" must not undo it.
        Stored metadata that no longer validates counts as unset (not logged here: the
        caller's :meth:`get_detail` read already did). Leaves ``updated_at`` alone (see
        :data:`_KEEP_RUN_CLOCK`).

        ``run_attempt`` fences a marking run's own detection the way it fences
        :meth:`set_status`: the progress row is locked first (the order every fenced
        writer takes) and a run that is no longer the current attempt writes nothing,
        so a superseded run's late detection never lands on the run that replaced it.
        """
        with self._sm.begin() as session:
            if run_attempt is not None and not _holds_current_run(session, upload_id, run_attempt):
                return False
            upload = session.get(Upload, upload_id, with_for_update=True)
            if (
                upload is None
                or _valid_metadata(upload.id, upload.metadata_json, log_invalid=False) is not None
            ):
                return False
            session.execute(
                update(Upload)
                .where(Upload.id == upload_id, Upload.deleted_at.is_(None))
                .values(metadata_json=metadata.model_dump(mode="json"), **_KEEP_RUN_CLOCK)
                .execution_options(synchronize_session=False)
            )
            return True

    def run_while_idle(
        self, upload_id: uuid.UUID, *, stale_after: timedelta, action: Callable[[], None]
    ) -> bool:
        """Run ``action`` while no run can claim the paper; ``False`` if one already holds it.

        The upload row is locked ``FOR SHARE`` for the whole of ``action``, and :meth:`claim_run`
        takes a row lock to admit a run, so a claim made meanwhile waits for ``action`` to finish
        and then reads what it wrote, while a claim that committed first is seen here and refuses
        ``action`` (left unrun) before it touches anything. Refused for a marked (``complete``)
        paper and for a ``processing`` one not yet past ``stale_after`` (the window
        :meth:`claim_run` uses), or
        one that is soft-deleted. For work a run reads back (storing the student's own mark
        scheme): ``action`` is a blocking call that holds a connection and the lock for its
        duration, so keep it short and its own failure the caller's to handle.
        """
        with self._sm.begin() as session:
            idle = session.execute(
                select(Upload.id)
                .where(
                    Upload.id == upload_id,
                    Upload.deleted_at.is_(None),
                    Upload.status != UploadStatus.complete,
                    or_(
                        Upload.status != UploadStatus.processing,
                        Upload.updated_at < func.clock_timestamp() - stale_after,
                    ),
                )
                .with_for_update(read=True)
            ).scalar_one_or_none()
            if idle is None:
                return False
            action()
            return True

    def set_exam_choice(
        self, upload_id: uuid.UUID, metadata: ExamMetadata, *, stale_after: timedelta
    ) -> bool:
        """Store the exam a student chose, unless a live run holds the paper or it is marked.

        ``True`` when written. One conditional ``UPDATE``, serialised with :meth:`claim_run` on the
        upload row's lock: if the choice commits first, the run that claims next reads it; if the
        claim commits first, this matches nothing and returns ``False``, so a run never marks
        against an exam the student was then told they had changed. Refused for a marked
        (``complete``) paper and for a ``processing`` one not yet past ``stale_after`` (the window
        :meth:`claim_run` uses); a ``pending``, ``failed`` or lost run takes the choice. A
        soft-deleted upload is skipped. Leaves ``updated_at`` alone (see :data:`_KEEP_RUN_CLOCK`).
        """
        with self._sm.begin() as session:
            written = session.execute(
                update(Upload)
                .where(
                    Upload.id == upload_id,
                    Upload.deleted_at.is_(None),
                    Upload.status != UploadStatus.complete,
                    or_(
                        Upload.status != UploadStatus.processing,
                        Upload.updated_at < func.clock_timestamp() - stale_after,
                    ),
                )
                .values(metadata_json=metadata.model_dump(mode="json"), **_KEEP_RUN_CLOCK)
                .returning(Upload.id)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
            return written is not None


#: ``updated_at`` is the run's clock: every write of ``processing`` stamps it and every
#: reader (``resolve_paper``, the run DTO, the paper check's 409) judges a run lost from
#: it. Naming the column to itself in an UPDATE stops ``onupdate=now()`` firing, so a
#: write that is not a run event leaves it where it was. Without this, a paper check on
#: a dead run would make that run read as live again for the whole stale window.
_KEEP_RUN_CLOCK = {"updated_at": Upload.updated_at}


def _holds_current_run(session: Session, upload_id: uuid.UUID, run_attempt: int) -> bool:
    """Lock the upload's progress row ``FOR UPDATE``; ``True`` iff it carries ``run_attempt``.

    The lock is held to the end of the caller's transaction, so the run cannot be
    superseded between this check and the caller's write: a claim committing at the
    same moment either lands first (this answers ``False``) or waits for the commit.
    A missing row answers ``False``.
    """
    current = session.scalars(
        select(MarkingProgress.attempt)
        .where(MarkingProgress.paper_id == upload_id)
        .with_for_update()
    ).one_or_none()
    return current == run_attempt


def _valid_metadata(
    upload_id: uuid.UUID, raw: object, *, log_invalid: bool = True
) -> ExamMetadata | None:
    """The stored exam, or ``None`` when none is stored or it no longer validates."""
    if raw is None:
        return None
    try:
        return ExamMetadata.model_validate(raw)
    except ValidationError:
        if log_invalid:
            log.warning("stored_scan_metadata_invalid", upload_id=str(upload_id))
        return None


def _to_run(upload: Upload) -> UploadRun:
    """Detach the reader-facing fields of an :class:`Upload` row."""
    return UploadRun(
        id=upload.id,
        status=upload.status,
        original_filename=upload.original_filename,
        started_at=upload.updated_at,
    )


__all__ = ["OwnedUpload", "StudentUploadRepository", "UploadDetail", "UploadRun"]
