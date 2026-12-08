"""The released-attempt writer (redesign L6, cover linking).

A teacher-marked paper becomes its student's :class:`~lemely.db.models.attempts.Attempt` only
while all of these hold: the paper's batch is released, the paper is ``complete`` with a stored
report, it is linked to a student, and it is live. :func:`sync_released_attempt_in` is the only
code that creates or retires such an attempt. It runs inside the caller's transaction, so a link
change, a finished run, a delete or a restore commits together with the attempt it implies, and
a failed write rolls back both.

**Lock order is the batch row, then the paper row** (:func:`lock_paper_chain`), the order every
writer of a batch takes. Sync adds the attempt row last. It never locks the other way round.

**Which attempt is current.** A paper keeps ``result_attempt_id`` until sync can retire that
attempt in the same transaction, so a regrade never orphans the previous attempt. The attempt is
current when it belongs to the paper's student (``user_id == student_id``) and is not a
foreign one (see below). Its ``recorded_at`` is the paper's run time, but only as a value: it
is never compared, because the run time identifies a claim, not a report. A finished run
(``replace=True``) always retires the live attempt and writes a new one from the stored report.
Every other caller keeps a current attempt, so a restore of an unchanged report brings back the
same attempt with its overrides and reviews. ``updated_at`` is not used: it moves on every
unrelated write and is the run's liveness signal (``claim_run``'s stale window), so the pointer
write must not move it.

**The last result stays through a rerun.** While a paper of the same linked student is processing
or failed, its live attempt stays visible and nothing is created or retired; a finished run
replaces it. Unlinking, relinking, declining, a demoted match and a delete retire it at once,
whatever the status. A released attempt carries no copied review items, but the student can open
some on it afterwards (a challenge, an unjudged piece of evidence). Retiring the attempt withdraws
the ones still open, in the same transaction and with ``withdrawn_at`` equal to the retirement
time; reinstating the same attempt reopens exactly those. Items a teacher resolved or dismissed,
items withdrawn for another reason, and the teacher's console items never change.

Only papers in an upload batch are touched. A paper from before cover linking has no batch, is
never released, and may point at a student's own attempt through ``link_student_paper``. An
attempt this module did not write (one with an upload, or not a past paper) is foreign: it is
never retired or reinstated, whatever a pointer says.

**A restore that cannot write the copy keeps the original.** When reinstating the retired attempt
fails every time, the restore brings the paper back without its copy and clears the pointer (the
student must not see stale marks). The attempt the paper's own delete retired is kept in
``retired_attempt_id``. The next sync reinstates exactly that attempt, with its overrides, reviews
and open items, while the student is the same and no run has finished: a finished run, a changed
or removed student, or any other withdrawal leaves it retired and clears the reference, and a
reference to a purged attempt is dropped and the copy written again.

A student who deletes the attempt themselves keeps it deleted: a current attempt that is
already soft-deleted is left alone rather than recreated, except by a finished run. A delete
of the paper retires its attempt at the paper's own ``deleted_at`` and a restore brings back
exactly that one, the same equality
:class:`~lemely.db.deletion_repo.TeacherPaperDeletionService` uses for review items.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from lemely.core.cover_match import claimed_student
from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import AccuracyReport, student_safe_review_reason
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import AttemptOrigin, ReviewStatus, UploadStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.session import INCLUDE_DELETED

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy import Row
    from sqlalchemy.orm import Session

    from lemely.db.attempt_repo import AttemptRepository


def lock_paper_chain(
    session: Session, paper_id: uuid.UUID, *, include_deleted: bool = False
) -> TeacherPaper | None:
    """Lock the paper's batch row, then the paper row; ``None`` if the paper is gone.

    ``include_deleted`` also finds a soft-deleted paper (finish, delete and restore need it).
    The returned row is freshly loaded under its lock.
    """
    options: dict[str, object] = {INCLUDE_DELETED: True} if include_deleted else {}
    head_stmt = select(TeacherPaper.uploaded_by, TeacherPaper.batch_id).where(
        TeacherPaper.id == paper_id
    )
    if not include_deleted:
        head_stmt = head_stmt.where(TeacherPaper.deleted_at.is_(None))
    head = session.execute(head_stmt.execution_options(**options)).one_or_none()
    if head is None:
        return None
    batch_id = head.batch_id
    if batch_id is not None:
        session.execute(
            select(TeacherUploadBatch.id).where(TeacherUploadBatch.id == batch_id).with_for_update()
        )
    stmt = select(TeacherPaper).where(TeacherPaper.id == paper_id).with_for_update()
    if not include_deleted:
        stmt = stmt.where(TeacherPaper.deleted_at.is_(None))
    return session.scalars(stmt.execution_options(populate_existing=True, **options)).one_or_none()


def batch_holds_student(
    session: Session, paper_id: uuid.UUID, batch_id: uuid.UUID | None, student_id: uuid.UUID
) -> bool:
    """Does another live paper in the batch already hold ``student_id``?"""
    if batch_id is None:
        return False
    stmt = select(TeacherPaper.id).where(
        TeacherPaper.batch_id == batch_id,
        TeacherPaper.student_id == student_id,
        TeacherPaper.id != paper_id,
        TeacherPaper.deleted_at.is_(None),
    )
    return session.scalars(stmt.limit(1)).first() is not None


def stored_candidates(raw: list[object] | None) -> tuple[tuple[uuid.UUID, float], ...]:
    """A paper's stored ``link_candidates`` as the matcher sees them, best first."""
    return tuple(
        (uuid.UUID(str(c["studentId"])), float(c["score"]))  # type: ignore[index]
        for c in (raw or [])
    )


