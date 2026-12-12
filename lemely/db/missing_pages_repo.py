"""Storage rules of the missing-pages feature (design v17 §§4.1, 5.1, 6.1, 6.2; build slice B8).

The five tables of migration 0077 keep the invariants a constraint can state. This module keeps
the rest, which v17 §6.1 names "repository only (tested, not constrained)": the owner match, the
scoped switches and their epochs, and :func:`publish_in`, the only writer of a publication.

Every function takes the caller's :class:`~sqlalchemy.orm.Session` and works inside its
transaction; none commits. A refusal raises :class:`MissingPagesError`, and the caller's rollback
undoes any partial write. Locks are taken in the §4.1 order: feature switches (main, then MCQ),
the record (a student upload's progress row, if any, then the upload; or the teacher paper's
batch, then the paper), that record's generations by id, its attempts, then its publications.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.missing_pages import (
    FeatureSwitch,
    MarkingGeneration,
    PublishReceipt,
    ResultPublication,
)
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.released_attempt import lock_paper_chain

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Iterable

    from sqlalchemy.orm import Session

MAIN_SWITCH = "missing_pages"
MCQ_SWITCH = "missing_pages_mcq"

#: Evidence versions withdrawn for safety (v4 §2.3): refused at publish, as at read and restore.
#: A deploy that only changes a version does not put it here, so it strands no draft.
EVIDENCE_DENYLIST: frozenset[str] = frozenset()

PARTIAL_SCOPES = frozenset({"partial", "unverified_completeness"})
_STUDENT_AUTHORITIES = frozenset({"owner_consent"})
_TEACHER_AUTHORITIES = frozenset({"teacher_publish", "batch_release", "teacher_link"})


class MissingPagesError(Exception):
    """A refusal, carrying the error name and the HTTP status the route turns it into."""

    status = 409

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class NotFoundError(MissingPagesError):
    """The record, generation or switch is absent or not the caller's (404, never says which)."""

    status = 404

    def __init__(self) -> None:
        super().__init__("not_found")


class ShapeError(MissingPagesError):
    """The request is malformed: a scope this writer does not publish, or not the stored one."""

    status = 422


class FeatureOffError(MissingPagesError):
    """The feature, or the format's part of it, is off, draining or absent (409 ``feature_off``)."""

    def __init__(self) -> None:
        super().__init__("feature_off")


class UnacknowledgedError(MissingPagesError):
    """The acknowledgement is not exactly the set the result needs (409 ``unacknowledged``).

    ``leaf_ids`` is that set, sorted, which the route returns with the 409 (v5 §5.3 step 5). It
    is empty for still-unknown evidence, where nothing may be acknowledged.
    """

    def __init__(self, leaf_ids: Iterable[str]) -> None:
        super().__init__("unacknowledged")
        self.leaf_ids = tuple(sorted(leaf_ids))


class TargetMismatchError(MissingPagesError):
    """The publication names a student who is not the record's student (409)."""

    def __init__(self) -> None:
        super().__init__("target_mismatch")


@dataclass(frozen=True, slots=True)
class Published:
    """This call wrote the result: the generation is now the record's current partial.

    ``publication`` is the student-visible row, or ``None`` for a teacher's uploader-only publish,
    which makes no publication row (its receipt is the replay record).
    """

    generation_id: uuid.UUID
    publication: ResultPublication | None


@dataclass(frozen=True, slots=True)
class Replayed:
    """This call repeated an earlier request (same actor, key and digest) and wrote nothing.

    It answers with what the first call achieved, as a status. ``publication`` is the row to show
    only when ``live``: the publication is unretired and its generation is still the current
    result. Otherwise it is ``None``, and a route must not render a retired or superseded result
    (v17 §5.1: a replay returns "the status/visible publication, not the body of a retired or
    no-longer-authorized result"). ``publication_id`` is ``None`` for an uploader-only publish.
    """

    generation_id: uuid.UUID
    publication_id: uuid.UUID | None
    live: bool
    generation_state: str
    publication: ResultPublication | None = None


