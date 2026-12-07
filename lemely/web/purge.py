"""Permanently remove papers deleted longer ago than the retention window (design §7).

The only code in the deletion feature that destroys data irreversibly. One of
the permitted callers of :data:`~lemely.db.session.INCLUDE_DELETED`: every row
it touches is soft-deleted, so the loader criterion would otherwise hide all of
them. Every read is an explicit ``select``, never a relationship walk, for the
reason :mod:`lemely.db.deletion_repo` gives.

**GCS first, the row as the record of intent.** The scan (and a student's own
sibling ``mark_scheme.pdf`` next to it — a D2 clarification: the
``mark_schemes`` *table* is shared reference data and is never touched) is
deleted before any row. If storage fails, every row stays: still hidden, still
past the cutoff, retried on the next pass. Deleting rows first would leak an
object no row remembers, and the public data-handling page would then be
describing something untrue.

**The unit is the upload (R7).** The object goes only when the upload and
*every* attempt on it are deleted at or before the cutoff; then the attempts go,
then the upload (``attempts.upload_id`` has no ``ondelete``, so the other order
is refused by the FK). An expired attempt whose sibling is still inside the
window, or whose upload is live and could be re-marked, loses its rows but not
the scan. Leaving it whole would park it at the head of the ``(deleted_at, id)``
order, taking a batch slot on every pass for up to thirty days. On a live
upload this can leave the upload with no attempts at all; that is harmless (it
is a live, re-markable upload like any other) and only reachable through legacy
rows, since delete stamps the upload with its attempts.

**An upload deleted with no attempt (v17 §5.2, B8 slice S5) is purged too.** It has no attempt to
nominate it, so :func:`_candidates` also nominates uploads past the cutoff that have no attempt row
at all. The same upload-then-attempts lock, the same decision before any object is touched and the
same decision again before the row goes apply, with an empty attempt list. Its generations,
publications and scheme versions go with the upload row through their foreign keys; its
``marking_progress`` row has none, so the purge deletes it with the upload (locked first, in the
§4.1 order of progress, then upload). The same holds for any upload the purge removes whole.

**Lock order is upload, then attempts in id order** — the order
:class:`~lemely.db.deletion_repo.PaperDeletionService` and
``AttemptRepository._persist`` take. Any other order is a lock cycle with them.

**No lock is held across the storage call** (option (a) of the Task 10 brief).
Each upload is decided under lock and that transaction commits; the objects are
deleted with no transaction open; then a second transaction re-locks in the
same order, re-takes the decision on the locked copies, and deletes only if it
is unchanged. Holding row locks across a GCS round trip would let a slow or
retrying storage call stall a student's delete, restore or marking run on the
same upload for as long as the call takes. Releasing them is safe because
nothing can legitimately change the decision in between: restore can only win
while ``deleted_at > now - RETENTION``, purge only acts once
``deleted_at <= now - RETENTION - PURGE_GRACE``, and a marking run cannot add an
attempt to a deleted upload (``attempt_repo._lock_live_upload``). The re-check,
and the ``deleted_at <= cutoff`` every ``DELETE`` re-asserts in its own WHERE,
are there for the case that should not happen — replica clock skew beyond the
grace — and turn it into a logged error with the rows kept, never a deleted
paper the student can see.

**Two replicas on one upload are expected, not an error.** The upload lock
serialises their transactions but does not exclude either, so both can take the
same decision and both delete the objects (the second is a harmless missing
object). The first to re-lock deletes the rows; the second then finds the
upload gone, or none of the attempts it decided on still present, and logs
``purge_already_done`` at info. ``purge_paper_changed_after_object_delete``
stays an error only for rows that still exist but no longer qualify: it is the
one signal of real, irreversible loss, and a false alarm there teaches people
to ignore it.

**The invariant from Task 5a is asserted, not assumed.** A live attempt on a
deleted upload is logged at error and that upload is skipped whole; purge never
cascades past it.

**A teacher's console paper (R2) is purged by the same pass, separately.**
:func:`purge_expired_teacher_papers` applies the same cutoff, the same
object-first order and the same two-transaction re-check to ``teacher_papers``.
It is simpler: one row, no attempts, its review items cascade with it, and its
objects are the row's own ``storage_path`` and ``scheme_storage_path``.

**A mark scheme object can be shared (cover linking).** A bulk-upload batch stores one
scheme and copies its key onto every paper that has none, so a ``scheme_storage_path`` is
deleted only when no other row still names it: another paper (soft-deleted ones inside the
retention window count, they can still be restored and re-marked), a batch, or an ``uploads``
row reading it as its sibling scheme. The batch's own object goes with the *last* paper of
the batch, together with the batch row, so no file is left behind. The batch is closed to new
papers (marked released by its uploader) in a commit of its own before that object is deleted:
the lock held while it goes does not outlive a rollback, and an open batch left without its
scheme would take the next upload. A failed delete leaves a closed batch the next pass finishes.

**A batch that never received a paper is swept too.** ``POST /api/papers/batches`` stores the
scheme before any paper exists, so a drop whose uploads all failed leaves a batch row and its
scheme object that no paper purge ever reaches. The same pass removes a batch created at or
before the cutoff that has no ``teacher_papers`` row at all (soft-deleted rows count: they can be
restored). It takes the batch row ``FOR UPDATE``, re-checks that no paper arrived, deletes the
scheme only when nothing else names the key (the rule above), then the row. A failed object delete
keeps the row for the next pass. The lock is what keeps an upload out: the foreign key from
``teacher_papers`` cascades, so removing a batch that gained a paper meanwhile would take the paper.

That one delete is the deliberate exception to "no lock is held across the storage call".
The lock chain is batch row, then paper row (:func:`~lemely.db.released_attempt.lock_paper_chain`),
and the batch row stays locked while the batch's scheme is checked, deleted and the rows
removed. A concurrent upload into the batch needs a share lock on that row (the foreign key
and the repository's explicit ``FOR SHARE``), so it waits, and once the batch is gone it is
refused instead of naming a deleted object. The wait is bounded by one object delete, on a
batch whose every paper is already past retention. Other keys cannot be reused by an insert:
a paper's own scheme key carries its id.

**Throughput limit, accepted.** A pass takes at most ``limit`` expired attempts,
oldest ``(deleted_at, id)`` first. An upload whose objects persistently fail to
delete, or which breaks the invariant, is re-selected every pass and holds its
slots; enough of them could stall the batch. That is accepted rather than
engineered around, and the purge-backlog metric (Task 11) is what surfaces it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
import structlog
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from lemely.core.deletion import purge_cutoff
from lemely.core.object_keys import sibling_scheme_key
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.released_attempt import lock_paper_chain
from lemely.db.session import INCLUDE_DELETED
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.storage import StorageBackend

log = structlog.get_logger(__name__)

#: Rows per pass, counted in attempts (design §7).
DEFAULT_PURGE_LIMIT = 50


@dataclass(frozen=True, slots=True)
class _Decision:
    """What one upload's purge will remove, as decided under its locks."""

    attempt_ids: tuple[uuid.UUID, ...]
    """The expired attempts, by id."""
    object_paths: tuple[str, ...]
    """The objects to delete first — empty when the scan must stay."""