def batch_claims_student(
    session: Session, paper_id: uuid.UUID, batch_id: uuid.UUID | None, student_id: uuid.UUID
) -> bool:
    """Does another live ``weak`` paper in the batch still claim ``student_id``?

    A claim is what :func:`~lemely.core.cover_match.claimed_student` says it is. Two covers that
    read as one student are both left ``weak``, so nobody holds the student any more; a third
    cover of them must still find the claim the first two left.
    """
    if batch_id is None:
        return False
    stmt = select(TeacherPaper.link_candidates).where(
        TeacherPaper.batch_id == batch_id,
        TeacherPaper.id != paper_id,
        TeacherPaper.deleted_at.is_(None),
        TeacherPaper.link_state == "weak",
    )
    return any(
        claimed_student("weak", stored_candidates(raw)) == student_id
        for raw in session.scalars(stmt)
    )


def batch_has_student(
    session: Session, paper_id: uuid.UUID, batch_id: uuid.UUID | None, student_id: uuid.UUID
) -> bool:
    """Is ``student_id`` held or claimed by another live paper in the batch?

    The one rule for an ``auto`` link: a paper may stay or become ``auto`` for a student only if
    this is false. The marking job (``record_match``) and a restore both ask it, with the batch
    row already locked, so every writer of a paper's link in the batch waits and this reads a
    settled state. It takes no lock of its own.

    *Held* is another live paper linked to the student (``auto`` or ``confirmed``); *claimed* is
    another live ``weak`` paper that still reads as the student (:func:`batch_claims_student`).
    """
    return batch_holds_student(session, paper_id, batch_id, student_id) or batch_claims_student(
        session, paper_id, batch_id, student_id
    )


SYNC_FAILED = "The student's result could not be saved."
_TRIES = 3
#: Postgres deadlock_detected and serialization_failure: the transaction is dead, retry it whole.
_ABORT_STATES = frozenset({"40P01", "40001"})


class ReleasedAttemptSyncError(Exception):
    """Writing the student's attempt failed.

    The text is fixed on purpose and the cause is not chained: a database error carries the SQL
    parameters, which here include the student's answers, and the router logs and stores the
    text of whatever ``finish`` raises.
    """


class ReleasedAttemptRetryError(ReleasedAttemptSyncError):
    """The write was aborted by a deadlock or serialization failure; retry the transaction."""


def _run_stamp(paper: TeacherPaper) -> datetime:
    """The paper's run time: what its attempt records as ``recorded_at``."""
    return paper.run_started_at or paper.created_at


