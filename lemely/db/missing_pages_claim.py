"""Claim admission: the one entry that inserts a ``claimed`` generation (v17 §§2.2, 4.1, 6.2).

A person asks for a feature run (the missing-pages mark of one record). The route has already run
the B3 decision, looked the format up in the frozen table and computed the photos identity, all
outside any lock; this module judges the request against the locked record and, if it is admitted,
writes the whole claim in the caller's one transaction: the main lane's record claim through slice
2's session-taking ``claim_run_in``, the expiry cleanup, and the new ``marking_generations`` row.
:mod:`~lemely.db.missing_pages_lifecycle` owns what happens to the row afterwards.

**One transaction, three outcomes.** :func:`claim_in` never commits. It *returns*
:class:`Admitted`, or :class:`Refused` for every refusal that follows the lock and the
authorization, so that the caller commits the expiry cleanup those refusals leave behind (an
expired claim turned ``failed`` and the record it owned freed is worth keeping even when this
request is turned away). It *raises* only when nothing may be written: :class:`NotFoundError` (a
stranger, an absent or a deleted record, so a stranger's request writes not even cleanup),
:class:`~lemely.db.missing_pages_lifecycle.LockOrderError` and a lock timeout
(:class:`LockBusyError`). :func:`claim` is that commit-then-raise wrapper.

**Locks (§4.1).** Switches ``FOR SHARE`` (main, MCQ) → a student's progress row (if one exists) then
the upload, or a teacher's batch then paper → the record's generations by id → attempts, read
without a lock. Every path that creates, deletes or restores an attempt takes the upload lock first,
so the set is stable while it is held. The ordinary ``claim_run_in``s lock the same progress and
upload rows, which this transaction already holds, so they add no new edge to the order.

**Authorization (twice: before any lock, then under the locks, before anything is written).** The
first read takes no lock, so a stranger who knows a record id never holds its row lock, even
briefly; the second decides, because ownership can change in between. Only the owner may claim: the
student who owns the upload, or the teacher who uploaded the paper (owner decision 114). A school
admin or platform admin who may *regrade* a paper may not claim it: a claim is paid for and only the
uploader can read its result (v17 §5.1). The role a token carries decides nothing here. The route's
verified-email and role guards stay at the route.

**The lane is never an input.** It is read from the locked rows: a student upload with a live
attempt, or a teacher paper with a stored report, already has an official result, so the run is a
``side`` run that never touches the official record; otherwise the run is ``main`` and claims the
record the ordinary way.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal, cast

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, InvalidRequestError, OperationalError

from lemely.db import missing_pages_lifecycle as life
from lemely.db import missing_pages_repo as pages
from lemely.db import teacher_paper_repo, upload_repo
from lemely.db.missing_pages_repo import (
    FeatureOffError,
    MissingPagesError,
    NotFoundError,
    ShapeError,
    require_feature_on,
    select_live_attempt,
)
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.models.missing_pages import MarkingGeneration
from lemely.db.models.teacher_papers import TeacherPaper

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable, Iterator
    from datetime import datetime

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.missing_pages_repo import Switches

Venue = Literal["student_web", "teacher_web"]

#: Called inside the claim's transaction once the generation row exists, before anything commits
#: (v17 §4.1.1 and the billing seam): the one place a run is reserved against a payer. It sees the
#: claimed row in its own session, so the reservation and the claim commit together or not at all.
#: Whatever it raises rolls the whole claim back, the expiry cleanup included.
OnAdmitted = Callable[["Session", "Admitted"], None]

_EVIDENCE_VERSION = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
_LEAF_KEY_MAX = 64

#: Bounds every lock wait of the claim; the same value the delete paths use (a test pins that).
_LOCK_TIMEOUT = "5s"
_DT = sa.DateTime(timezone=True)


# --- the request ----------------------------------------------------------------------------


def canonical_list(missing: Iterable[str]) -> tuple[str, ...]:
    """The list a person is shown, as the one form both sides digest: sorted, no repeats."""
    return tuple(sorted(set(missing)))


def list_digest(missing: Iterable[str]) -> str:
    """SHA-256 of the canonical list as compact JSON (``[]`` for no list).

    Order of ``missing`` does not matter. The route computes the digest of the list it showed the
    person, and the claim compares it with the list the admission now names (§2.2 item 4).
    """
    body = json.dumps(list(canonical_list(missing)), separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


#: The digest a person who was shown no list consents to (``Unproven``).
UNPROVEN_DIGEST = list_digest(())


@dataclass(frozen=True, slots=True)
class KnownEarly:
    """B3 proved exact absence before any read (§2 row 2): the pages that count as zero."""

    missing: tuple[str, ...]  # canonical leaf keys, non-empty
    evidence_version: str  # the reader/render/gate set that proved it


@dataclass(frozen=True, slots=True)
class Unproven:
    """Every non-cover image identified, completeness not proven (§2 row 4)."""


@dataclass(frozen=True, slots=True)
class Consent:
    """What the person agreed to: the list they saw, and where they agreed to it."""

    list_digest: str
    venue: Venue


@dataclass(frozen=True, slots=True)
class ClaimRequest:
    """Everything a claim needs. There is deliberately no lane field: the claim decides it.

    ``photos`` is the physical identity the person consented to, echoed back from the consent
    read and never recomputed by the caller at claim time (:func:`claim_in` compares it under the
    locks). ``format`` comes from the frozen table: it is always ``None`` when no paper is
    confirmed, and may be ``None`` for a confirmed paper whose format is not yet known (the paper
    stays pinned in the claim identity and the format stays NULL, v17 §6.2). ``actor_id`` is the
    validated token's user; ownership of the record is the whole authorization (owner decision 114),
    so the request carries no role.
    """

    actor_id: uuid.UUID
    upload_id: uuid.UUID | None
    paper_id: uuid.UUID | None
    photos: str
    confirmed_paper: str | None
    format: Literal["theory", "mcq"] | None
    admission: KnownEarly | Unproven
    consent: Consent
    #: SHA-256 of the page table the page check read (``question_paper_pages.table_sha256``), kept
    #: in ``scope_snapshot`` so a later regeneration of that data is attributable. ``None`` when
    #: the caller did not read one.
    page_table_sha256: str | None = None


def _valid_leaf_key(key: object) -> bool:
    return (
        isinstance(key, str)
        and 1 <= len(key) <= _LEAF_KEY_MAX
        and key.isprintable()
        and not any(c.isspace() for c in key)
    )


def validate_request(request: ClaimRequest) -> None:
    """Refuse a malformed request with :class:`ShapeError` before any database call (422).

    Shape only: whether the request is *current* (photos, list, evidence version) is judged under
    the locks and returned as a refusal.
    """
    if (request.upload_id is None) == (request.paper_id is None):
        raise ShapeError("record")
    try:
        life.make_claim_identity(request.photos, request.confirmed_paper)
    except ValueError:
        raise ShapeError("claim_identity") from None
    if not request.photos or request.confirmed_paper == "":
        raise ShapeError("claim_identity")
    if request.format is not None and request.confirmed_paper is None:
        raise ShapeError("format")  # a format is looked up from a paper; no paper, no format
    if request.format not in (None, "theory", "mcq"):
        raise ShapeError("format")
    expected_venue: Venue = "student_web" if request.upload_id is not None else "teacher_web"
    if request.consent.venue != expected_venue:
        raise ShapeError("venue")
    admission = request.admission
    if isinstance(admission, KnownEarly):
        if request.confirmed_paper is None:
            raise ShapeError("admission")  # no paper, no map, so absence cannot have been proven
        if not admission.missing or not all(_valid_leaf_key(k) for k in admission.missing):
            raise ShapeError("missing")
        if len(set(admission.missing)) != len(admission.missing):
            raise ShapeError("missing")
        if _EVIDENCE_VERSION.fullmatch(admission.evidence_version) is None:
            raise ShapeError("evidence_version")
    elif isinstance(admission, Unproven):
        if request.consent.list_digest != UNPROVEN_DIGEST:
            raise ShapeError("consent")
    else:
        raise ShapeError("admission")  # neither known type: never treat it as ``Unproven``
    if not re.fullmatch(r"[0-9a-f]{64}", request.consent.list_digest):
        raise ShapeError("consent")
    digest = request.page_table_sha256
    if digest is not None and not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ShapeError("page_table")


# --- outcomes -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Admitted:
    """The claim is written (not yet committed)."""

    generation_id: uuid.UUID
    generation: int
    lane: Literal["main", "side"]
    lease_expires_at: datetime
    expired: tuple[life.ExpiredClaim, ...]
    #: The lease, set only when the claim was acquired in the same request (a student side run,
    #: :func:`claim_and_acquire`). ``None`` means the row waits in its queue window for a worker.
    #:
    #: **Worker contract for a student side run.** This token is the only copy. The worker runs on
    #: ``acquired.lease_token`` (``renew``, ``write_progress``, ``begin_fenced``), handed over
    #: in-process, and must **never** call :func:`~lemely.db.missing_pages_lifecycle.acquire` for
    #: it: the row already holds its lease, so that second acquire matches nothing and returns
    #: ``None``, a worker that exits on ``None`` silently drops the run, and the run still counts
    #: toward the two daily runs. The token never goes to the browser (v17 §4.1.1): build the
    #: response from ``generation_id``, ``generation`` and ``lane`` and leave ``acquired`` out. It
    #: is kept out of ``repr`` so a log line of the whole outcome does not carry it; a
    #: field-by-field serialiser such as ``dataclasses.asdict`` would still include it, so do not
    #: use one here.
    #:
    #: A run that acquired here and never reaches its first fenced write still counts toward the
    #: bound; once the lease runs out it shows as ``worker_lost`` ("stopped before it finished"),
    #: not ``queue_expired`` (owner decision Q7: acquiring at the request is what counts).
    acquired: life.Acquired | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Refused:
    """A refusal that leaves a cleanup to commit."""

    code: str
    status: int
    expired: tuple[life.ExpiredClaim, ...]


#: The lifecycle's own class, so a wait that ran out inside ``life.lock`` and one that ran out in
#: the claim's other statements are the same error to the caller.
LockBusyError = life.LockBusyError


class CouldNotStartError(MissingPagesError):
    """The claim was admitted but the run could not be started (503 ``could_not_start``).

    Raised when the same-request acquire of a student side run matches nothing, which cannot
    happen under the locks the claim holds, so it is a fault and not a limit. It has a code of its
    own (owner decision 120) because ``try_later`` means exactly one thing, the real daily limit:
    a person who met a fault must never be told they have no tries left. Nothing was written, since
    the claim and the acquire are one transaction; trying again is safe and is not counted.
    """

    status = 503

    def __init__(self) -> None:
        super().__init__("could_not_start")


@contextmanager
def _busy_on_lock_timeout() -> Iterator[None]:
    """Turn a lock wait that ran out, or a deadlock victim, into a retryable 503."""
    try:
        yield
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) not in life.RETRYABLE_LOCK_FAILURES:
            raise
        raise LockBusyError from None


@contextmanager
def _bounded_lock_waits(session: Session) -> Iterator[None]:
    """Bound every lock wait of the block by :data:`_LOCK_TIMEOUT`, then put the old bound back.

    ``SET LOCAL`` lasts to the end of the transaction, and the caller may keep using this one, so
    the value that was in force is read first and restored on the way out, whatever the outcome.
    After a database error the transaction is aborted and the restore cannot run; the caller's
    rollback then ends the setting along with everything else, so that case is skipped, not hidden.
    """
    previous = session.execute(sa.text("SELECT current_setting('lock_timeout')")).scalar_one()
    session.execute(sa.text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
    try:
        yield
    finally:
        with suppress(DBAPIError, InvalidRequestError):  # aborted: the rollback restores it
            session.execute(
                sa.text("SELECT set_config('lock_timeout', :previous, true)"),
                {"previous": previous},
            )


def _authorized(record: Upload | TeacherPaper, request: ClaimRequest) -> bool:
    """Read under the locks: only the owner claims (owner decision 114).

    A student owns the upload; a teacher paper belongs to its uploader. A school admin or a
    platform admin who may regrade the paper may not claim it, whatever role the token carries:
    ownership is the one rule, here and in :func:`_authorized_unlocked`.
    """
    owner = record.user_id if isinstance(record, Upload) else record.uploaded_by
    return owner == request.actor_id


def owns_record(
    session: Session,
    *,
    actor_id: uuid.UUID,
    upload_id: uuid.UUID | None,
    paper_id: uuid.UUID | None,
) -> bool:
    """:func:`_authorized` read with no lock, for the record a request names.

    Run before any lock so a stranger who knows a record id never holds its row lock, even briefly.
    It is a gate and nothing more: ownership can change before the locks are taken, so the check
    under the locks stays and decides. An absent record is ``False`` here; a deleted one is found
    by :func:`~lemely.db.missing_pages_lifecycle.lock`. Public so a route can refuse a stranger
    before it does any work of its own (reading photographs), by this one rule and not a copy of it.
    """
    if upload_id is not None:
        owner = session.execute(
            sa.select(Upload.user_id).where(Upload.id == upload_id)
        ).scalar_one_or_none()
    else:
        owner = session.execute(
            sa.select(TeacherPaper.uploaded_by).where(TeacherPaper.id == paper_id)
        ).scalar_one_or_none()
    return owner == actor_id


def read_record(
    session: Session, *, upload_id: uuid.UUID | None, paper_id: uuid.UUID | None
) -> Upload | TeacherPaper | None:
    """The record a request names, read with no lock; ``None`` if it is absent or soft-deleted.

    For the readers that run outside every lock (the page count, the consent read). What they read
    is only a view: the claim judges the record again under its locks.
    """
    if upload_id is not None:
        return session.scalar(
            sa.select(Upload).where(Upload.id == upload_id, Upload.deleted_at.is_(None))
        )
    return session.scalar(
        sa.select(TeacherPaper).where(
            TeacherPaper.id == paper_id, TeacherPaper.deleted_at.is_(None)
        )
    )


def _authorized_unlocked(session: Session, request: ClaimRequest) -> bool:
    return owns_record(
        session,
        actor_id=request.actor_id,
        upload_id=request.upload_id,
        paper_id=request.paper_id,
    )


def _lane(session: Session, record: Upload | TeacherPaper) -> Literal["main", "side"]:
    """``side`` iff the record already has an official result, read from the locked rows.

    Attempt rows are read without a lock: every attempt create, delete and restore path takes the
    upload lock first, so the set cannot change while this transaction holds it.
    """
    if isinstance(record, TeacherPaper):
        return "side" if record.report_json is not None else "main"
    live = session.execute(select_live_attempt(record.id)).first()
    return "side" if live is not None else "main"


def _live_claim_exists(session: Session, record: Upload | TeacherPaper) -> bool:
    column = (
        MarkingGeneration.upload_id
        if isinstance(record, Upload)
        else MarkingGeneration.teacher_paper_id
    )
    return (
        session.execute(
            sa.select(MarkingGeneration.id)
            .where(column == record.id, MarkingGeneration.state == "claimed")
            .limit(1)
        ).first()
        is not None
    )


def _processing_and_not_lost(
    session: Session, record: Upload | TeacherPaper, policy: life.LeasePolicy
) -> bool:
    """Is the record ``processing`` with a clock that has not run out, judged on the database clock?

    ``clock_timestamp()``, not ``now()``: a lock wait leaves ``now()`` behind the moment the record
    stopped being live.
    """
    now = sa.func.clock_timestamp(type_=_DT)
    if isinstance(record, TeacherPaper):
        stmt = sa.select(TeacherPaper.id).where(
            TeacherPaper.id == record.id,
            TeacherPaper.status == UploadStatus.processing,
            TeacherPaper.updated_at >= now - policy.teacher_main_stale_after,
        )
    else:
        stmt = sa.select(Upload.id).where(
            Upload.id == record.id,
            Upload.status == UploadStatus.processing,
            Upload.updated_at >= now - policy.student_main_stale_after,
        )
    return session.execute(stmt).first() is not None


def _epochs(switches: Switches | None, format: str | None) -> tuple[int, int]:
    """The ``(main, mcq)`` epochs a claim is made in, or ``feature_off``.

    A theory claim runs with MCQ off but still snapshots the MCQ epoch (the ``epochs_at_claim``
    check), so an absent MCQ row fails closed for every format (owner answer 5).
    """
    if switches is None or switches.main is None or switches.mcq is None:
        raise FeatureOffError
    require_feature_on(switches, format=format)
    return switches.main.epoch, switches.mcq.epoch


def _refused(code: str, expired: tuple[life.ExpiredClaim, ...], status: int = 409) -> Refused:
    return Refused(code, status, expired)


@dataclass(frozen=True, slots=True)
class _RunKey:
    """What a generation pins of the official run, and the clock a main-lane lease must not pass."""

    attempt: int | None  # a student upload's progress attempt
    stamp: datetime | None  # a teacher paper's ``run_started_at``
    ceiling: datetime | None  # the ordinary clock's end; ``None`` on the side lane


def _claim_record(
    session: Session, locked: life.Locked, lane: Literal["main", "side"], policy: life.LeasePolicy
) -> _RunKey | None:
    """Claim the record on the main lane, or read the official run's key on the side lane.

    ``None`` means the ordinary claim matched nothing (a live ordinary run holds the record) and
    wrote nothing. The ordinary claims never commit (slice 2), so a failed insert afterwards rolls
    them back. Their UPDATEs use ``now()``, which the ORM cannot evaluate, so the record is
    re-read from the database under the held locks and the stale identity-map copy is never used.
    """
    record = locked.record
    if lane == "side":
        session.refresh(record)  # after the expiry cleanup, as the lane check read it
        if isinstance(record, TeacherPaper):
            return _RunKey(None, record.run_started_at, None)
        return _RunKey(locked.official_attempt, None, None)
    if isinstance(record, TeacherPaper):
        stale = policy.teacher_main_stale_after
        if not teacher_paper_repo.claim_run_in(session, record.id, stale_after=stale):
            return None
        session.refresh(record)
        return _RunKey(None, record.run_started_at, record.updated_at + stale)
    stale = policy.student_main_stale_after
    attempt = upload_repo.claim_run_in(session, record.id, stale_after=stale)
    if attempt is None:
        return None
    session.refresh(record)
    return _RunKey(attempt, None, record.updated_at + stale)


def _lease_end(
    lane: Literal["main", "side"], record: Upload | TeacherPaper, key: _RunKey
) -> sa.ColumnElement[datetime]:
    """``least(clock_timestamp() + window, ceiling)``: counted from the end of any lock wait.

    The ceiling is the ordinary clock's end, ``updated_at`` plus the stale time set when the record
    was claimed. It keeps a main-lane lease from passing the moment an ordinary run may take the
    record back, so it also caps a teacher's 15-minute window at a shorter configured stale time.
    """
    window = life.queue_window(lane=lane, teacher=isinstance(record, TeacherPaper))
    end: sa.ColumnElement[datetime] = sa.func.clock_timestamp(type_=_DT) + window
    if key.ceiling is not None:
        end = sa.func.least(end, sa.literal(key.ceiling, _DT))
    return end


def _insert_generation(
    session: Session,
    *,
    locked: life.Locked,
    request: ClaimRequest,
    lane: Literal["main", "side"],
    key: _RunKey,
    end: sa.ColumnElement[datetime],
    epochs: tuple[int, int],
) -> MarkingGeneration:
    """Insert the ``claimed`` row: the consented snapshot, the epochs and the pins, one flush.

    Scheme reuse seam. A ``claimed`` row carries no ``scheme_version_id`` (migration 0077 asks for
    one only from the readable states), and the claim does not know the full scheme identity: it
    has the photos' name and the confirmed paper, not ``source_revision`` (the immutable object
    version and byte hash) or the crops that make up ``input_identity`` (scan, crops, confirmed
    paper). That identity exists where the run resolves its inputs, in the writer that stores the
    first readable generation behind ``life.begin_fenced``, which also writes ``resolved_inputs``
    and ``input_revision``.
    """
    record = locked.record
    identity = life.make_claim_identity(request.photos, request.confirmed_paper)
    admission = request.admission
    values: dict[str, object] = {
        "generation": max((g.generation for g in locked.generations), default=0) + 1,
        "lane": lane,
        "state": "claimed",
        "format": request.format,
        "claim_identity": identity,
        "main_epoch": epochs[0],
        "mcq_epoch": epochs[1],
        "consent_by": request.actor_id,
        "consent_at": sa.func.clock_timestamp(type_=_DT),
        "lease_expires_at": end,
    }
    if isinstance(record, Upload):
        values.update(upload_id=record.id, run_attempt=key.attempt)
    else:
        values.update(teacher_paper_id=record.id, run_stamp=key.stamp)
    snapshot: dict[str, object] = {}
    if isinstance(admission, KnownEarly):
        snapshot = {
            "missing": list(canonical_list(admission.missing)),  # the form the digest hashes
            "list_digest": request.consent.list_digest,
            "venue": request.consent.venue,
            "claim_identity": identity,
        }
        values.update(
            scope="partial",
            completeness_basis="known_missing",
            evidence_version=admission.evidence_version,
        )
    else:
        values["scope"] = "unverified_completeness"
    if request.page_table_sha256 is not None:
        snapshot["page_table_sha256"] = request.page_table_sha256
    if snapshot:
        values["scope_snapshot"] = snapshot
    row = MarkingGeneration(**values)
    session.add(row)
    session.flush()
    session.refresh(row)
    return row


def claim_in(
    session: Session,
    request: ClaimRequest,
    *,
    inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs],
    policy: life.LeasePolicy,
    on_admitted: OnAdmitted,
) -> Admitted | Refused:
    """Judge ``request`` under the locks and write the claim; never commits.

    The steps run in this order, and the first that applies decides: the actor authorized with no
    lock held (a stranger, or an absent or deleted record, is :class:`NotFoundError` and takes no
    lock); lock timeout set; locks taken (:class:`NotFoundError` for an absent or deleted
    record); the actor authorized again under the locks, because ownership can change in between
    (a refusal here raises and writes nothing); overdue claims expired; the feature switches; the
    lane read from the locked rows; ``regrade_first``; ``already_running`` for a live claim, then
    for a side claim on a record that is processing and not lost; the 24-hour bound
    (``try_later``); then the request's own currency (``pages_changed``, ``consent_changed``,
    ``evidence_withdrawn``). An admitted request then claims the record (main lane: slice 2's
    ``claim_run_in``, whose ``None`` or ``False`` is ``already_running``) and inserts the
    generation, all left for the caller to commit.

    **What the route passes.** ``request.admission`` is the B3 result the server computed (its
    ``missing`` is the list B3 proved, never a list a client sent). ``request.consent.list_digest``
    is :func:`list_digest` of the list that was *shown to the person*; it is compared with the list
    ``admission`` names now, so a list that changed in between is refused, not agreed to.
    ``inputs_of`` reads database rows only: it runs while every lock above is held, so it must do
    no storage or network I/O. ``request.photos`` is the photos identity the person consented to,
    echoed back from what they were shown: it is compared here, under the locks, with
    ``inputs_of(record).photos`` (``pages_changed``), and a caller must never fill it in by
    recomputing it at claim time, or a change after consent could not be seen.

    **The billing seam.** ``on_admitted(session, admitted)`` runs last, in this transaction, once
    the generation row is written and flushed: the one place a run is reserved against a payer, so
    an admitted claim is never unmetered and a reservation never outlives a rolled-back claim. It
    has no default on purpose, so a caller that forgets it fails loudly. Whatever it raises is
    raised from here and nothing may be committed (the expiry cleanup of this call is rolled back
    with it). It is not called for any refusal.

    **The transaction.** The 5 s lock timeout applies to this call alone: the value in force is
    restored before it returns (it returns an outcome, or raises a domain error). When the database
    itself fails the transaction is aborted and the caller must roll back, which ends the setting
    with it. Any exception means nothing may be committed from this call; roll back.
    """
    validate_request(request)
    if not _authorized_unlocked(session, request):
        raise NotFoundError  # before any lock: a stranger holds nothing, however briefly
    with _bounded_lock_waits(session), _busy_on_lock_timeout():
        locked = life.lock(
            session, upload_id=request.upload_id, paper_id=request.paper_id, switches=True
        )
        record = locked.record
        if not _authorized(record, request):  # ownership may have changed since the gate
            raise NotFoundError  # a stranger's request writes nothing, not even cleanup
        expired = tuple(life.expire_overdue_claims(session, locked))
        try:
            epochs = _epochs(locked.switches, request.format)
        except FeatureOffError:
            return _refused("feature_off", expired)
        lane = _lane(session, record)
        if lane == "side" and isinstance(record, TeacherPaper) and record.run_started_at is None:
            return _refused("regrade_first", expired)
        if _live_claim_exists(session, record):
            return _refused("already_running", expired)
        if lane == "side" and _processing_and_not_lost(session, record, policy):
            return _refused("already_running", expired)
        try:
            life.check_run_bound(session, locked)
        except life.TryLaterError:
            return _refused("try_later", expired, status=429)
        if inputs_of(record).photos != request.photos:
            return _refused("pages_changed", expired)
        admission = request.admission
        known = admission.missing if isinstance(admission, KnownEarly) else ()
        if list_digest(known) != request.consent.list_digest:
            return _refused("consent_changed", expired)
        if (
            isinstance(admission, KnownEarly)
            and admission.evidence_version in pages.EVIDENCE_DENYLIST
        ):
            return _refused("evidence_withdrawn", expired)
        key = _claim_record(session, locked, lane, policy)
        if key is None:
            return _refused("already_running", expired)
        end = _lease_end(lane, record, key)
        row = _insert_generation(
            session, locked=locked, request=request, lane=lane, key=key, end=end, epochs=epochs
        )
        lease_end = cast("datetime", row.lease_expires_at)  # set by the insert, never NULL
        admitted = Admitted(row.id, row.generation, lane, lease_end, expired)
        on_admitted(session, admitted)  # inside the transaction: a refusal rolls the claim back
        return admitted


def claim_and_acquire_in(
    session: Session,
    request: ClaimRequest,
    *,
    inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs],
    policy: life.LeasePolicy,
    on_admitted: OnAdmitted,
) -> Admitted | Refused:
    """:func:`claim_in`, then the lease for a student side run, all in the caller's transaction.

    A student side run acquires at request start and renews while it waits for the process's run
    slot (v17 §4.1.1, "Waiting in line"), so it never sits in the 20-minute queue window and
    expires. The claim has already taken every lock, so the acquire in the same transaction waits
    for nothing and sees the row it just inserted. Teacher runs and main-lane runs are returned
    exactly as :func:`claim_in` returns them: queued, with ``acquired`` ``None``.

    ``try_later`` here is only the 24-hour bound (refused by :func:`claim_in`). If the acquire
    matches nothing (it cannot, short of a fault) this raises :class:`CouldNotStartError` (503
    ``could_not_start``), a code of its own, and the caller's rollback leaves no queued ``claimed``
    row behind. Like :func:`claim_in`, any exception means nothing may be committed from this call.
    Never commits.

    **Worker contract (student side run).** The returned ``Admitted.acquired`` holds the run's
    lease, taken here. The worker uses ``acquired.lease_token`` and never calls
    :func:`~lemely.db.missing_pages_lifecycle.acquire` for this run: a second acquire finds the row
    already leased, returns ``None`` and a worker that exits on ``None`` drops the run while the run
    still counts toward the two daily runs. The token is handed to the worker in-process and never
    reaches a client. See :attr:`Admitted.acquired`.

    **A run that never starts.** If the commit succeeds and the worker then never writes its first
    fenced step, the lease runs out and the row shows as ``worker_lost``, not ``queue_expired``, and
    it still counts toward the 24-hour bound. This follows from acquiring at the request (owner
    decision Q7); nothing here hands the run back.
    """
    result = claim_in(session, request, inputs_of=inputs_of, policy=policy, on_admitted=on_admitted)
    if not isinstance(result, Admitted) or request.upload_id is None or result.lane != "side":
        return result
    acquired = life.acquire(
        session, generation_id=result.generation_id, inputs_of=inputs_of, policy=policy
    )
    if acquired is None:
        raise CouldNotStartError
    return replace(result, lease_expires_at=acquired.lease_expires_at, acquired=acquired)


def _refusal_error(refused: Refused) -> MissingPagesError:
    if refused.code == "feature_off":
        return FeatureOffError()
    if refused.code == "try_later":
        return life.TryLaterError()
    return MissingPagesError(refused.code)


def _commit_then_raise(
    sm: sessionmaker[Session],
    request: ClaimRequest,
    run: Callable[[Session], Admitted | Refused],
) -> Admitted:
    validate_request(request)
    with sm.begin() as session:
        result = run(session)
    if isinstance(result, Refused):
        raise _refusal_error(result)
    return result


def claim(
    sm: sessionmaker[Session],
    request: ClaimRequest,
    *,
    inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs],
    policy: life.LeasePolicy,
    on_admitted: OnAdmitted,
) -> Admitted:
    """:func:`claim_in` in its own transaction: commit what it wrote, then raise a refusal.

    The block commits on :class:`Admitted` and on :class:`Refused` (the expiry cleanup a refusal
    leaves is kept); an exception raised inside it (not found, lock busy) rolls everything back.
    """
    return _commit_then_raise(
        sm,
        request,
        lambda session: claim_in(
            session, request, inputs_of=inputs_of, policy=policy, on_admitted=on_admitted
        ),
    )


def claim_and_acquire(
    sm: sessionmaker[Session],
    request: ClaimRequest,
    *,
    inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs],
    policy: life.LeasePolicy,
    on_admitted: OnAdmitted,
) -> Admitted:
    """:func:`claim_and_acquire_in` in its own transaction; the entry a request handler calls.

    Commits the claim, and for a student side run its lease with it (``Admitted.acquired``), then
    raises a refusal as :func:`claim` does. A handler enqueues the job after this returns and treats
    an unknown commit outcome as not admitted.

    **Worker contract (student side run).** Run the job on ``Admitted.acquired.lease_token``, passed
    in-process. Never call :func:`~lemely.db.missing_pages_lifecycle.acquire` for it (a second
    acquire returns ``None`` and a worker that exits on that drops the run, which still counts
    toward the two daily runs), and never put the token in a response or a log. A run that acquired
    here and never starts counts and later shows as ``worker_lost``; see
    :func:`claim_and_acquire_in`.

    **Two different codes.** ``try_later`` (429) is only the 24-hour bound: the person has used
    their runs (from :func:`claim_in`). A fault, the acquire here matching nothing, which cannot
    happen under the held locks, is ``could_not_start`` (503, :class:`CouldNotStartError`). Copy
    for the one is never shown for the other.
    """
    return _commit_then_raise(
        sm,
        request,
        lambda session: claim_and_acquire_in(
            session, request, inputs_of=inputs_of, policy=policy, on_admitted=on_admitted
        ),
    )