class _InvariantBroken(Exception):
    """A live attempt references a soft-deleted upload (Task 5a's invariant)."""


def purge_expired_papers(
    session_factory: sessionmaker[Session],
    storage: StorageBackend,
    bucket: str,
    *,
    now: datetime | None = None,
    limit: int = DEFAULT_PURGE_LIMIT,
) -> int:
    """Permanently remove papers deleted at or before :func:`purge_cutoff`.

    Returns the number of attempts removed, counting an upload that had no attempt as one.
    Idempotent: a second pass, or a
    second replica mid-pass, finds nothing left to remove and deletes a
    missing object harmlessly. One upload's
    :class:`~lemely.runtime.errors.ExternalServiceError` from storage, or
    SQLAlchemy error, is logged and the rest of the batch carries on. Any
    other exception ends the pass — notably the auth and transport errors
    ``storage_gcs.delete`` does not wrap (it wraps only ``GoogleAPICallError``)
    — and :func:`~lemely.web.scheduled_notifications.run_jobs` logs it; the
    rows are untouched, so the next pass retries.
    """
    cutoff = purge_cutoff(now or datetime.now(UTC))
    purged = 0
    for upload_id, attempt_ids in _candidates(session_factory, cutoff, limit):
        try:
            if upload_id is None:
                purged += _purge_attempts_without_upload(session_factory, attempt_ids, cutoff)
            else:
                purged += _purge_upload(session_factory, storage, bucket, upload_id, cutoff)
        except SQLAlchemyError:
            log.warning(
                "purge_paper_failed",
                upload_id=str(upload_id) if upload_id else None,
                exc_info=True,
            )
    if purged:
        log.info("purge_expired_papers", count=purged)
    return purged


