"""The life of a claimed generation: lease, fence, expiry, bound (design v17 §§4.1, 2.2, 2.3).

A feature run is one ``marking_generations`` row. Its claim is inserted ``claimed`` with a queue
window and no token; one worker acquires it; every write that worker makes passes the fence below;
a run that dies or never starts is turned into ``failed`` by the next claim, finish, delete or
drain. This module is that middle part. Every function takes the caller's
:class:`~sqlalchemy.orm.Session`, works inside its transaction and never commits; a refusal raises
and the caller's rollback undoes any partial write.

**Locks (§4.1).** Feature switches (``FOR SHARE``, main then MCQ) → a student upload's progress row
(if any) then the upload, or a teacher paper's batch then the paper → the record's generations by
id. :func:`lock` takes them in that order and returns a :class:`Locked`; the functions that need the
locks take it as an argument, so none can run without them. No model, storage or mail call belongs
under them.

**The database clock.** Every lease judgement uses ``clock_timestamp()`` in a statement that runs
after the locks are held. ``now()`` is the transaction's start, which a long lock wait leaves
behind the lease's end.

**The claim entry.** :mod:`lemely.db.missing_pages_claim` is the one function that inserts a
``claimed`` row. It takes :func:`lock`, authorizes the actor, calls :func:`expire_overdue_claims`,
applies the refusals (:func:`check_run_bound` and the windows, bound and identity format defined
here), claims the record on the main lane through slice 2's session-taking ``claim_run_in`` and
inserts the row, all in the caller's one transaction.

**What the later writers take from here.** A draft or finish writer calls :func:`begin_fenced`
(the fence, which renews the lease), then :func:`check_no_relabel` before it stores an ``unknown``
basis (the run's own proof counts, not only an earlier run's), and ends a run that produced nothing
with :func:`end_without_result`, which also leaves a processing record its main run still owns
``failed``. A write with no lease token is refused (:func:`begin_fenced`).
"""

from __future__ import annotations

import re
import uuid
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, InvalidRequestError, OperationalError

from lemely.db import missing_pages_repo as _pages
from lemely.db.missing_pages_repo import (
    PARTIAL_SCOPES,
    FeatureOffError,
    MissingPagesError,
    NotFoundError,
    ShapeError,
    Switches,
    lock_switches,
    require_feature_on,
)
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import MarkingGeneration
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.released_attempt import lock_paper_chain

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from datetime import datetime

    from sqlalchemy.orm import Session

# --- the proposed values (v17 §4.1.1 and §2.3; "to be confirmed at build", D1 A) ----------------

#: A lease: the longest permitted gap between two fenced writes.
LEASE = timedelta(minutes=15)

#: How long a claim may wait to be acquired, by lane and role.
_QUEUE_WINDOWS: Mapping[tuple[str, bool], timedelta] = {
    ("main", True): timedelta(minutes=15),
    ("side", True): timedelta(minutes=60),
    ("main", False): timedelta(minutes=20),
    ("side", False): timedelta(minutes=20),
}

#: At most this many acquired feature runs per record in :data:`RUN_BOUND_WINDOW`, both lanes.
RUN_BOUND = 2
RUN_BOUND_WINDOW = timedelta(hours=24)

#: The progress stage a run commits while it waits for the process's run slot (§4.1.1, "Renew").
QUEUED_STAGE = "queued"

WORKER_LOST = "worker_lost"
QUEUE_EXPIRED = "queue_expired"
MISSING_FOUND_EARLIER = "missing_found_earlier"

_PROVEN_BASES = frozenset({"known_missing", "known_missing_zero"})
_END_STATES = frozenset({"held", "failed"})
_CLEARED_STATES = frozenset({"held", "failed", "superseded", "withdrawn"})
_HOLD_REASON_CODE = r"^[a-z_]{1,40}$"
_CLAIM_SEPARATOR = "\n"

_DT = sa.DateTime(timezone=True)


def queue_window(*, lane: str, teacher: bool) -> timedelta:
    """The queue window a claim of this lane and role starts with (§4.1.1, "Waiting in line")."""
    return _QUEUE_WINDOWS[(lane, teacher)]


