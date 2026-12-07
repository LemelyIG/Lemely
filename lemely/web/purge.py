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
    return purged


def _purge_teacher_paper(
    session_factory: sessionmaker[Session],
    storage: StorageBackend,
    bucket: str,
    paper_id: uuid.UUID,
    cutoff: datetime,
) -> int:
    """Purge one console paper: its objects, then its row (review items cascade)."""
    with session_factory.begin() as session:
        paper = _lock_teacher_paper(session, paper_id)
        decision = None if paper is None else _teacher_paper_objects(paper, cutoff)
    if decision is None:
        return 0

    try:
        for path in decision:
            storage.delete(bucket, path)
    except ExternalServiceError:
        log.warning("purge_teacher_object_delete_failed", paper_id=str(paper_id), exc_info=True)
        return 0

    with session_factory.begin() as session:
        paper = _lock_teacher_paper(session, paper_id)
        if paper is None:
            # A concurrent pass took the same decision and finished first.
            log.info("purge_already_done", paper_id=str(paper_id))
            return 0
        if _teacher_paper_objects(paper, cutoff) != decision:
            log.error(
                "purge_teacher_paper_changed_after_object_delete",
                paper_id=str(paper_id),
                objects_deleted=True,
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
        return int(getattr(result, "rowcount", 0) or 0)


def _lock_teacher_paper(session: Session, paper_id: uuid.UUID) -> TeacherPaper | None:
    """Lock the console paper row, deleted or not; ``None`` if it is gone."""
    return session.scalars(
        select(TeacherPaper)
        .where(TeacherPaper.id == paper_id)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True}, populate_existing=True)
    ).one_or_none()


def _teacher_paper_objects(paper: TeacherPaper, cutoff: datetime) -> tuple[str, ...] | None:
    """The objects to delete for an expired paper, or ``None`` if it has not expired."""
    if paper.deleted_at is None or paper.deleted_at > cutoff:
        return None
    return tuple(p for p in (paper.storage_path, paper.scheme_storage_path) if p is not None)


_scheme_path = sibling_scheme_key


__all__ = ["DEFAULT_PURGE_LIMIT", "purge_expired_papers", "purge_expired_teacher_papers"]