def check_owner_match(record: Upload | TeacherPaper, student_id: uuid.UUID | None) -> None:
    """Refuse a publication whose student is not the record's own (B7 review M4).

    The schema cannot say this: a publication's student is a plain foreign key to ``users``,
    and the record's owner lives on another table (v17 §6.1, "the owner match … repository-
    enforced"). Without this check a publication could show one student another's result.

    * A student upload names its owner, always.
    * A teacher paper names the student it is linked to, or nobody (``None`` is the uploader-
      only view, which writes no publication row). A paper with no linked student names nobody.
    """
    if isinstance(record, Upload):
        if student_id != record.user_id:
            raise TargetMismatchError
        return
    if student_id is not None and student_id != record.student_id:
        raise TargetMismatchError


_OWNER_MISMATCH_SQL = sa.text(
    """
    SELECT p.id
    FROM result_publications p
    LEFT JOIN uploads u ON u.id = p.upload_id
    LEFT JOIN teacher_papers t ON t.id = p.teacher_paper_id
    WHERE p.retired_at IS NULL
      AND ((p.upload_id IS NOT NULL AND p.student_id IS DISTINCT FROM u.user_id)
        OR (p.teacher_paper_id IS NOT NULL AND p.student_id IS DISTINCT FROM t.student_id))
    ORDER BY p.id
    """
)


def owner_mismatched_publications(session: Session) -> list[uuid.UUID]:
    """Ids of live publications whose student is not their record's student; empty when sound.

    The same rule as :func:`check_owner_match`, as one query over stored rows: an audit for
    operators and tests. Only live rows count: a relink retires the old student's publication,
    which then names someone who is no longer the record's student, and that is history. A reader
    still rechecks the linkage of the one row it is about to show (v17 §5.1); this is not that.
    """
    return [row[0] for row in session.execute(_OWNER_MISMATCH_SQL)]


# --- switches and epochs (v17 §6.2) ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Switch:
    """One ``feature_switches`` row as read under a lock."""

    name: str
    enabled: bool
    epoch: int
    pending_drain_epoch: int | None

    @property
    def open(self) -> bool:
        """On, and not draining. A drain pending means off, whatever ``enabled`` reads."""
        return self.enabled and self.pending_drain_epoch is None


@dataclass(frozen=True, slots=True)
class Switches:
    """Both switches; ``None`` is a row that is absent, which fails closed."""

    main: Switch | None
    mcq: Switch | None


_SWITCH_COLUMNS = (
    FeatureSwitch.name,
    FeatureSwitch.enabled,
    FeatureSwitch.epoch,
    FeatureSwitch.pending_drain_epoch,
)


def lock_switches(session: Session, *, exclusive: bool = False) -> Switches:
    """Lock both switch rows, main then MCQ, until the transaction ends.

    A feature operation takes ``FOR SHARE`` (the default) and holds it to commit, so a switch-off
    (``exclusive=True``, ``FOR UPDATE``) serializes strictly before or after it: no write can
    land after the off, and no old claim can become visible. ``ORDER BY name`` is the fixed order
    (``missing_pages`` sorts before ``missing_pages_mcq``), so two callers cannot deadlock.
    """
    stmt = (
        sa.select(*_SWITCH_COLUMNS)
        .where(FeatureSwitch.name.in_((MAIN_SWITCH, MCQ_SWITCH)))
        .order_by(FeatureSwitch.name)
        .with_for_update(read=not exclusive)
    )
    rows = {row.name: Switch(*row) for row in session.execute(stmt)}
    return Switches(main=rows.get(MAIN_SWITCH), mcq=rows.get(MCQ_SWITCH))


def require_feature_on(switches: Switches, *, format: str | None) -> None:
    """Refuse with ``feature_off`` unless the switches let this format run.

    Main off stops all feature work. MCQ off stops MCQ and a format that is not yet known, and
    never a theory run (v17 §6.2). An absent row is off.
    """
    if switches.main is None or not switches.main.open:
        raise FeatureOffError
    if format != "theory" and (switches.mcq is None or not switches.mcq.open):
        raise FeatureOffError