def _set_pointer(
    session: Session,
    paper_id: uuid.UUID,
    attempt_id: uuid.UUID | None,
    *,
    retired: uuid.UUID | None = None,
    retired_digest: str | None = None,
) -> None:
    """Point the paper at its attempt without moving ``updated_at`` (the run's liveness signal).

    ``retired`` is the reference a restore keeps for its retry (``retired_attempt_id``). Every
    pointer write sets it, so any change of the pointer drops a reference that no longer applies:
    only :func:`_withdraw_in` ever passes one.
    """
    session.execute(
        sa.update(TeacherPaper)
        .where(TeacherPaper.id == paper_id)
        .values(
            result_attempt_id=attempt_id,
            retired_attempt_id=retired,
            retired_report_digest=retired_digest,
            updated_at=TeacherPaper.updated_at,
        )
        .execution_options(synchronize_session="fetch")
    )


# An attempt this module wrote has no upload and is a past paper; anything else is a student's.
_OURS = (Attempt.upload_id.is_(None), Attempt.origin == AttemptOrigin.past_paper)


def has_released_copy_shape(attempt: Attempt) -> bool:
    """Whether this attempt could be a student's copy of a released teacher paper.

    Only :func:`sync_released_attempt_in` writes an attempt with no upload today, so this is true
    of every released copy, and of nothing a student marked from an upload. It is also true of an
    upload-less attempt made by other code (a test fixture, an old row): once the paper that
    points at a copy is gone nothing else tells the two apart, so callers that must not leak
    treat it as a copy.
    """
    return attempt.upload_id is None and attempt.origin is AttemptOrigin.past_paper


def released_copy_reason(attempt: Attempt, reason: str | None) -> str | None:
    """``reason`` as any teacher may read it: no integrity finding on a released copy.

    The integrity finding about a released paper belongs to the teacher's own console rows.
    A copy carries none of those, and its ``review_reason`` still holds the finding, so a
    review-queue row that reads it (a student's challenge) must not show it to anyone. A
    mixed reason keeps its other parts. Any other attempt is returned unchanged.
    """
    return student_safe_review_reason(reason) if has_released_copy_shape(attempt) else reason


def retire_attempt(session: Session, attempt_id: uuid.UUID, at: datetime) -> None:
    """Soft-delete a live attempt this module wrote, at ``at``, and withdraw its open items.

    The attempt row is locked first, as a student's own delete and a teacher's close lock it, so
    an item is never both closed by a teacher and withdrawn. The attempt's own open review items
    (a student's challenge, unjudged evidence) are withdrawn with ``withdrawn_at = at``, the
    equality :func:`reinstate_attempt` selects on. The teacher's console items hang off the paper,
    not the attempt, and are not touched. An attempt that was not live, or is not ours, changes
    nothing.
    """
    session.execute(
        select(Attempt.id)
        .where(Attempt.id == attempt_id)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True})
    ).all()
    retired = session.execute(
        sa.update(Attempt)
        .where(Attempt.id == attempt_id, Attempt.deleted_at.is_(None), *_OURS)
        .values(deleted_at=at)
        .returning(Attempt.id)
        .execution_options(synchronize_session=False)
    ).first()
    if retired is None:
        return
    session.execute(
        sa.update(ReviewQueueItem)
        .where(
            ReviewQueueItem.attempt_id == attempt_id, ReviewQueueItem.status == ReviewStatus.open
        )
        .values(status=ReviewStatus.withdrawn, withdrawn_at=at)
        .execution_options(synchronize_session=False)
    )