@dataclass(frozen=True, slots=True)
class LeasePolicy:
    """The lease length and the two ordinary clocks a main-lane lease must never outlive.

    Teacher: the paper's ``updated_at`` clock (``GradingSettings.stale_run_after_seconds``, 900 s
    unless configured); each renewal moves it. Student: ``MARKING_RUN_STALE_AFTER`` (30 minutes) of
    silence on ``uploads.updated_at``, which an ordinary run restamps each time it confirms its
    claim (``StudentUploadRepository.confirm_run``), so a feature run that never confirms ends
    where the clock would let an ordinary claim take the upload. A test pins both defaults to the
    pin's own values.

    The worker entry points and the claim take the policy keyword-only with no default, and
    production builds it once (``lemely.web.deps.get_lease_policy``) from the same setting the
    ordinary teacher claim reads, so the lease, the screen and an ordinary regrade share one clock.
    :data:`DEFAULT_POLICY` is for tests.
    """

    lease: timedelta = LEASE
    teacher_main_stale_after: timedelta = timedelta(seconds=900)
    student_main_stale_after: timedelta = timedelta(minutes=30)


DEFAULT_POLICY = LeasePolicy()


# --- errors ----------------------------------------------------------------------------------


class StaleGenerationError(MissingPagesError):
    """A worker write the fence refuses (409 ``stale_generation``); nothing was written.

    ``reason`` names the predicate that failed, for logs and tests; it is never shown.
    """

    def __init__(self, reason: str) -> None:
        super().__init__("stale_generation")
        self.reason = reason


class TryLaterError(MissingPagesError):
    """The record has used its acquired runs for the day (429 ``try_later``)."""

    status = 429

    def __init__(self) -> None:
        super().__init__("try_later")


# --- claim identity (v17 §6.1) -------------------------------------------------------------


def make_claim_identity(photos: str, paper: str | None) -> str:
    """The one text value a claim pins: its photos part and its confirmed paper (may be empty).

    The scan, crops and their hashes make the photos part. The stamp and attempt are not in it (they
    have their own columns), and neither is the scheme: a changed scheme is not a changed claim.
    """
    for part in (photos, paper or ""):
        if _CLAIM_SEPARATOR in part:
            raise ValueError("a claim identity part cannot contain the separator")
    return f"{photos}{_CLAIM_SEPARATOR}{paper or ''}"


def split_claim_identity(identity: str) -> tuple[str, str]:
    """``(photos, paper)``; text with no separator is all photos and names no paper."""
    photos, _, paper = identity.partition(_CLAIM_SEPARATOR)
    return photos, paper


@dataclass(frozen=True, slots=True)
class CurrentInputs:
    """What the record's inputs are now, as the caller derives them from the locked record.

    ``photos`` is the physical identity (tenant, record, scan object and hash, crop order) a
    generation compares before it has resolved anything; ``revision`` is the ``input_revision`` the
    generation compares once it has.
    """

    photos: str
    revision: str | None = None


# --- locks -----------------------------------------------------------------------------------


@dataclass(slots=True)
class Locked:
    """A record and its generations, locked in §4.1 order until the transaction ends.

    ``switches`` is ``None`` when the caller asked for none (cleanup that only restricts needs no
    feature permission). ``official_attempt`` is a student upload's ``COALESCE(progress.attempt,
    0)`` read under the progress lock, and ``0`` for a teacher paper.
    """

    switches: Switches | None
    record: Upload | TeacherPaper
    generations: list[MarkingGeneration]
    official_attempt: int


#: How many times :func:`lock` starts over, at most, when the record's first progress row appears
#: while it queues for the upload (a restart needs one extra lap; a third means something is wrong).
_LOCK_LAPS = 3

#: Bounds every lock wait of :func:`lock` that its caller has not already bounded; the value the
#: claim and the delete paths use (a test pins that).
_LOCK_TIMEOUT = "5s"
#: A lock wait that ended without the work: the wait ran out (``55P03``), or the database aborted
#: this transaction to break a cycle (``40P01``). Either way nothing was written and the caller
#: may try again.
RETRYABLE_LOCK_FAILURES = frozenset({"55P03", "40P01"})


class LockOrderError(MissingPagesError):
    """The §4.1 locks could not be taken in order after :data:`_LOCK_LAPS` laps (503 ``try_again``).

    Nothing was written; the caller's rollback releases everything and it may try again.
    """

    status = 503

    def __init__(self) -> None:
        super().__init__("try_again")


class LockBusyError(LockOrderError):
    """A lock wait ran out or this transaction was a deadlock victim: 503 ``try_again``.

    The wait is bounded by :data:`_LOCK_TIMEOUT` (or the caller's own bound); the database picks
    the victim of a cycle. Nothing was written either way.
    """