def _locked_switch(session: Session, name: str) -> Switch:
    rows = lock_switches(session, exclusive=True)
    row = {MAIN_SWITCH: rows.main, MCQ_SWITCH: rows.mcq}.get(name)
    if row is None:
        raise NotFoundError
    return row


def switch_off(
    session: Session, name: str, *, actor_id: uuid.UUID | None, reason: str | None
) -> Switch:
    """Turn a switch off: disable, raise the epoch by one, mark a drain pending (§6.2 step 1).

    Under the exclusive switch locks, so it serializes against every feature write. Turning off
    a switch that is already off changes nothing: the epoch counts offs, not requests.
    """
    current = _locked_switch(session, name)
    if not current.enabled:
        return current
    epoch = current.epoch + 1
    session.execute(
        sa.update(FeatureSwitch)
        .where(FeatureSwitch.name == name)
        .values(
            enabled=False,
            epoch=epoch,
            pending_drain_epoch=epoch,
            changed_by=actor_id,
            changed_at=sa.func.clock_timestamp(),
            reason=reason,
        )
    )
    return Switch(name, enabled=False, epoch=epoch, pending_drain_epoch=epoch)


def switch_on(
    session: Session, name: str, *, actor_id: uuid.UUID | None, reason: str | None
) -> Switch:
    """Turn a switch on, only once its drain has cleared the pending marker (§6.2 step 3).

    The epoch is kept: tokens and claims from before the off carry the old epoch, so none works
    after re-enable. Refused with ``drain_pending`` while the marker is set.
    """
    current = _locked_switch(session, name)
    if current.pending_drain_epoch is not None:
        raise MissingPagesError("drain_pending")
    if current.enabled:
        return current
    session.execute(
        sa.update(FeatureSwitch)
        .where(FeatureSwitch.name == name)
        .values(
            enabled=True,
            changed_by=actor_id,
            changed_at=sa.func.clock_timestamp(),
            reason=reason,
        )
    )
    return Switch(name, enabled=True, epoch=current.epoch, pending_drain_epoch=None)


# --- publish_in (v5 §5.3 as v17 §0.1 and §5.1 restate it) -------------------------------------