def reinstate_attempt(session: Session, attempt_id: uuid.UUID, retired_at: datetime) -> None:
    """Undo :func:`retire_attempt` for the retirement made at exactly ``retired_at``.

    Reopens the items that retirement withdrew (``withdrawn_at == retired_at``) and nothing else.
    """
    session.execute(
        select(Attempt.id)
        .where(Attempt.id == attempt_id)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True})
    ).all()
    reinstated = session.execute(
        sa.update(Attempt)
        .where(Attempt.id == attempt_id, Attempt.deleted_at == retired_at, *_OURS)
        .values(deleted_at=None)
        .returning(Attempt.id)
        .execution_options(synchronize_session=False)
    ).first()
    if reinstated is None:
        return
    session.execute(
        sa.update(ReviewQueueItem)
        .where(
            ReviewQueueItem.attempt_id == attempt_id,
            ReviewQueueItem.status == ReviewStatus.withdrawn,
            ReviewQueueItem.withdrawn_at == retired_at,
        )
        .values(status=ReviewStatus.open, withdrawn_at=None)
        .execution_options(synchronize_session=False)
    )


def _linked_attempt(
    session: Session, paper: TeacherPaper
) -> Row[tuple[uuid.UUID, uuid.UUID, datetime | None]] | None:
    """The attempt the paper points at, locked, if this module wrote it."""
    if paper.result_attempt_id is None:
        return None
    return session.execute(
        select(Attempt.id, Attempt.user_id, Attempt.deleted_at)
        .where(Attempt.id == paper.result_attempt_id, *_OURS)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True})
    ).one_or_none()