@contextmanager
def _bounded_lock_waits(session: Session) -> Iterator[None]:
    """Bound every lock wait of the block by :data:`_LOCK_TIMEOUT`, unless the caller already did.

    ``SET LOCAL`` lasts to the end of the transaction, and the caller goes on using this one, so
    the value that was in force is read first and put back on the way out, whatever the outcome.
    A bound the caller set (the claim's, say) is its own and is left alone. After a database error
    that was not rolled back the transaction is aborted and the restore cannot run; the caller's
    rollback then ends the setting with everything else, so that case is skipped, not hidden.
    """
    previous = session.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one()
    if previous != "0":
        yield
        return
    session.execute(sa.text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
    try:
        yield
    finally:
        with suppress(DBAPIError, InvalidRequestError):  # aborted: the rollback restores it
            session.execute(
                sa.text("SELECT set_config('lock_timeout', :previous, true)"),
                {"previous": previous},
            )


def _progress_attempt(session: Session, upload_id: uuid.UUID, *, lock: bool) -> int | None:
    """The upload's official attempt, or ``None`` while it has no progress row."""
    stmt = sa.select(MarkingProgress.attempt).where(MarkingProgress.paper_id == upload_id)
    if lock:
        stmt = stmt.with_for_update()
    return session.execute(stmt).scalar_one_or_none()


def _lock_lap(
    session: Session,
    *,
    upload_id: uuid.UUID | None,
    paper_id: uuid.UUID | None,
    switches: bool,
) -> Locked | None:
    """One pass over the locks; ``None`` means a progress row appeared and the pass must restart."""
    held = lock_switches(session) if switches else None
    record: Upload | TeacherPaper | None
    attempt = 0
    if upload_id is not None:
        progress = _progress_attempt(session, upload_id, lock=True)
        record = session.execute(
            sa.select(Upload)
            .where(Upload.id == upload_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        # There was no row to lock first, so a row seen now was inserted while this pass queued for
        # the upload (the first official claim holds the upload before it inserts one). Its attempt
        # is not the 0 read before the wait, and it is not locked in order: start over, so the
        # next pass finds the row first (§4.1, "Missing progress row").
        if (
            progress is None
            and record is not None
            and _progress_attempt(session, upload_id, lock=False) is not None
        ):
            return None
        attempt = progress or 0
    elif paper_id is not None:
        record = lock_paper_chain(session, paper_id)
    else:
        record = None
    if record is None:
        raise NotFoundError
    column = (
        MarkingGeneration.upload_id
        if isinstance(record, Upload)
        else MarkingGeneration.teacher_paper_id
    )
    generations = list(
        session.scalars(
            sa.select(MarkingGeneration)
            .where(column == record.id)
            .order_by(MarkingGeneration.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    return Locked(held, record, generations, attempt)


def lock(
    session: Session,
    *,
    upload_id: uuid.UUID | None = None,
    paper_id: uuid.UUID | None = None,
    switches: bool = True,
) -> Locked:
    """Lock the switches (shared), the live record and its generations, in that order.

    A student upload locks its progress row (if one exists) before the upload, the order the pinned
    claim takes, so the two cannot deadlock. A teacher paper goes through
    :func:`~lemely.db.released_attempt.lock_paper_chain` (batch, then paper). Raises
    :class:`NotFoundError` if the record is absent or soft-deleted.

    **No row, then a row (§4.1).** With no progress row there is nothing to lock first, and the
    attempt is 0. If a row is there once the upload is held, the first official claim ran while
    this call queued, so the attempt it read is stale. Each pass runs in a savepoint; that pass is
    rolled back, which releases every lock it took (and nothing the caller took earlier), and the
    locks are taken again from the top, now in order. At most :data:`_LOCK_LAPS` passes, then
    :class:`LockOrderError`.

    **Bounded waits.** The retry is bounded in time as well as in laps: every lock wait here ends
    after :data:`_LOCK_TIMEOUT` unless the caller already set a ``lock_timeout`` (that bound is
    kept). A wait that ran out, or a deadlock the database broke by aborting this pass, rolls the
    pass back and raises :class:`LockBusyError` (a :class:`LockOrderError`); any other database
    error propagates unchanged. The value in force is put back before this returns or raises.
    """
    with _bounded_lock_waits(session):
        for _ in range(_LOCK_LAPS):
            lap = session.begin_nested()
            try:
                locked = _lock_lap(
                    session, upload_id=upload_id, paper_id=paper_id, switches=switches
                )
            except OperationalError as exc:
                if lap.is_active:
                    lap.rollback()
                if getattr(exc.orig, "sqlstate", None) in RETRYABLE_LOCK_FAILURES:
                    raise LockBusyError from None
                raise
            except BaseException:
                if lap.is_active:
                    lap.rollback()
                raise
            if locked is None:
                lap.rollback()
                continue
            lap.commit()
            return locked
    raise LockOrderError


def lock_generation(
    session: Session, generation_id: uuid.UUID, *, switches: bool = True
) -> tuple[Locked, MarkingGeneration]:
    """:func:`lock` for the record a generation belongs to, and that generation (now locked).

    The record a generation belongs to never changes, so reading the pointer before the locks is
    safe. Raises :class:`NotFoundError` for an unknown generation or a deleted record.
    """
    pointer = session.execute(
        sa.select(MarkingGeneration.upload_id, MarkingGeneration.teacher_paper_id).where(
            MarkingGeneration.id == generation_id
        )
    ).first()
    if pointer is None:
        raise NotFoundError
    locked = lock(
        session, upload_id=pointer.upload_id, paper_id=pointer.teacher_paper_id, switches=switches
    )
    generation = next((g for g in locked.generations if g.id == generation_id), None)
    if generation is None:
        raise NotFoundError
    return locked, generation


# --- the fence's lock-derived predicates -----------------------------------------------------


def _switches_current(generation: MarkingGeneration, switches: Switches | None) -> bool:
    """Open, and claimed in the current epochs (main always; MCQ for an MCQ or unknown format)."""
    if switches is None:
        return False
    try:
        require_feature_on(switches, format=generation.format)
    except FeatureOffError:
        return False
    if switches.main is None or generation.main_epoch != switches.main.epoch:
        return False
    return generation.format == "theory" or (
        switches.mcq is not None and generation.mcq_epoch == switches.mcq.epoch
    )


def _stale_reason(
    locked: Locked,
    generation: MarkingGeneration,
    inputs_of: Callable[[Upload | TeacherPaper], CurrentInputs],
) -> str | None:
    """The first lock-derived predicate a write fails, or ``None`` if the generation may proceed.

    Run after the locks are held, so the record, the progress row and the switches are the ones
    that stay until commit. The token and the lease are not here: they are judged by the one
    conditional update in :func:`_extend`, on the database clock.
    """
    if generation.state != "claimed":
        return "state"
    if not _switches_current(generation, locked.switches):
        return "epoch"
    record = locked.record
    if isinstance(record, TeacherPaper):
        if generation.run_stamp != record.run_started_at:
            return "stamp"
    elif generation.run_attempt != locked.official_attempt:
        return "attempt"
    current = inputs_of(record)
    if generation.input_revision is not None:
        if current.revision != generation.input_revision:
            return "inputs"
    elif current.photos != split_claim_identity(generation.claim_identity)[0]:
        return "inputs"
    return None


# --- acquire, fence, renew ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Acquired:
    """The winning worker's lease. ``known_missing_earlier`` is the §2.2 no-relabel flag."""

    lease_token: uuid.UUID
    lease_expires_at: datetime
    known_missing_earlier: bool


def _extend(
    session: Session,
    locked: Locked,
    generation: MarkingGeneration,
    *,
    token: uuid.UUID | None,
    acquiring: bool,
    policy: LeasePolicy,
) -> datetime | None:
    """The one conditional update behind acquire and every fenced write; ``None`` if no row matched.

    ``acquiring`` sets a fresh token and requires none to be set; otherwise the stored token must
    be set and equal ``token``, and a missing ``token`` matches nothing (``col = NULL`` is rendered
    ``IS NULL``, which would match every claim nobody has acquired). Either way the row must still
    be ``claimed`` and its lease must end after
    ``clock_timestamp()``, read now that the locks are held. The new end is a full lease, capped on
    the main lane by the ordinary clock it must not outlive (a teacher lease is also shortened to
    it and moves ``teacher_papers.updated_at``; a student lease ends at the upload's last write
    plus its clock, and work past that cannot start). Side runs have no ordinary clock.
    """
    if token is None:  # no token is not "any row without one": the null that IS NULL would match
        return None
    now = sa.func.clock_timestamp(type_=_DT)
    record = locked.record
    length = policy.lease
    ceiling: datetime | None = None
    if generation.lane == "main":
        if isinstance(record, TeacherPaper):
            length = min(length, policy.teacher_main_stale_after)
        else:
            ceiling = record.updated_at + policy.student_main_stale_after
    expiry: sa.ColumnElement[datetime] = now + length
    where = [
        MarkingGeneration.id == generation.id,
        MarkingGeneration.state == "claimed",
        MarkingGeneration.lease_expires_at > now,
    ]
    values: dict[str, object] = {}
    if ceiling is not None:
        expiry = sa.func.least(expiry, sa.literal(ceiling, _DT))
        where.append(sa.literal(ceiling, _DT) > now)
    values["lease_expires_at"] = expiry
    if acquiring:
        where.append(MarkingGeneration.lease_token.is_(None))
        values.update(lease_token=token, lease_acquired_at=now)
    else:
        where += [
            MarkingGeneration.lease_token.is_not(None),
            MarkingGeneration.lease_token == token,
        ]
    updated = session.execute(
        sa.update(MarkingGeneration)
        .where(*where)
        .values(**values)
        .returning(MarkingGeneration.lease_expires_at)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if updated is None:
        return None
    if generation.lane == "main" and isinstance(record, TeacherPaper):
        # Each renewal moves the paper's clock, as today's progress writes do (§4.1.1).
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == record.id)
            .values(updated_at=now)
            .execution_options(synchronize_session=False)
        )
    session.refresh(generation)
    return updated


def acquire(
    session: Session,
    *,
    generation_id: uuid.UUID,
    inputs_of: Callable[[Upload | TeacherPaper], CurrentInputs],
    policy: LeasePolicy,
) -> Acquired | None:
    """Worker start: win the claim's one lease, or learn that this delivery did not (§4.1.1).

    Under the locks, one conditional update sets a fresh random token, ``lease_acquired_at`` and a
    full lease, only if no token is set, the row is ``claimed`` and its queue window has not ended.
    Only the first delivery wins. A duplicate, a redelivery, a job that waited past its window, a
    claim an ordinary run has overtaken, a deleted record, a switch that is off or an epoch that
    moved all match nothing: ``None``, and the worker exits **before any paid call**. A caller that
    loses the commit's outcome must treat it as not won.

    ``Acquired.known_missing_earlier`` is the §2.2 flag: an earlier run proved pages missing on
    these photos, so a run that cannot start Step A must hold ``missing_found_earlier`` before any
    paid call, and nothing may finish it as ``unknown`` (:func:`check_no_relabel`).
    """
    try:
        locked, generation = lock_generation(session, generation_id)
    except NotFoundError:
        return None
    if _stale_reason(locked, generation, inputs_of) is not None:
        return None
    token = uuid.uuid4()
    expires = _extend(session, locked, generation, token=token, acquiring=True, policy=policy)
    if expires is None:
        return None
    return Acquired(token, expires, known_missing_earlier(locked, generation))


@dataclass(frozen=True, slots=True)
class Fenced:
    """A generation a worker may write now, with everything locked until commit."""

    locked: Locked
    generation: MarkingGeneration
    lease_expires_at: datetime


def begin_fenced(
    session: Session,
    *,
    generation_id: uuid.UUID,
    lease_token: uuid.UUID,
    inputs_of: Callable[[Upload | TeacherPaper], CurrentInputs],
    policy: LeasePolicy,
) -> Fenced:
    """The write fence (§4.1): lock, check every predicate, extend the lease, hand back the row.

    Under the §4.1 locks a worker write requires all of: the row ``claimed``; ``lease_token`` the
    worker's; a lease that ends after ``clock_timestamp()`` read after the locks; the teacher
    stamp or student attempt unchanged (an ordinary run still ends a feature run); the inputs the
    row was claimed on (``input_revision``, or before resolution the photos part of
    ``claim_identity``) current, as ``inputs_of(record)`` reports them from the locked record; the
    record live; and the switches open in the epochs the row was claimed in. Anything else raises
    :class:`StaleGenerationError` and writes nothing, ``held`` and ``failed`` included.

    A successful fence also renews the lease, so every fenced write and every check before a paid
    call extends it. The caller then writes through the returned row inside this transaction.

    A missing ``lease_token`` is refused before any lock: a worker with no token has acquired
    nothing, and ``renew``, ``write_progress`` and ``end_without_result`` all pass through here.
    """
    if lease_token is None:
        raise StaleGenerationError("token")
    try:
        locked, generation = lock_generation(session, generation_id)
    except NotFoundError:
        raise StaleGenerationError("gone") from None
    reason = _stale_reason(locked, generation, inputs_of)
    if reason is not None:
        raise StaleGenerationError(reason)
    held_token = generation.lease_token
    expires = _extend(
        session, locked, generation, token=lease_token, acquiring=False, policy=policy
    )
    if expires is None:
        raise StaleGenerationError("token" if held_token != lease_token else "lease")
    return Fenced(locked, generation, expires)


def renew(
    session: Session,
    *,
    generation_id: uuid.UUID,
    lease_token: uuid.UUID,
    inputs_of: Callable[[Upload | TeacherPaper], CurrentInputs],
    policy: LeasePolicy,
) -> datetime:
    """Check the fence and extend the lease: the check immediately before every paid call."""
    return begin_fenced(
        session,
        generation_id=generation_id,
        lease_token=lease_token,
        inputs_of=inputs_of,
        policy=policy,
    ).lease_expires_at


def write_progress(
    session: Session,
    *,
    generation_id: uuid.UUID,
    lease_token: uuid.UUID,
    inputs_of: Callable[[Upload | TeacherPaper], CurrentInputs],
    stage: str,
    detail: Mapping[str, object] | None = None,
    policy: LeasePolicy,
) -> datetime:
    """A fenced progress write: commit ``stage`` (and ``detail``) and extend the lease.

    The stage is what expiry reads to tell a run that waited in line (``queued``) from one that
    stopped (§4.1.1, "Expire"). Returns the new end of the lease.
    """
    fenced = begin_fenced(
        session,
        generation_id=generation_id,
        lease_token=lease_token,
        inputs_of=inputs_of,
        policy=policy,
    )
    fenced.generation.progress = {**(detail or {}), "stage": stage}
    session.flush()
    return fenced.lease_expires_at


# --- ending without a result ---------------------------------------------------------------


def _cleared_values() -> dict[str, object]:
    """Every column a row that ended without a result must hold empty (migration 0077 ``cleared``).

    JSON columns are set to SQL ``NULL`` explicitly: Python ``None`` would store the JSON value
    ``null``, which the constraint does not accept.
    """
    nothing = sa.null()
    return {
        "report": nothing,
        "report_sha256": nothing,
        "resolved_inputs": nothing,
        "scope_snapshot": nothing,
        "mark_scheme": nothing,
        "metadata_": nothing,
        "page_crops": nothing,
        "progress": nothing,
        "awarded_marks": nothing,
        "supplied_marks": nothing,
        "flagged_leaf_ids": [],
        "review_row_ids": [],
    }


def _check_reason(reason: str) -> None:
    if re.fullmatch(_HOLD_REASON_CODE, reason) is None:
        raise ShapeError("reason")


def clear_generation(
    session: Session, generation_id: uuid.UUID, *, state: str, reason: str
) -> None:
    """End one generation without a result: set its state and reason, clear all content.

    The basis, ``evidence_version``, ``claim_identity``, ``input_revision``, format and lease
    fields stay (§6.1): the no-relabel check and the 24-hour bound need them. The caller must hold
    the record and generation locks, and has judged that the row may end (a fenced worker, an
    expired lease, or a delete, finish or drain that supersedes it). ``state`` is one of ``held``,
    ``failed``, ``superseded`` and ``withdrawn``; ``reason`` is a fixed code, never text.
    """
    if state not in _CLEARED_STATES:
        raise ShapeError("state")
    _check_reason(reason)
    session.execute(
        sa.update(MarkingGeneration)
        .where(MarkingGeneration.id == generation_id)
        .values(
            state=state,
            hold_reason=reason,
            finished_at=sa.func.clock_timestamp(type_=_DT),
            **_cleared_values(),
        )
        .execution_options(synchronize_session=False)
    )


def end_without_result(
    session: Session,
    *,
    generation_id: uuid.UUID,
    lease_token: uuid.UUID,
    inputs_of: Callable[[Upload | TeacherPaper], CurrentInputs],
    state: str,
    reason: str,
    policy: LeasePolicy,
) -> None:
    """A fenced ``held`` or ``failed``: the worker ends its own generation and clears its content.

    A worker that has lost its lease cannot do even this (§4.1.1, "What an old worker can still
    cost"); its row waits for expiry.
    """
    if state not in _END_STATES:
        raise ShapeError("state")
    _check_reason(reason)
    fenced = begin_fenced(
        session,
        generation_id=generation_id,
        lease_token=lease_token,
        inputs_of=inputs_of,
        policy=policy,
    )
    clear_generation(session, generation_id, state=state, reason=reason)
    if fenced.generation.lane == "main":
        _fail_owned_record(
            session,
            fenced.locked,
            stamp=fenced.generation.run_stamp,
            attempt=fenced.generation.run_attempt,
            scope=fenced.generation.scope,
        )
        session.expire(fenced.locked.record)
    session.refresh(fenced.generation)


def _fail_owned_record(
    session: Session,
    locked: Locked,
    *,
    stamp: datetime | None,
    attempt: int | None,
    scope: str,
) -> None:
    """A main partial or unknown run that ended with no result frees the record it still owns.

    §4.1 "Record status after a run" and §4.1.1 "Expire": a main claim keeps the record
    ``processing`` for legacy exclusion, so a partial or unknown one that ends without a result
    leaves it ``failed``, which the pinned claim then admits, instead of stranded until the
    ordinary stale clock. A ``complete`` scope (a teacher main run) keeps today's behaviour and is
    left alone. Only the exact owner does this, and only from ``processing``: a record an ordinary
    run took over (another stamp or attempt), finished, or reset is left alone, and a side claim
    never calls this (it never touched the status).
    """
    if scope not in PARTIAL_SCOPES:
        return
    record = locked.record
    # The stamp and attempt conditions below repeat the write fence's: defence in depth.
    if isinstance(record, TeacherPaper):
        session.execute(
            sa.update(TeacherPaper)
            .where(
                TeacherPaper.id == record.id,
                TeacherPaper.status == UploadStatus.processing,
                TeacherPaper.run_started_at.is_not_distinct_from(stamp),
            )
            .values(status=UploadStatus.failed)
            .execution_options(synchronize_session=False)
        )
    elif attempt == locked.official_attempt:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == record.id, Upload.status == UploadStatus.processing)
            .values(status=UploadStatus.failed)
            .execution_options(synchronize_session=False)
        )


# --- expiry ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExpiredClaim:
    """A claim :func:`expire_overdue_claims` ended, and why."""

    generation_id: uuid.UUID
    reason: str


def expire_overdue_claims(session: Session, locked: Locked) -> list[ExpiredClaim]:
    """Turn every ``claimed`` row of the record whose lease has ended into ``failed`` (§4.1.1).

    Judged only on ``clock_timestamp()``, in a statement that runs under the locks. The reason is
    ``queue_expired`` when the row was never acquired or its last committed stage is ``queued``
    (it waited, so it is not reported as a job that stopped), and ``worker_lost`` otherwise; its
    content is cleared and its basis, evidence version and lease fields kept. A read never calls
    this: the next claim, official finish, delete or drain does, and none of them needs an active
    feature permission.

    Main lane: if the expired partial or unknown generation still owns the teacher stamp or the
    student attempt and the record is ``processing``, the record becomes ``failed`` in the same
    transaction, so the pinned claim condition admits the next run (a ``complete`` scope keeps
    today's behaviour). A side claim never touches the record's status.
    """
    candidates = [g.id for g in locked.generations if g.state == "claimed"]
    if not candidates:
        return []
    waited = sa.or_(
        MarkingGeneration.lease_token.is_(None),
        MarkingGeneration.progress["stage"].astext == QUEUED_STAGE,
    )
    reason = sa.case((waited, QUEUE_EXPIRED), else_=WORKER_LOST)
    now = sa.func.clock_timestamp(type_=_DT)
    rows = session.execute(
        sa.update(MarkingGeneration)
        .where(
            MarkingGeneration.id.in_(candidates),
            MarkingGeneration.state == "claimed",
            MarkingGeneration.lease_expires_at <= now,
        )
        .values(state="failed", hold_reason=reason, finished_at=now, **_cleared_values())
        .returning(
            MarkingGeneration.id,
            MarkingGeneration.lane,
            MarkingGeneration.run_stamp,
            MarkingGeneration.run_attempt,
            MarkingGeneration.scope,
            MarkingGeneration.hold_reason,
        )
        .execution_options(synchronize_session=False)
    ).all()
    record = locked.record
    for row in rows:
        if row.lane == "main":
            _fail_owned_record(
                session, locked, stamp=row.run_stamp, attempt=row.run_attempt, scope=row.scope
            )
    if rows:
        for generation in locked.generations:
            session.expire(generation)
        session.expire(record)
    return [ExpiredClaim(row.id, row.hold_reason) for row in rows]


def expire_claims_for(
    session: Session, *, upload_id: uuid.UUID | None = None, paper_id: uuid.UUID | None = None
) -> list[ExpiredClaim]:
    """:func:`expire_overdue_claims` for a record: take its locks (no switches) and run it.

    A deleted record has nothing to expire here (delete retires its own claims): empty list.
    """
    try:
        locked = lock(session, upload_id=upload_id, paper_id=paper_id, switches=False)
    except NotFoundError:
        return []
    return expire_overdue_claims(session, locked)


# --- the 24-hour bound -----------------------------------------------------------------------


def acquired_runs_in_window(session: Session, locked: Locked) -> int:
    """Acquired feature runs of this record in the last day, whatever their end state, both lanes.

    Counted from ``lease_acquired_at``, so a crashed run counts (it may have cost money) and one
    that never acquired does not. Needs the record lock, which a :class:`Locked` proves.
    """
    record = locked.record
    column = (
        MarkingGeneration.upload_id
        if isinstance(record, Upload)
        else MarkingGeneration.teacher_paper_id
    )
    return session.execute(
        sa.select(sa.func.count())
        .select_from(MarkingGeneration)
        .where(
            column == record.id,
            MarkingGeneration.lease_acquired_at
            > sa.func.clock_timestamp(type_=_DT) - RUN_BOUND_WINDOW,
        )
    ).scalar_one()


def check_run_bound(session: Session, locked: Locked) -> None:
    """Refuse a claim with 429 ``try_later`` once the record has :data:`RUN_BOUND` acquired runs."""
    if acquired_runs_in_window(session, locked) >= RUN_BOUND:
        raise TryLaterError


# --- no relabelling by retry (v17 §2.2) ------------------------------------------------------


def known_missing_earlier(locked: Locked, generation: MarkingGeneration) -> bool:
    """Did an earlier generation of this record prove pages missing on these photos and paper?

    Any earlier generation, either lane and any end state (the basis survives every clearing),
    whose basis is ``known_missing`` or ``known_missing_zero`` and whose evidence version is not on
    the denylist. The match is the claim's photos part and confirmed paper; a claim with no paper
    matches on the photos alone, so leaving the paper out is no way round it. The scheme is not
    part of the identity: a changed scheme does not start fresh.
    """
    photos, paper = split_claim_identity(generation.claim_identity)
    denied = _pages.EVIDENCE_DENYLIST
    for other in locked.generations:
        if other.generation >= generation.generation:
            continue
        if other.completeness_basis not in _PROVEN_BASES or other.evidence_version in denied:
            continue
        other_photos, other_paper = split_claim_identity(other.claim_identity)
        if other_photos == photos and (not paper or other_paper == paper):
            return True
    return False


def _proved_missing_now(generation: MarkingGeneration) -> bool:
    """Has this generation itself committed a proven-missing basis (Step B, or known-early)?"""
    return (
        generation.completeness_basis in _PROVEN_BASES
        and generation.evidence_version not in _pages.EVIDENCE_DENYLIST
    )


def check_no_relabel(locked: Locked, generation: MarkingGeneration, *, basis: str | None) -> None:
    """Refuse to finish ``generation`` as ``unknown`` once pages are proven missing.

    The proof is this generation's own committed basis (Step B commits it before any later check,
    and "that classification never returns to unknown: not in this run"), or an earlier
    generation's on the same photos and paper. Called at finish, under the locks, as
    :func:`acquire` reports the earlier-run fact at acquisition. Raises ``missing_found_earlier``.
    Finishing on a proven basis, or before any classification, is fine; ``input_revision`` still
    governs finish and publish separately.

    **Call it before assigning the new basis (or evidence version) to ``generation``.** The run's
    own proof is read from the loaded row, which is the committed value only until the caller
    overwrites it: a finish that sets ``unknown`` first would hide the proof from this check. Pass
    the basis about to be stored as ``basis`` instead. Re-selecting the row would not help, as a
    transaction reads its own flushed writes.
    """
    if basis == "unknown" and (
        _proved_missing_now(generation) or known_missing_earlier(locked, generation)
    ):
        raise MissingPagesError(MISSING_FOUND_EARLIER)