def _request_digest(
    *,
    generation_id: uuid.UUID,
    scope: str,
    student_id: uuid.UUID | None,
    authority: str,
    acknowledged: frozenset[str],
) -> str:
    body = {
        "generation": str(generation_id),
        "scope": scope,
        "student": None if student_id is None else str(student_id),
        "authority": authority,
        "acknowledged": sorted(acknowledged),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _lock_record(
    session: Session, *, upload_id: uuid.UUID | None, paper_id: uuid.UUID | None
) -> Upload | TeacherPaper:
    """Lock the live record. A deleted one is invisible here (the soft-delete criterion)."""
    record: Upload | TeacherPaper | None
    if upload_id is not None:
        record = session.execute(
            sa.select(Upload)
            .where(Upload.id == upload_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    elif paper_id is not None:
        record = lock_paper_chain(session, paper_id)  # batch, then paper (§4.1)
    else:
        record = None
    if record is None:
        raise NotFoundError
    return record


def _lock_generations(session: Session, record: Upload | TeacherPaper) -> list[MarkingGeneration]:
    """Every generation of the record, locked in id order (v17 §4.1)."""
    column = (
        MarkingGeneration.upload_id
        if isinstance(record, Upload)
        else MarkingGeneration.teacher_paper_id
    )
    stmt = (
        sa.select(MarkingGeneration)
        .where(column == record.id)
        .order_by(MarkingGeneration.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list(session.scalars(stmt))


def _check_authority(
    record: Upload | TeacherPaper, actor_id: uuid.UUID | None, authority: str
) -> None:
    """Step 1: a teacher is the paper's uploader, a student owns the upload. Else 404."""
    if actor_id is None:
        raise NotFoundError
    if isinstance(record, Upload):
        allowed = authority in _STUDENT_AUTHORITIES and actor_id == record.user_id
    else:
        allowed = authority in _TEACHER_AUTHORITIES and actor_id == record.uploaded_by
    if not allowed:
        raise NotFoundError


def _check_epochs(generation: MarkingGeneration, switches: Switches) -> None:
    """The switches are open and the generation was claimed in their current epochs.

    Main epoch always; MCQ epoch for an MCQ or undetermined format (v17 §6.2). A generation from
    before an off carries the old epoch, so it cannot publish after re-enable.
    """
    require_feature_on(switches, format=generation.format)
    if switches.main is None or generation.main_epoch != switches.main.epoch:
        raise FeatureOffError
    if generation.format != "theory" and (
        switches.mcq is None or generation.mcq_epoch != switches.mcq.epoch
    ):
        raise FeatureOffError


def _check_flags(
    generation: MarkingGeneration, record: Upload | TeacherPaper, acknowledged: frozenset[str]
) -> None:
    """Step 5 as the v17 §5.1 table has it.

    Still-unknown evidence is shown with its flags and an empty acknowledgement list, for the
    student's own result and the uploader's alike. Proven-missing evidence (``known_missing``
    and ``known_missing_zero``, D3 keyed on the basis) gives the student no result with any
    flagged leaf, and the uploader must acknowledge exactly the flagged set.
    """
    required: frozenset[str] = frozenset()
    if generation.completeness_basis != "unknown":
        if isinstance(record, Upload):
            if generation.flagged_leaf_ids:
                raise MissingPagesError("unresolved_leaves")
        else:
            required = frozenset(generation.flagged_leaf_ids)
    if acknowledged != required:
        raise UnacknowledgedError(required)


def _official_result_live(session: Session, record: Upload | TeacherPaper) -> bool:
    """A teacher paper with a report, or an upload with a live attempt (read under its lock)."""
    if isinstance(record, TeacherPaper):
        return record.report_json is not None
    live = session.execute(select_live_attempt(record.id)).first()
    return live is not None


def select_live_attempt(upload_id: uuid.UUID) -> sa.Select[tuple[uuid.UUID]]:
    """One live attempt of the upload; the soft-delete criterion drops deleted ones."""
    return sa.select(Attempt.id).where(Attempt.upload_id == upload_id).limit(1)


def _live_publications(session: Session, record: Upload | TeacherPaper) -> list[ResultPublication]:
    column = (
        ResultPublication.upload_id
        if isinstance(record, Upload)
        else ResultPublication.teacher_paper_id
    )
    stmt = (
        sa.select(ResultPublication)
        .where(column == record.id, ResultPublication.retired_at.is_(None))
        .order_by(ResultPublication.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return list(session.scalars(stmt))


#: A newer main generation in one of these states is a live claim on the record's result.
_LIVE_CLAIM_STATES = frozenset({"claimed", "draft", "current"})
#: Ended without a result, but keeps the classification it proved (v17 §6.1 clears the content).
_ENDED_STATES = frozenset({"held", "failed"})
_PROVED_BASES = frozenset({"known_missing", "known_missing_zero"})


def _overtaken(generation: MarkingGeneration, generations: Iterable[MarkingGeneration]) -> bool:
    """A newer main generation makes this one stale (v17 §5.1 over v5 §5.3, ruling B8-a).

    A newer one that is claimed, drafted or current does, as the design says. So does a newer one
    that was held or failed after proving ``known_*`` absence: it keeps that basis, and "a
    classification never returns to unknown, not by trying again" (D3 A, v17 §2.2). Letting the
    older draft publish would show the student a result the proof withdrew and, for a teacher,
    skip the acknowledgement of the proven-missing set. A newer one that proved nothing, or that
    was superseded or withdrawn, does not block.
    """
    return any(
        g.lane == "main"
        and g.generation > generation.generation
        and (
            g.state in _LIVE_CLAIM_STATES
            or (g.state in _ENDED_STATES and g.completeness_basis in _PROVED_BASES)
        )
        for g in generations
    )


def _earlier_request(
    session: Session, *, actor_id: uuid.UUID | None, idempotency_key: str
) -> PublishReceipt | None:
    return session.execute(
        sa.select(PublishReceipt)
        .where(
            PublishReceipt.actor_id == actor_id, PublishReceipt.idempotency_key == idempotency_key
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _replayed(session: Session, receipt: PublishReceipt, generation: MarkingGeneration) -> Replayed:
    """What the first call achieved, as a status, and the row to show only if it is still live.

    The digest binds the generation, so the receipt's generation is the one in hand, read under
    its lock. "Live" is both halves: the publication (if there is one) is unretired and the
    generation is still the record's current result. An uploader-only receipt has no
    publication, so it is live while its generation is current.
    """
    publication = (
        None
        if receipt.publication_id is None
        else session.execute(
            sa.select(ResultPublication)
            .where(ResultPublication.id == receipt.publication_id)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
    )
    live = generation.state == "current" and (
        receipt.publication_id is None
        or (publication is not None and publication.retired_at is None)
    )
    return Replayed(
        generation_id=generation.id,
        publication_id=receipt.publication_id,
        live=live,
        generation_state=generation.state,
        publication=publication if live else None,
    )


_RECEIPT_KEY = "uq_publish_receipt_key"


def _write_receipt(
    session: Session,
    *,
    generation_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    idempotency_key: str,
    digest: str,
) -> PublishReceipt:
    """Insert the receipt first, so a twin request on another record loses cleanly (M1).

    The record lock serializes requests on one record, but one actor and one key on two records
    take different locks, and neither sees the other's receipt until it commits. The unique key
    then refuses the second. That refusal is ``key_reused``, a 409, not a 500; the savepoint
    keeps the caller's transaction usable for it.
    """
    receipt = PublishReceipt(
        generation_id=generation_id,
        actor_id=actor_id,
        idempotency_key=idempotency_key,
        request_digest=digest,
    )
    try:
        with session.begin_nested():
            session.add(receipt)
            session.flush()
    except IntegrityError as err:
        diag = getattr(err.orig, "diag", None)
        if getattr(diag, "constraint_name", None) == _RECEIPT_KEY:
            raise MissingPagesError("key_reused") from err
        raise
    return receipt


def publish_in(
    session: Session,
    *,
    generation_id: uuid.UUID,
    scope: str,
    student_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    authority: str,
    acknowledged_leaf_ids: Iterable[str],
    idempotency_key: str,
    input_revision_of: Callable[[Upload | TeacherPaper], str],
) -> Published | Replayed:
    """Make one main generation the record's visible partial result; the only such writer.

    One transaction (the caller's), in the §4.1 lock order. Steps, as v5 §5.3 numbers them, with
    v17 §5.1's feature gate added: authority (404), switches and epochs (``feature_off``), replay
    (``key_reused``), target (the owner match, ``target_mismatch``), state, evidence, official
    result live, then the write. Any refusal raises before anything is written.

    Returns :class:`Published` when this call wrote the result and :class:`Replayed` when it
    repeated an earlier request (same actor, key and digest). Every success writes a receipt, so
    a retry whose response was lost is answered with the original success even after a newer
    generation was published, and a key reused for another request is refused, for an
    uploader-only publish as for a student's. Every other writer of a non-automatic publication
    must write a receipt too, or its keys are invisible to this lookup.

    ``student_id`` names who the result is for. A student's upload names its owner. A teacher's
    paper names ``None`` for the uploader-only view, which writes no publication row and returns
    ``Published(generation_id, None)``. Naming the paper's own student is delivery to another
    person, which release 1 does not build (v17 §5.3, D4): ``delivery_not_available``. Naming any
    other student is ``target_mismatch`` first, so the owner match survives that later build.

    ``input_revision_of`` computes the record's inputs now. It is called with the record AFTER
    its lock is taken, so a page replacement that committed first is seen; a value worked out by
    the caller before the call would be read unlocked. A generation that read other pages is
    ``pages_changed``. A generation is stale (``stale_generation``) when it is not a draft or
    current, or a newer main generation overtakes it (:func:`_overtaken`). Complete scopes are
    D4 only and refused as a shape error.
    """
    if scope not in PARTIAL_SCOPES:
        raise ShapeError("scope")
    acknowledged = frozenset(acknowledged_leaf_ids)

    # Read the record pointer without a lock; it never changes. Then lock in order.
    pointer = session.execute(
        sa.select(
            MarkingGeneration.lane, MarkingGeneration.upload_id, MarkingGeneration.teacher_paper_id
        ).where(MarkingGeneration.id == generation_id)
    ).first()
    if pointer is None or pointer.lane != "main":
        raise NotFoundError
    switches = lock_switches(session)
    record = _lock_record(session, upload_id=pointer.upload_id, paper_id=pointer.teacher_paper_id)
    generations = _lock_generations(session, record)
    generation = next((g for g in generations if g.id == generation_id), None)
    if generation is None or generation.lane != "main":
        raise NotFoundError

    _check_authority(record, actor_id, authority)  # step 1
    _check_epochs(generation, switches)

    digest = _request_digest(
        generation_id=generation_id,
        scope=scope,
        student_id=student_id,
        authority=authority,
        acknowledged=acknowledged,
    )
    # Step 2: the record lock is held, so a twin on this record has already committed.
    earlier = _earlier_request(session, actor_id=actor_id, idempotency_key=idempotency_key)
    if earlier is not None:
        if earlier.request_digest != digest:
            raise MissingPagesError("key_reused")
        return _replayed(session, earlier, generation)

    check_owner_match(record, student_id)  # step 3
    if isinstance(record, TeacherPaper) and student_id is not None:
        raise MissingPagesError("delivery_not_available")

    if generation.state not in ("draft", "current"):  # step 4
        raise MissingPagesError("stale_generation")
    if generation.scope != scope:
        raise ShapeError("scope")
    if _overtaken(generation, generations):
        raise MissingPagesError("stale_generation")
    if generation.input_revision != input_revision_of(record):
        raise MissingPagesError("pages_changed")
    if generation.evidence_version in EVIDENCE_DENYLIST:
        raise MissingPagesError("evidence_withdrawn")

    _check_flags(generation, record, acknowledged)  # step 5
    if _official_result_live(session, record):  # step 6
        raise MissingPagesError("official_result_live")

    receipt = _write_receipt(
        session,
        generation_id=generation.id,
        actor_id=actor_id,
        idempotency_key=idempotency_key,
        digest=digest,
    )

    # Step 7. Retire the live partial publication, demote the previous current partial, promote
    # this one, then insert. In this order because the live and current indexes are per statement.
    now = sa.func.clock_timestamp()
    live = _live_publications(session, record)
    if live:
        session.execute(
            sa.update(ResultPublication)
            .where(ResultPublication.id.in_([p.id for p in live]))
            .values(retired_at=now, retire_reason="superseded")
        )
    previous = [
        g.id
        for g in generations
        if g.state == "current" and g.id != generation.id and g.scope in PARTIAL_SCOPES
    ]
    if previous:
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id.in_(previous))
            .values(state="replaced")
        )
    session.execute(
        sa.update(MarkingGeneration)
        .where(MarkingGeneration.id == generation.id)
        .values(state="current")
    )
    if student_id is None:
        return Published(generation.id, None)
    publication = ResultPublication(
        generation_id=generation.id,
        lane="main",
        scope=generation.scope,
        upload_id=generation.upload_id,
        teacher_paper_id=generation.teacher_paper_id,
        kind="partial",
        student_id=student_id,
        approved_by=actor_id,
        authority=authority,
        idempotency_key=idempotency_key,
        request_digest=digest,
        acknowledged_leaf_ids=sorted(acknowledged),
    )
    session.add(publication)
    session.flush()
    receipt.publication_id = publication.id
    session.flush()
    return Published(generation.id, publication)