def _report_digest(paper: TeacherPaper) -> str | None:
    """Identify the stored report even across writes by an older revision."""
    if paper.report_json is None:
        return None
    content = json.dumps(paper.report_json, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _kept_copy(
    session: Session, paper: TeacherPaper, student_id: uuid.UUID
) -> Row[tuple[uuid.UUID, uuid.UUID, datetime | None]] | None:
    """The retired attempt a restore kept for this paper's retry, locked, if it still applies.

    It applies while this module wrote it, it is still retired, and it is ``student_id``'s. A row
    that is gone (purged), a live one or another student's is not the copy to reinstate.
    """
    if (
        paper.retired_attempt_id is None
        or paper.retired_report_digest is None
        or paper.retired_report_digest != _report_digest(paper)
    ):
        return None
    kept = session.execute(
        select(Attempt.id, Attempt.user_id, Attempt.deleted_at)
        .where(Attempt.id == paper.retired_attempt_id, *_OURS)
        .with_for_update()
        .execution_options(**{INCLUDE_DELETED: True})
    ).one_or_none()
    if kept is None or kept.user_id != student_id or kept.deleted_at is None:
        return None
    return kept


def _reinstate_kept(
    session: Session, paper: TeacherPaper, student_id: uuid.UUID
) -> uuid.UUID | None:
    """Bring back the copy a restore kept: the same attempt, with its overrides and reviews.

    The retirement time is read from the locked attempt row, which is what
    :func:`reinstate_attempt` selects the withdrawn items on. The pointer is set and the
    reference spent in one write.
    """
    kept = _kept_copy(session, paper, student_id)
    if kept is None:
        return None
    attempt_id, _, retired_at = kept
    if retired_at is None:
        return None
    reinstate_attempt(session, attempt_id, retired_at)
    _set_pointer(session, paper.id, attempt_id)
    return cast("uuid.UUID", attempt_id)


def withdraw_released_attempt_in(
    session: Session, paper: TeacherPaper, *, keep_retired_at: datetime | None = None
) -> None:
    """Retire the paper's live attempt now and clear the pointer (never leave stale marks).

    ``keep_retired_at`` is for a restore that could not reinstate the copy: an attempt that the
    paper's own delete retired at exactly that instant, for the paper's own student, is kept in
    ``retired_attempt_id`` so the next sync reinstates it rather than writing a new one. Every
    other call drops any reference (the report or the match changed): the old copy stays retired.
    """
    _translating(lambda: _withdraw_in(session, paper, keep_retired_at))


def _withdraw_in(session: Session, paper: TeacherPaper, keep_retired_at: datetime | None) -> None:
    linked = _linked_attempt(session, paper)
    kept: uuid.UUID | None = None
    if linked is not None:
        if linked.deleted_at is None:
            retire_attempt(session, linked.id, datetime.now(UTC))
        elif (
            keep_retired_at is not None
            and linked.deleted_at == keep_retired_at
            and paper.student_id == linked.user_id
        ):
            kept = linked.id
    if paper.result_attempt_id is not None or paper.retired_attempt_id != kept:
        _set_pointer(
            session,
            paper.id,
            None,
            retired=kept,
            retired_digest=_report_digest(paper) if kept is not None else None,
        )


def _sync_in(
    session: Session, paper: TeacherPaper, attempts: AttemptRepository, *, replace: bool
) -> uuid.UUID | None:
    """The body of :func:`sync_released_attempt_in`, run inside its error translation."""
    if paper.batch_id is None or paper.deleted_at is not None:
        # A delete already retired the attempt and kept the pointer for restore to use.
        return None
    released_at = session.scalar(
        select(TeacherUploadBatch.released_at).where(TeacherUploadBatch.id == paper.batch_id)
    )
    student_id = paper.student_id
    linked = _linked_attempt(session, paper)
    if released_at is not None and student_id is not None:
        if paper.status is not UploadStatus.complete:
            if linked is not None and linked.user_id == student_id:
                return linked.id if linked.deleted_at is None else None
            if linked is None and not replace and paper.report_json is not None:
                # The last result stays visible while a rerun is in flight or failed.
                reinstated = _reinstate_kept(session, paper, student_id)
                if reinstated is not None:
                    return reinstated
        elif paper.report_json is not None:
            if linked is not None and linked.user_id == student_id and not replace:
                return linked.id if linked.deleted_at is None else None
            if linked is not None and linked.deleted_at is None:
                retire_attempt(session, linked.id, datetime.now(UTC))
            if not replace:
                # The student and the stored report are what the kept copy was written for.
                reinstated = _reinstate_kept(session, paper, student_id)
                if reinstated is not None:
                    return reinstated
            attempt_id = _write_attempt(session, paper, student_id, attempts)
            _set_pointer(session, paper.id, attempt_id)  # spends the reference too
            return attempt_id
    if linked is not None and linked.deleted_at is None:
        retire_attempt(session, linked.id, datetime.now(UTC))
    if paper.result_attempt_id is not None or paper.retired_attempt_id is not None:
        _set_pointer(session, paper.id, None)  # the match changed: the old copy stays retired
    return None


def _write_attempt(
    session: Session, paper: TeacherPaper, student_id: uuid.UUID, attempts: AttemptRepository
) -> uuid.UUID:
    """Persist the student's copy of the stored report; fixed-text errors only."""
    retry = False
    attempt_id: uuid.UUID | None = None
    try:
        report = AccuracyReport.model_validate(paper.report_json)
        scheme = (
            MarkScheme.model_validate(paper.mark_scheme_json) if paper.mark_scheme_json else None
        )
        attempt_id = attempts._persist_in(
            session,
            owner=student_id,
            correction=report.correction,
            weaknesses=report.weaknesses,
            prediction=report.grade_prediction,
            origin=AttemptOrigin.past_paper,
            upload_id=None,
            recorded_at=_run_stamp(paper).isoformat(),
            mark_scheme=scheme,
            review_items=False,
        )
    except DBAPIError as exc:
        retry = getattr(exc.orig, "sqlstate", None) in _ABORT_STATES
    except Exception:
        attempt_id = None
    # Raised outside the handlers so the error carries no cause or context: a database error
    # holds SQL parameters, and these include the student's answers.
    if attempt_id is None:
        if retry:
            raise ReleasedAttemptRetryError(SYNC_FAILED)
        raise ReleasedAttemptSyncError(SYNC_FAILED)
    return attempt_id


def sync_released_attempt_in(
    session: Session, paper: TeacherPaper, attempts: AttemptRepository, *, replace: bool = False
) -> uuid.UUID | None:
    """Make the paper's attempt match what its state now allows; return the live attempt id.

    ``paper`` must have been locked through :func:`lock_paper_chain` in this transaction, so the
    batch's ``released_at`` read here cannot change underneath. Idempotent: calling it again
    writes nothing. ``replace`` is for a finished run: the live attempt is retired and a new one
    written from the stored report even when the student has not changed.

    While the paper of the same linked student is processing or failed, its live attempt stays
    (the last released result) and nothing is created or retired. Unlinking, relinking, an
    unfinished report or a delete retire it at once. A deleted paper is left alone: its delete
    retired the attempt and its pointer is what a restore reinstates.

    Raises:
        ReleasedAttemptSyncError: the attempt could not be written; nothing about the cause is
            kept. :class:`ReleasedAttemptRetryError` when the cause was a deadlock or a
            serialization abort. Any SQL error anywhere in the write is translated, so a caller's
            savepoint sees only these two.
    """
    return _translating(lambda: _sync_in(session, paper, attempts, replace=replace))


def sync_keeping_the_marking(
    session: Session,
    paper: TeacherPaper,
    attempts: AttemptRepository,
    *,
    replace: bool = False,
    reinstate_at: datetime | None = None,
) -> bool:
    """Sync in a savepoint so a failed student copy rolls back alone; ``True`` if it failed.

    ``reinstate_at`` is for a restore: the paper's retired attempt is brought back inside the
    same savepoint, so a failure there is handled like any other failure of the copy.

    On failure the live attempt is retired and the pointer cleared (never stale marks), and the
    caller keeps the rest of its transaction. A deadlock or serialization abort is raised as
    :class:`ReleasedAttemptRetryError` for the caller to retry its whole transaction: that
    releases the batch and paper locks, which a savepoint rollback does not.
    """
    try:
        with session.begin_nested():
            if (
                reinstate_at is not None
                and paper.batch_id is not None
                and paper.result_attempt_id is not None
            ):
                attempt_id = paper.result_attempt_id
                _translating(lambda: reinstate_attempt(session, attempt_id, reinstate_at))
            sync_released_attempt_in(session, paper, attempts, replace=replace)
    except ReleasedAttemptRetryError:
        raise
    except ReleasedAttemptSyncError:
        session.refresh(paper)
        # A restore keeps the copy it retired for the retry; any other failure drops it.
        withdraw_released_attempt_in(session, paper, keep_retired_at=reinstate_at)
        return True
    return False


def retry_on_abort[T](call: Callable[[], T]) -> T:
    """Run a whole transaction, retrying it after a deadlock or serialization abort.

    The abort may be raised by the student's copy (already translated to
    :class:`ReleasedAttemptRetryError`) or by any other statement of the transaction, as a raw
    database error. Out of tries it raises :class:`ReleasedAttemptRetryError` with no cause: the
    raw error holds SQL parameters, and these include the student's answers. Any other error
    is raised unchanged.
    """
    for _ in range(_TRIES - 1):
        try:
            return call()
        except ReleasedAttemptRetryError:
            continue
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) not in _ABORT_STATES:
                raise
    try:
        return call()
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) not in _ABORT_STATES:
            raise
    raise ReleasedAttemptRetryError(SYNC_FAILED)


def _translating[T](call: Callable[[], T]) -> T:
    """Run ``call``; turn any database error into the fixed-text errors, with no cause."""
    retry = False
    try:
        return call()
    except ReleasedAttemptSyncError:
        raise
    except DBAPIError as exc:
        retry = getattr(exc.orig, "sqlstate", None) in _ABORT_STATES
    # Raised outside the handler so the error carries no cause or context: a database error
    # holds SQL parameters, and these include the student's answers.
    if retry:
        raise ReleasedAttemptRetryError(SYNC_FAILED)
    raise ReleasedAttemptSyncError(SYNC_FAILED)


__all__ = [
    "SYNC_FAILED",
    "ReleasedAttemptRetryError",
    "ReleasedAttemptSyncError",
    "batch_claims_student",
    "batch_has_student",
    "batch_holds_student",
    "has_released_copy_shape",
    "lock_paper_chain",
    "reinstate_attempt",
    "released_copy_reason",
    "retire_attempt",
    "retry_on_abort",
    "stored_candidates",
    "sync_keeping_the_marking",
    "sync_released_attempt_in",
    "withdraw_released_attempt_in",
]
