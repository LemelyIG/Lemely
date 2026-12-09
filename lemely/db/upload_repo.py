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
from sqlalchemy import Interval, case, func, literal, or_, select, update
from sqlalchemy.exc import IntegrityError

from lemely.core.schemas import ExamMetadata
from lemely.db.attempt_repo import UPLOAD_DELETED_MESSAGE, UploadDeletedError
from lemely.db.history_repo import parse_user_id
from lemely.db.marking_progress_repo import begin_attempt_statement
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.runtime.errors import RunStopError

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.marking_progress_repo import OwnerKind

log = structlog.get_logger(__name__)

#: How long a submitted ``Idempotency-Key`` still dedupes a retry. Enforced
#: above ``ux_uploads_user_idempotency`` (migration 0036), which has no time
#: bound of its own — see :meth:`StudentUploadRepository.create_upload`.
IDEMPOTENCY_KEY_WINDOW = timedelta(hours=24)

#: The least a hand-off moves a run token: the new token is never equal to the old one.
_ONE_MICROSECOND = timedelta(microseconds=1)


#: The message of a lost claim: fixed and plain, because it can reach a student's screen
#: (never the upload's id, never a statement about how the service is built).
RUN_CLAIM_LOST_MESSAGE = "This paper is already being marked."


class RunClaimLostError(RunStopError):
    """This run's claim on the upload was taken over, so it must stop and write nothing.

    A :class:`~lemely.runtime.errors.RunStopError`, so ``paid_call_guard`` keeps it as it
    is and no retry policy swallows it. The run that holds the claim now owns the upload
    and its status. The usage hold is not shared: every request reserves its own, so this
    run's hold is its own to give back (released, never settled).
    """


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

    ``started_at`` is when the run began. While the status is ``processing`` that is
    the moment its claim was made (``uploads.run_started_at``): ``updated_at`` cannot
    say, because a live run stamps it each time it confirms its claim. It is
    meaningless for the other three states and is not read for them.

    ``active_at`` is the last time the row was written. A live run stamps it each time it
    confirms its claim, so for a ``processing`` row it is how long the run has been
    silent, which is what decides whether the run is still alive. Metadata writes leave it
    alone (:data:`_KEEP_RUN_CLOCK`), so the paper check cannot make a dead run look live.
    """

    id: uuid.UUID
    status: UploadStatus
    original_filename: str | None
    started_at: datetime
    active_at: datetime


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

    def get_result_attempt_id(self, *, user_id: str, upload_id: str) -> uuid.UUID | None:
        """The caller's newest live attempt on this upload, or ``None``.

        This is the address a finished run's result opens by. A paper marked again after a
        mark scheme was attached has several attempts on one upload; the newest is the one the
        student just watched finish. ``None`` when the upload is foreign, malformed, or has no
        live attempt (the student deleted it): the same uniform answer the sibling reads give.
        """
        owner = parse_user_id(user_id)
        try:
            target = uuid.UUID(upload_id)
        except (ValueError, AttributeError, TypeError):
            return None
        stmt = (
            select(Attempt.id)
            .where(Attempt.upload_id == target, Attempt.user_id == owner)
            .order_by(Attempt.recorded_at.desc(), Attempt.created_at.desc(), Attempt.id.desc())
            .limit(1)
        )
        with self._sm() as session:
            return session.scalars(stmt).first()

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

    def claim_run(self, upload_id: uuid.UUID, *, stale_after: timedelta) -> datetime | None:
        """Atomically claim the upload for one run; return that run's token, or ``None``.

        The student twin of ``TeacherPaperRepository.claim_run`` (issue #296). One
        conditional ``UPDATE``, so two requests (or two instances) racing for the same
        paper cannot both win: the database decides, not a lock held in this process.
        The winner gets ``uploads.run_started_at``, the database's clock at the claim,
        and every later write of its run is conditional on holding exactly that value
        (:meth:`confirm_run`, :meth:`set_status`, :meth:`complete_run_in`). A claim made
        again, after the first run went quiet, stores a new value, so the first run's
        writes stop matching and it can neither store an attempt nor close a hold.

        A ``pending``, ``failed`` or ``complete`` upload is claimable (a paper may be
        re-marked). A ``processing`` one is claimable only once its ``updated_at`` is
        older than ``stale_after``. A live run keeps ``updated_at`` fresh: it confirms its
        claim before every paid model call and every minute it waits for the marking
        slot, each a write of ``updated_at`` (:meth:`confirm_run`), so only a run that
        stopped (a crash, a deploy) goes stale. Both sides of the comparison are the
        database's clock, so a skewed app clock cannot make a live run look stale. A
        soft-deleted upload is never claimed. An ``UPDATE`` carries no loader criterion,
        so ``deleted_at`` is excluded here and not by the session listener.
        """
        # The row is locked first and the clock read after, in the next statement. ``now()`` is
        # the transaction's start, so a claim that waited ``W`` seconds on the row would have
        # stamped a run ``W`` seconds old and judged a run that went stale during the wait as
        # still live; ``clock_timestamp()`` is the moment the claim is admitted. Locked ahead of
        # the write because a single ``UPDATE`` tests its condition before it waits for a
        # row lock, and only re-tests it if the holder changed the row. ``FOR NO KEY UPDATE`` is
        # the lock an ``UPDATE`` of this row takes anyway, so a foreign key check on an attempt
        # insert (``FOR KEY SHARE``) never waits on it.
        admitted = func.clock_timestamp()
        stmt = (
            update(Upload)
            .where(
                Upload.id == upload_id,
                Upload.deleted_at.is_(None),
                or_(
                    Upload.status != UploadStatus.processing,
                    Upload.updated_at < admitted - stale_after,
                ),
            )
            .values(
                status=UploadStatus.processing,
                run_started_at=admitted,
                updated_at=admitted,
            )
            .returning(Upload.run_started_at)
            .execution_options(synchronize_session=False)
        )
        with self._sm.begin() as session:
            locked = session.execute(
                select(Upload.id)
                .where(Upload.id == upload_id, Upload.deleted_at.is_(None))
                .with_for_update(key_share=True)
            ).scalar_one_or_none()
            if locked is None:
                return None
            return session.execute(stmt).scalar_one_or_none()

    def hand_off_run(self, upload_id: uuid.UUID, token: datetime) -> datetime | None:
        """Swap a queued run's claim token for the worker's own; the new token, or ``None``.

        A run sent to the worker queue already holds the claim (:meth:`claim_run`, taken in the
        request), so its delivery cannot claim again. It swaps the queued token for a fresh one
        in one conditional ``UPDATE`` (the student twin of the quiz's ``hand_off_claim``):

        * Exactly one delivery wins. The winner changes ``run_started_at``, so every other
          delivery (Cloud Tasks may deliver twice, or again after a crash or a timeout) no
          longer matches and gets ``None``. A ``None`` caller makes no paid call.
        * A task for a paper that was claimed again (a re-POST after the stale window), that
          is no longer ``processing`` (finished, failed, deleted) or that was soft-deleted
          matches nothing either.
        * The new token is always later than the one it replaces, even if the clock stepped
          back (``greatest`` with one microsecond past the old token), so a hand-off can never
          land on the value it replaces and a late write of the queued run is fenced out.
          ``clock_timestamp()`` rather than ``now()``: the moment of the swap, not the start
          of the transaction. The stamp also restarts the stale clock (``updated_at``).

        Every later write of the run is conditional on the returned token, exactly as for a
        token from :meth:`claim_run`. A database error propagates: nothing was spent yet, so
        the caller may let the delivery be retried.
        """
        stmt = (
            update(Upload)
            .where(
                Upload.id == upload_id,
                Upload.run_started_at == token,
                Upload.status == UploadStatus.processing,
                Upload.deleted_at.is_(None),
            )
            .values(
                run_started_at=func.greatest(
                    func.clock_timestamp(),
                    Upload.run_started_at + literal(_ONE_MICROSECOND, Interval()),
                ),
                updated_at=func.now(),
            )
            .returning(Upload.run_started_at)
            .execution_options(synchronize_session=False)
        )
        with self._sm.begin() as session:
            return session.execute(stmt).scalar_one_or_none()

    def confirm_run(self, upload_id: uuid.UUID, token: datetime) -> bool:
        """Heartbeat and fence check in one: ``True`` iff ``token`` still owns a live run.

        Stamps ``updated_at``, which is what keeps a run that is working (or waiting for
        the marking slot) from looking stale to :meth:`claim_run`. ``False`` means the
        claim was taken over (or the row is no longer being marked); the run must stop.
        A soft-deleted upload still confirms, though the delete already ended
        ``processing`` (``PaperDeletionService.delete``): nothing can claim a deleted
        paper, and the run ends at persist, which refuses it
        (:class:`~lemely.db.attempt_repo.UploadDeletedError`) and gives its hold back.
        """
        stmt = (
            update(Upload)
            .where(
                Upload.id == upload_id,
                Upload.run_started_at == token,
                or_(Upload.status == UploadStatus.processing, Upload.deleted_at.is_not(None)),
            )
            .values(updated_at=func.now())
            .returning(Upload.id)
            .execution_options(synchronize_session=False)
        )
        with self._sm.begin() as session:
            return session.execute(stmt).scalar_one_or_none() is not None

    def require_run(self, upload_id: uuid.UUID, token: datetime) -> None:
        """:meth:`confirm_run`, raising :class:`RunClaimLostError` when the claim is gone.

        What the run hands ``paid_call_guard`` and ``marking_run_slot``'s queue tick.
        """
        if not self.confirm_run(upload_id, token):
            raise RunClaimLostError(RUN_CLAIM_LOST_MESSAGE)

    def complete_run_in(self, session: Session, upload_id: uuid.UUID, token: datetime) -> None:
        """Mark the paper ``complete`` in ``session``, only while ``token`` owns the run.

        For :meth:`AttemptRepository.persist_correction`'s ``before_commit``: the attempt,
        this status and the usage settlement then commit together or not at all. Raises
        :class:`RunClaimLostError` (rolling the attempt back) when the claim was taken over.
        """
        result = session.execute(
            update(Upload)
            .where(
                Upload.id == upload_id,
                Upload.run_started_at == token,
                Upload.status == UploadStatus.processing,
            )
            .values(status=UploadStatus.complete, updated_at=func.now())
            .returning(Upload.id)
            .execution_options(synchronize_session=False)
        )
        if result.scalar_one_or_none() is None:
            raise RunClaimLostError(RUN_CLAIM_LOST_MESSAGE)

    def set_status(
        self,
        upload_id: uuid.UUID,
        status: UploadStatus | None,
        token: datetime | None = None,
        *,
        before_commit: Callable[[Session], None] | None = None,
    ) -> bool:
        """Write the status that ends a run; ``True`` iff it was written.

        With a ``token`` (a run that claimed the paper through :meth:`claim_run`) the write
        is conditional on that run still owning it, and ``before_commit``, if given, runs
        in the same transaction and only for the owner: a failed run closes its usage hold
        there (``job.release_in``); a run that was taken over closes nothing in this
        transaction, and its caller gives that run's own hold back. It
        returns ``False`` for a run that was taken over, and for one whose paper already
        ended (``complete``, stored and settled together). The row is locked first, ahead
        of the hold's ledger rows, the order :meth:`complete_run_in` also keeps.

        A soft-deleted upload keeps its status (nothing may be written to a deleted
        paper), but its run still owns it, so
        ``before_commit`` still runs and a hold is not left open; pass ``status=None`` to
        run only that. Without a ``token`` this is the plain write: the status of one
        upload, ``updated_at`` moving with it (``TimestampMixin.onupdate``).
        """
        if token is None:
            if status is None:
                raise ValueError("a status is required without a token")
            with self._sm.begin() as session:
                upload = session.get(Upload, upload_id)
                if upload is None:
                    return False
                upload.status = status
                return True
        # An ``UPDATE`` carries no loader criterion, so this sees (and locks) a soft-deleted
        # row without the escape hatch ``tests/test_include_deleted_scope.py`` contains.
        #
        # Only a run that is still ``processing`` (or whose paper was deleted, which ended
        # ``processing`` itself) owns a status write. A ``complete`` paper was stored and charged in
        # one transaction (:meth:`complete_run_in`); a raise after that point must not turn it into
        # ``failed``, which :meth:`claim_run` takes, so a retry would charge it again.
        owned = (
            update(Upload)
            .where(
                Upload.id == upload_id,
                Upload.run_started_at == token,
                or_(Upload.status == UploadStatus.processing, Upload.deleted_at.is_not(None)),
            )
            .values(updated_at=func.now())
            .returning(Upload.id)
            .execution_options(synchronize_session=False)
        )
        with self._sm.begin() as session:
            if session.execute(owned).scalar_one_or_none() is None:
                return False
            if status is not None:
                session.execute(
                    update(Upload)
                    .where(Upload.id == upload_id, Upload.deleted_at.is_(None))
                    .values(status=status, updated_at=func.now())
                    .execution_options(synchronize_session=False)
                )
            if before_commit is not None:
                before_commit(session)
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
        self, upload_id: uuid.UUID, metadata: ExamMetadata, token: datetime | None = None
    ) -> bool:
        """Store a *detected* exam only while none is set; ``True`` when it was written.

        The row is locked ``FOR UPDATE`` so this cannot interleave with a student's
        choice: a detection that finishes after "No, change it" must not undo it.
        Stored metadata that no longer validates counts as unset (not logged here: the
        caller's :meth:`get_detail` read already did). Leaves ``updated_at`` alone (see
        :data:`_KEEP_RUN_CLOCK`).

        ``token`` fences a marking run's own detection the way it fences :meth:`set_status`:
        the write is made only while the run still holds the claim it got from
        :meth:`claim_run`, so a superseded run's late detection never lands on the run that
        replaced it. ``None`` is for a caller outside a marking run (the paper check).
        """
        with self._sm.begin() as session:
            upload = session.get(Upload, upload_id, with_for_update=True)
            if upload is None or (token is not None and upload.run_started_at != token):
                return False
            if _valid_metadata(upload.id, upload.metadata_json, log_invalid=False) is not None:
                return False
            session.execute(
                update(Upload)
                .where(Upload.id == upload_id, Upload.deleted_at.is_(None))
                .values(metadata_json=metadata.model_dump(mode="json"), **_KEEP_RUN_CLOCK)
                .execution_options(synchronize_session=False)
            )
            return True

    def begin_progress_attempt(
        self,
        upload_id: uuid.UUID,
        token: datetime,
        *,
        owner_kind: OwnerKind,
        stage: str | None = None,
    ) -> int | None:
        """Start the marking board's next attempt for a run that still holds ``token``.

        Returns the attempt's number, or ``None`` when ``token`` no longer owns the paper (a
        newer run claimed it, or the paper is deleted) and nothing is written. The upload row
        is locked ``FOR SHARE`` first and the board's upsert runs in the same transaction, so
        a newer claim either committed first (and this sees its token and writes nothing) or
        waits for this write and then raises the attempt itself. Without the check, a worker
        woken after a newer claim wiped the newer run's board. Locks the upload row ahead of the
        board's, the order every other writer keeps.
        """
        with self._sm.begin() as session:
            owned = session.execute(
                select(Upload.id)
                .where(
                    Upload.id == upload_id,
                    Upload.run_started_at == token,
                    Upload.deleted_at.is_(None),
                )
                .with_for_update(read=True)
            ).scalar_one_or_none()
            if owned is None:
                return None
            upsert = begin_attempt_statement(upload_id, owner_kind=owner_kind, stage=stage)
            return int(session.execute(upsert).scalar_one())

    def run_while_idle(
        self, upload_id: uuid.UUID, *, stale_after: timedelta, action: Callable[[], None]
    ) -> bool:
        """Run ``action`` while no run can claim the paper; ``False`` if one already holds it.

        The upload row is locked (``FOR NO KEY UPDATE``) for the whole of ``action``, and
        :meth:`claim_run` takes a row lock to admit a run, so a claim made meanwhile waits for
        ``action`` to finish and then reads what it wrote, while a claim that committed first is
        seen here and refuses ``action`` (left unrun) before it touches anything. Refused for a
        marked (``complete``) paper and for a ``processing`` one not yet past ``stale_after`` (the
        window :meth:`claim_run` uses), or one that is soft-deleted.

        A lost run (``processing`` and past the window) is ended by this call, in the same
        transaction: see :meth:`set_exam_choice`, whose reason it shares. For work a run reads
        back (storing the student's own mark scheme): ``action`` is a blocking call that holds a
        connection and the lock for its duration, so keep it short and its own failure the
        caller's to handle (it also takes the lost run's end back).
        """
        with self._sm.begin() as session:
            status = session.execute(
                select(Upload.status)
                .where(
                    Upload.id == upload_id,
                    Upload.deleted_at.is_(None),
                    Upload.status != UploadStatus.complete,
                    or_(
                        Upload.status != UploadStatus.processing,
                        Upload.updated_at < func.clock_timestamp() - stale_after,
                    ),
                )
                .with_for_update(key_share=True)
            ).scalar_one_or_none()
            if status is None:
                return False
            if status is UploadStatus.processing:
                session.execute(
                    update(Upload)
                    .where(Upload.id == upload_id)
                    .values(run_started_at=None, status=UploadStatus.failed, **_KEEP_RUN_CLOCK)
                    .execution_options(synchronize_session=False)
                )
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

        A lost run that takes the choice is ended by it: its row becomes ``failed`` with no
        ``run_started_at``. The run is lost only by the clock, and its worker may still be alive
        (a worker suspended past the window wakes up); left holding its token it would pass
        :meth:`confirm_run` and mark, and charge, against the exam the student has just changed.
        With the token gone its next confirmation fails and it stops (:class:`RunClaimLostError`),
        and the paper is free for the run that reads the chosen exam.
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
                .values(
                    metadata_json=metadata.model_dump(mode="json"),
                    **_END_LOST_RUN,
                    **_KEEP_RUN_CLOCK,
                )
                .returning(Upload.id)
                .execution_options(synchronize_session=False)
            ).scalar_one_or_none()
            return written is not None


def _started_at(upload: Upload) -> datetime:
    """When the run began: the claim time while processing, else the last status change.

    ``updated_at`` cannot say, since a live run stamps it as it confirms its claim. A row
    that was ``processing`` before the column existed has no claim time, and reads as it
    did then.
    """
    if upload.status is UploadStatus.processing and upload.run_started_at is not None:
        return upload.run_started_at
    return upload.updated_at


#: ``updated_at`` is the run's clock: a claim stamps it, a live run confirms its claim by
#: stamping it again, and every reader (``resolve_paper``, the run DTO, the paper check's 409)
#: judges a run lost from it. Naming the column to itself in an UPDATE stops
#: ``onupdate=now()`` firing, so a write that is not a run event leaves it where it was.
#: Without this, a paper check on a dead run would make that run read as live again for the
#: whole stale window.
_KEEP_RUN_CLOCK = {"updated_at": Upload.updated_at}

#: The values that end a lost run on a row that is ``processing`` past the stale window: no token
#: for the run to keep confirming, and ``failed``, which :meth:`~StudentUploadRepository.claim_run`
#: takes. A ``case`` on the row's own status, so a row that is not ``processing`` is written as it
#: was. Used only under a ``WHERE`` that already refuses a live run.
_END_LOST_RUN = {
    "run_started_at": case(
        (Upload.status == UploadStatus.processing, None), else_=Upload.run_started_at
    ),
    "status": case(
        (
            Upload.status == UploadStatus.processing,
            literal(UploadStatus.failed, Upload.status.type),
        ),
        else_=Upload.status,
    ),
}


def claim_run_in(session: Session, upload_id: uuid.UUID, *, stale_after: timedelta) -> int | None:
    """Claim the upload for a missing-pages main-lane run, inside the caller's transaction.

    Admits the run the way :meth:`StudentUploadRepository.claim_run` does: one conditional
    ``UPDATE`` that moves the upload to ``processing`` and stamps ``run_started_at``, the claim
    token every ordinary write of a run is fenced by (:meth:`StudentUploadRepository.confirm_run`,
    :meth:`~StudentUploadRepository.set_status`). The ordinary claim and this one therefore
    exclude each other on the upload row. On top of it the marking-progress row, locked first, gets
    its next attempt in the same transaction and that attempt is returned: it is what the claim's
    generation pins (``marking_generations.run_attempt``). A caller that claims and then writes
    more (the missing-pages main claim inserts its generation) commits or rolls back all of it
    together, because this commits and rolls back nothing itself.

    Returns the attempt number, ``None`` when a live run holds the upload.

    Raises:
        UploadDeletedError: the upload is gone or soft-deleted.
    """
    session.execute(
        select(MarkingProgress.paper_id)
        .where(MarkingProgress.paper_id == upload_id)
        .with_for_update()
    )
    # The moment of admission, not the start of the transaction: the progress row above may have
    # made this wait, and ``now()`` would stamp a run that old and judge a run that went stale
    # during the wait as live. The same clock as :meth:`StudentUploadRepository.claim_run`.
    at = func.clock_timestamp()
    admitted = session.execute(
        update(Upload)
        .where(
            Upload.id == upload_id,
            Upload.deleted_at.is_(None),
            or_(
                Upload.status != UploadStatus.processing,
                Upload.updated_at < at - stale_after,
            ),
        )
        .values(
            status=UploadStatus.processing,
            run_started_at=at,
            updated_at=at,
        )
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
        started_at=_started_at(upload),
        active_at=upload.updated_at,
    )


__all__ = [
    "RUN_CLAIM_LOST_MESSAGE",
    "OwnedUpload",
    "RunClaimLostError",
    "StudentUploadRepository",
    "UploadDetail",
    "UploadRun",
    "claim_run_in",
]