def _candidates(
    session_factory: sessionmaker[Session], cutoff: datetime, limit: int
) -> list[tuple[uuid.UUID | None, list[uuid.UUID]]]:
    """The oldest expired attempts and attempt-less uploads, grouped by upload in first-seen order.

    An upload deleted with no attempt (the upload-addressed delete) has no attempt to nominate it,
    so it is nominated itself, with an empty attempt list. One that has any attempt row, live or
    deleted, is never nominated this way: its attempts decide it. Both kinds share the ``limit``
    and go oldest ``(deleted_at, id)`` first.

    Unlocked: it only nominates. Every decision that counts is taken again
    under lock in :func:`_decision_from`.
    """
    with session_factory() as session:
        attempt_rows = session.execute(
            select(Attempt.deleted_at, Attempt.id, Attempt.upload_id)
            .where(Attempt.deleted_at.is_not(None), Attempt.deleted_at <= cutoff)
            .order_by(Attempt.deleted_at, Attempt.id)
            .limit(limit)
            .execution_options(**{INCLUDE_DELETED: True})
        ).all()
        bare_upload_rows = session.execute(
            select(Upload.deleted_at, Upload.id)
            .where(
                Upload.deleted_at.is_not(None),
                Upload.deleted_at <= cutoff,
                ~sa.exists().where(Attempt.upload_id == Upload.id),
            )
            .order_by(Upload.deleted_at, Upload.id)
            .limit(limit)
            .execution_options(**{INCLUDE_DELETED: True})
        ).all()
    # (deleted_at, sort id, upload, the attempt it nominates or None)
    entries: list[tuple[datetime, uuid.UUID, uuid.UUID | None, uuid.UUID | None]] = [
        *(
            (deleted_at, attempt_id, upload_id, attempt_id)
            for deleted_at, attempt_id, upload_id in attempt_rows
        ),
        *((deleted_at, upload_id, upload_id, None) for deleted_at, upload_id in bare_upload_rows),
    ]
    grouped: dict[uuid.UUID | None, list[uuid.UUID]] = {}
    for _deleted_at, _sort_id, upload_id, attempt_id in sorted(entries, key=lambda e: e[:2])[
        :limit
    ]:
        nominated = grouped.setdefault(upload_id, [])
        if attempt_id is not None:
            nominated.append(attempt_id)
    return list(grouped.items())


def _purge_upload(
    session_factory: sessionmaker[Session],
    storage: StorageBackend,
    bucket: str,
    upload_id: uuid.UUID,
    cutoff: datetime,
) -> int:
    """Purge one upload's expired attempts, and its objects when all of it has expired."""
    try:
        with session_factory.begin() as session:
            locked = _lock(session, upload_id)
            decision = None if locked is None else _decision_from(*locked, cutoff)
    except _InvariantBroken:
        log.error("purge_live_attempt_on_deleted_upload", upload_id=str(upload_id))
        return 0
    if decision is None:
        return 0

    try:
        for path in decision.object_paths:
            storage.delete(bucket, path)
    except ExternalServiceError:
        log.warning("purge_object_delete_failed", upload_id=str(upload_id), exc_info=True)
        return 0

    with session_factory.begin() as session:
        if decision.object_paths:
            # Progress, then upload (v17 §4.1): the order every writer on the pair takes. Taken only
            # when the row will go, since only then is the progress row deleted below.
            session.execute(
                select(MarkingProgress.paper_id)
                .where(MarkingProgress.paper_id == upload_id)
                .with_for_update()
            )
        locked = _lock(session, upload_id)
        # An upload with no attempt to name is done exactly when its row is gone.
        if locked is None or (
            decision.attempt_ids and not {a.id for a in locked[1]} & set(decision.attempt_ids)
        ):
            # A concurrent pass took the same decision and finished first.
            log.info("purge_already_done", upload_id=str(upload_id))
            return 0
        try:
            again = _decision_from(*locked, cutoff)
        except _InvariantBroken:
            again = None
        if again != decision:
            # Only reachable through clock skew past PURGE_GRACE. With the
            # objects already gone this is an error; the rows are kept so a
            # person can see what happened.
            log.error(
                "purge_paper_changed_after_object_delete",
                upload_id=str(upload_id),
                objects_deleted=bool(decision.object_paths),
            )
            return 0
        removed = (
            _delete_attempts(session, decision.attempt_ids, cutoff) if decision.attempt_ids else 0
        )
        if decision.object_paths:
            # The feature's rows (generations, their publications, scheme versions) go with the
            # upload through their foreign keys; none is deleted by hand.
            result = session.execute(
                sa.delete(Upload)
                .where(
                    Upload.id == upload_id,
                    Upload.deleted_at <= cutoff,
                    ~sa.exists().where(Attempt.upload_id == upload_id),
                )
                .execution_options(**{INCLUDE_DELETED: True}, synchronize_session=False)
            )
            gone = int(getattr(result, "rowcount", 0) or 0)
            if not decision.attempt_ids:
                removed = gone
            if gone:
                # ``marking_progress.paper_id`` names an upload or a teacher paper and has no
                # foreign key, so the row would outlive its upload (its error text, counters and
                # attempt) unless it goes here, in the same transaction.
                session.execute(
                    sa.delete(MarkingProgress)
                    .where(
                        MarkingProgress.paper_id == upload_id,
                        MarkingProgress.owner_kind == "student",
                    )
                    .execution_options(synchronize_session=False)
                )
        return removed


def _lock(session: Session, upload_id: uuid.UUID) -> tuple[Upload, Sequence[Attempt]] | None:
    """Lock the upload, then its attempts in id order; ``None`` if the upload is gone."""
    upload = session.scalars(
        select(Upload)
        .where(Upload.id == upload_id)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True}, populate_existing=True)
    ).one_or_none()
    if upload is None:
        return None
    attempts: Sequence[Attempt] = session.scalars(
        select(Attempt)
        .where(Attempt.upload_id == upload_id)
        .order_by(Attempt.id)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True}, populate_existing=True)
    ).all()
    return upload, attempts


def _decision_from(
    upload: Upload, attempts: Sequence[Attempt], cutoff: datetime
) -> _Decision | None:
    """Decide what may go from the locked copies; ``None`` when nothing has expired.

    Raises:
        _InvariantBroken: a live attempt references this deleted upload.
    """
    if upload.deleted_at is not None and any(a.deleted_at is None for a in attempts):
        raise _InvariantBroken
    expired = tuple(a.id for a in attempts if a.deleted_at is not None and a.deleted_at <= cutoff)
    whole = (
        upload.deleted_at is not None
        and upload.deleted_at <= cutoff
        and len(expired) == len(attempts)
    )
    # An expired upload with no attempt at all is whole with nothing to name: its objects and row.
    if not expired and not whole:
        return None
    paths = (upload.storage_path, _scheme_path(upload.storage_path)) if whole else ()
    return _Decision(attempt_ids=expired, object_paths=paths)


def _purge_attempts_without_upload(
    session_factory: sessionmaker[Session], attempt_ids: list[uuid.UUID], cutoff: datetime
) -> int:
    """Remove expired attempts that never had an upload: rows only, no object."""
    with session_factory.begin() as session:
        return _delete_attempts(session, attempt_ids, cutoff, require_no_upload=True)


def _delete_attempts(
    session: Session,
    attempt_ids: Sequence[uuid.UUID],
    cutoff: datetime,
    *,
    require_no_upload: bool = False,
) -> int:
    """Hard-delete these attempts; FK cascades take their question and review rows.

    The cutoff is re-asserted here rather than trusted from the decision:
    a row restored in between must not be removed by a decision taken a
    moment ago.
    """
    stmt = sa.delete(Attempt).where(
        Attempt.id.in_(attempt_ids),
        Attempt.deleted_at.is_not(None),
        Attempt.deleted_at <= cutoff,
    )
    if require_no_upload:
        stmt = stmt.where(Attempt.upload_id.is_(None))
    result = session.execute(
        stmt.execution_options(**{INCLUDE_DELETED: True}, synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def purge_expired_teacher_papers(
    session_factory: sessionmaker[Session],
    storage: StorageBackend,
    bucket: str,
    *,
    now: datetime | None = None,
    limit: int = DEFAULT_PURGE_LIMIT,
) -> int:
    """Permanently remove console papers deleted at or before :func:`purge_cutoff`.

    Returns the number of papers removed. The same contract as
    :func:`purge_expired_papers`: objects first with no lock held, then the row
    under a re-taken lock, one paper's storage or SQLAlchemy failure logged
    and skipped, anything else ending the pass.
    """
    cutoff = purge_cutoff(now or datetime.now(UTC))
    with session_factory() as session:
        candidates = session.scalars(
            select(TeacherPaper.id)
            .where(TeacherPaper.deleted_at.is_not(None), TeacherPaper.deleted_at <= cutoff)
            .order_by(TeacherPaper.deleted_at, TeacherPaper.id)
            .limit(limit)
            .execution_options(**{INCLUDE_DELETED: True})
        ).all()
    purged = 0
    for paper_id in candidates:
        try:
            purged += _purge_teacher_paper(session_factory, storage, bucket, paper_id, cutoff)
        except SQLAlchemyError:
            log.warning("purge_teacher_paper_failed", paper_id=str(paper_id), exc_info=True)
    if purged:
        log.info("purge_expired_teacher_papers", count=purged)
    _purge_paperless_batches(session_factory, storage, bucket, cutoff, limit)
    return purged


def _purge_paperless_batches(
    session_factory: sessionmaker[Session],
    storage: StorageBackend,
    bucket: str,
    cutoff: datetime,
    limit: int,
) -> int:
    """Remove batches created at or before ``cutoff`` that no paper (deleted or not) belongs to.

    Returns the number of batches removed; they are not papers, so they stay out of the count
    :func:`purge_expired_teacher_papers` returns.
    """
    with session_factory() as session:
        candidates = session.scalars(
            select(TeacherUploadBatch.id)
            .where(
                TeacherUploadBatch.created_at <= cutoff,
                ~sa.exists().where(TeacherPaper.batch_id == TeacherUploadBatch.id),
            )
            .order_by(TeacherUploadBatch.created_at, TeacherUploadBatch.id)
            .limit(limit)
            .execution_options(**{INCLUDE_DELETED: True})
        ).all()
    removed = 0
    for batch_id in candidates:
        try:
            removed += _purge_empty_batch(session_factory, storage, bucket, batch_id, cutoff)
        except SQLAlchemyError:
            log.warning("purge_empty_batch_failed", batch_id=str(batch_id), exc_info=True)
    if removed:
        log.info("purge_paperless_batches", count=removed)
    return removed


def _purge_empty_batch(
    session_factory: sessionmaker[Session],
    storage: StorageBackend,
    bucket: str,
    batch_id: uuid.UUID,
    cutoff: datetime,
) -> bool:
    """Remove one paperless batch: its scheme object (if nothing else names it), then the row.

    ``False`` when nothing was removed: the batch is gone, is newer than ``cutoff``, has gained a
    paper since it was picked, or its object could not be deleted (the row stays for the next
    pass). The object is deleted under the batch lock, as in :func:`_purge_teacher_paper`.
    """
    with session_factory.begin() as session:
        batch = _lock_paperless_batch(session, batch_id, cutoff)
        if batch is None:
            return False
        if batch.scheme_storage_path is not None:
            _close_batch(session, batch_id)  # committed here, before the scheme object goes
    with session_factory.begin() as session:
        batch = _lock_paperless_batch(session, batch_id, cutoff)
        if batch is None:
            return False
        key = batch.scheme_storage_path
        if key is not None and not _scheme_key_in_use(session, key, except_batch=batch_id):
            try:
                storage.delete(bucket, key)
            except ExternalServiceError:
                log.warning(
                    "purge_teacher_object_delete_failed", batch_id=str(batch_id), exc_info=True
                )
                return False
        session.execute(sa.delete(TeacherUploadBatch).where(TeacherUploadBatch.id == batch_id))
        return True


def _lock_paperless_batch(
    session: Session, batch_id: uuid.UUID, cutoff: datetime
) -> TeacherUploadBatch | None:
    """Lock a batch created by ``cutoff`` that has no paper row (deleted or not), else ``None``."""
    batch = session.scalars(
        select(TeacherUploadBatch)
        .where(TeacherUploadBatch.id == batch_id, TeacherUploadBatch.created_at <= cutoff)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if batch is None:
        return None
    has_paper = session.scalars(
        select(TeacherPaper.id)
        .where(TeacherPaper.batch_id == batch_id)
        .limit(1)
        .execution_options(**{INCLUDE_DELETED: True})
    ).first()
    return None if has_paper is not None else batch


def _close_batch(session: Session, batch_id: uuid.UUID) -> None:
    """Refuse new papers in a batch whose scheme object is about to be deleted.

    A batch released by its uploader takes no paper (``TeacherPaperRepository.create`` refuses
    it), and the mark lives in the row, so it survives a rollback that the batch lock does not.
    If the object delete or the row delete then fails, the next purge pass finishes the
    batch rather than leaving it open with a scheme that is gone. Call with the batch locked.
    """
    session.execute(
        sa.update(TeacherUploadBatch)
        .where(TeacherUploadBatch.id == batch_id, TeacherUploadBatch.released_at.is_(None))
        .values(released_at=sa.func.now(), released_by=TeacherUploadBatch.uploaded_by)
    )


def _close_batch_of_last_paper(
    session_factory: sessionmaker[Session], paper_id: uuid.UUID, cutoff: datetime
) -> None:
    """Commit the closing of the batch whose scheme this purge is about to delete.

    Only when the paper is still the batch's last and the scheme is still free to delete,
    judged under the lock chain; otherwise the second phase finds the change and keeps it.
    """
    with session_factory.begin() as session:
        paper = _lock_teacher_paper(session, paper_id)
        plan = None if paper is None else _teacher_paper_plan(session, paper, cutoff)
        if plan is not None and plan.batch_id is not None and plan.batch_scheme is not None:
            _close_batch(session, plan.batch_id)


@dataclass(frozen=True, slots=True)
class _TeacherPaperPlan:
    """What purging one expired console paper removes, decided under its lock chain.

    ``objects`` go first, with no lock held. ``batch_scheme`` is the batch's own scheme
    object, set only when this is the batch's last paper and nothing else names the key; it is
    deleted under the batch lock together with the rows (see the module docstring).
    """

    objects: tuple[str, ...]
    batch_id: uuid.UUID | None
    batch_scheme: str | None


def _purge_teacher_paper(
    session_factory: sessionmaker[Session],
    storage: StorageBackend,
    bucket: str,
    paper_id: uuid.UUID,
    cutoff: datetime,
) -> int:
    """Purge one console paper: its objects, then its row (review items cascade).

    The last paper of a batch takes the batch row and the batch's scheme object with it.
    """
    with session_factory.begin() as session:
        paper = _lock_teacher_paper(session, paper_id)
        decision = None if paper is None else _teacher_paper_plan(session, paper, cutoff)
    if decision is None:
        return 0

    try:
        for path in decision.objects:
            storage.delete(bucket, path)
    except ExternalServiceError:
        log.warning("purge_teacher_object_delete_failed", paper_id=str(paper_id), exc_info=True)
        return 0
    if decision.batch_scheme is not None:
        _close_batch_of_last_paper(session_factory, paper_id, cutoff)

    with session_factory.begin() as session:
        paper = _lock_teacher_paper(session, paper_id)
        if paper is None:
            # A concurrent pass took the same decision and finished first.
            log.info("purge_already_done", paper_id=str(paper_id))
            return 0
        plan = _teacher_paper_plan(session, paper, cutoff)
        if plan is None or not set(decision.objects) <= set(plan.objects):
            # An object already deleted is named again, or the paper no longer qualifies.
            log.error(
                "purge_teacher_paper_changed_after_object_delete",
                paper_id=str(paper_id),
                objects_deleted=True,
            )
            return 0
        if plan.objects != decision.objects:
            # A sibling that named a scheme key went meanwhile: the next pass deletes it.
            return 0
        if plan.batch_scheme is not None:
            # Under the batch lock on purpose: nothing can start naming the key meanwhile.
            try:
                storage.delete(bucket, plan.batch_scheme)
            except ExternalServiceError:
                log.warning(
                    "purge_teacher_object_delete_failed", paper_id=str(paper_id), exc_info=True
                )
                return 0
        result = session.execute(
            sa.delete(TeacherPaper)
            .where(
                TeacherPaper.id == paper_id,
                TeacherPaper.deleted_at.is_not(None),
                TeacherPaper.deleted_at <= cutoff,
            )
            .execution_options(**{INCLUDE_DELETED: True}, synchronize_session=False)
        )
        removed = int(getattr(result, "rowcount", 0) or 0)
        if (
            removed
            and plan.batch_id is not None
            and not _has_sibling(session, paper_id, plan.batch_id)
        ):
            session.execute(
                sa.delete(TeacherUploadBatch).where(TeacherUploadBatch.id == plan.batch_id)
            )
        return removed


def _lock_teacher_paper(session: Session, paper_id: uuid.UUID) -> TeacherPaper | None:
    """Lock the console paper's batch row, then the paper row, deleted or not.

    ``None`` if the paper is gone. The same order every writer of the pair takes.
    """
    return lock_paper_chain(session, paper_id, include_deleted=True)


def _teacher_paper_plan(
    session: Session, paper: TeacherPaper, cutoff: datetime
) -> _TeacherPaperPlan | None:
    """The deletes for an expired paper, or ``None`` if it has not expired.

    Call with the paper's lock chain held. A scheme key is an object to delete only when no
    other row names it; the batch's key only when this is the batch's last paper.
    """
    if paper.deleted_at is None or paper.deleted_at > cutoff:
        return None
    objects = [paper.storage_path]
    own_scheme = paper.scheme_storage_path
    if own_scheme is not None and not _scheme_key_in_use(session, own_scheme, paper_id=paper.id):
        objects.append(own_scheme)
    batch_scheme: str | None = None
    if paper.batch_id is not None and not _has_sibling(session, paper.id, paper.batch_id):
        key = session.scalar(
            select(TeacherUploadBatch.scheme_storage_path).where(
                TeacherUploadBatch.id == paper.batch_id
            )
        )
        if key is not None and not _scheme_key_in_use(
            session, key, paper_id=paper.id, except_batch=paper.batch_id
        ):
            batch_scheme = key
    return _TeacherPaperPlan(tuple(objects), paper.batch_id, batch_scheme)


def _has_sibling(session: Session, paper_id: uuid.UUID, batch_id: uuid.UUID) -> bool:
    """Is another paper row, soft-deleted or not, still in the batch?"""
    return (
        session.scalars(
            select(TeacherPaper.id)
            .where(TeacherPaper.batch_id == batch_id, TeacherPaper.id != paper_id)
            .limit(1)
            .execution_options(**{INCLUDE_DELETED: True})
        ).first()
        is not None
    )


def _scheme_key_in_use(
    session: Session,
    key: str,
    *,
    paper_id: uuid.UUID | None = None,
    except_batch: uuid.UUID | None = None,
) -> bool:
    """Does any row other than ``paper_id`` (and ``except_batch``) still name ``key``?

    Other papers (soft-deleted too), batches, and uploads whose sibling scheme it is. With no
    ``paper_id`` every paper counts: the caller is a batch that has none of its own.
    """
    paper_stmt = select(TeacherPaper.id).where(TeacherPaper.scheme_storage_path == key).limit(1)
    if paper_id is not None:
        paper_stmt = paper_stmt.where(TeacherPaper.id != paper_id)
    batch_stmt = select(TeacherUploadBatch.id).where(TeacherUploadBatch.scheme_storage_path == key)
    if except_batch is not None:
        batch_stmt = batch_stmt.where(TeacherUploadBatch.id != except_batch)
    deleted_too = {INCLUDE_DELETED: True}
    if session.scalars(paper_stmt.execution_options(**deleted_too)).first() is not None:
        return True
    if session.scalars(batch_stmt.limit(1)).first() is not None:
        return True
    directory = key.rsplit("/", 1)[0] + "/"
    siblings = session.scalars(
        select(Upload.storage_path)
        .where(Upload.storage_path.startswith(directory, autoescape=True))
        .execution_options(**deleted_too)
    )
    return any(_scheme_path(path) == key for path in siblings)


_scheme_path = sibling_scheme_key


__all__ = ["DEFAULT_PURGE_LIMIT", "purge_expired_papers", "purge_expired_teacher_papers"]
