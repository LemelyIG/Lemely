"""The drain of the missing-pages feature (design v17 §6.2 step 2; build slice B8 S4).

``switch_off`` (slice 1) disables a switch, raises its epoch and sets a drain-pending marker; this
module empties what the switch stood for and only then clears the marker, which is what lets
``switch_on`` run. One call, :func:`drain`, does one batch under the exclusive switch rows and the
record locks:

* retires the live partial publications behind the switch with ``shutdown``;
* withdraws drafts, current and replaced content (a side draft too, and a deleted record's);
* supersedes claims, whether leased, queued or expired, and clears every content column of each
  row it moves (the ``cleared`` constraint of migration 0065 is the shape; the drain meets it);
* gives a superseded **main** claim's record back to ordinary work: if the record is still
  ``processing`` under that claim's own teacher stamp or student attempt, it becomes ``failed``
  in the same batch, so the pinned claim condition admits an immediate ordinary retry (v17 §4.1.1,
  "Main lane"). A side claim never held the status, and a record an ordinary run has since moved
  on (a newer stamp or attempt, or one that already finished) is left exactly as it is;
* makes previously retired but restorable publications final (retired by a delete, reason
  ``delete``): their reason becomes ``shutdown`` and their ``retired_lease`` is dropped, so no
  restore can revive them;
* refuses, and undoes the whole batch, while a row that ended without a result still holds
  content (the constraint says none can; a non-zero count blocks the drain);
* clears ``pending_drain_epoch`` once nothing is left, rechecked under the same lock.

No official result or complete draft is touched: only generations whose scope is not ``complete``
are affected. The main switch affects every feature generation; the MCQ switch only those whose
format is ``mcq`` or not yet known, never a theory run (§6.2).

**Scheme copies are not erased here, their clock is started.** ``upload_scheme_versions`` rows
(the immutable scheme copy a generation was marked against) keep their ``scheme`` and stay live.
When the batch ends the last reference to one (every cleared generation that pointed at it, and no
surviving generation or live publication that does), it sets ``unused_since``; thirty days later
:func:`lemely.db.scheme_retention.erase_unused_schemes` erases the scheme (owner decision of
2026-12-04). ``finished_at`` is still ``COALESCE``d as before and is not the clock. The version
row is locked last, after the record, generation and publication locks.

**A request names its epoch.** :func:`preview_drain` reports the epoch the drain is bound to (the
pending marker's, or the switch's own once it is clear) and every :func:`drain` batch must repeat
it. Under the lock a request for another epoch is refused ``stale_drain``, so a preview or a
batch the admin saw before a switch cycled (off, drained, on, off again) cannot act on the new
shutdown. The preview takes the switch rows ``FOR SHARE`` only, never upgrading them: do not run a
batch in a transaction that previewed.

**Notices are derived, not written** (D1, decided 2026-12-01: in-app only, no email). The drain
inserts no ``notifications`` and no ``email_outbox`` row, so no preference and no mail cap can
suppress one. The rows it leaves behind are the evidence: a generation ``withdrawn`` with
``hold_reason = 'shutdown'`` and a publication retired with ``shutdown``. They say what happened,
**not who may be told**: entitlement is read from the record as it is when someone looks.
:func:`shutdown_notice` answers for one record and one person, after the caller has authorised
that person on that record independently; it re-reads the record's current owner and link, hides a
deleted record (and shows the notice again once it is restored), and tells nobody whose only tie
to the record is a past publication. A publication's stored ``student_id`` is history, never a
grant. Delivery of a teacher's paper to a student is D4 and not built (``publish_in`` refuses it),
so a teacher paper's student gets no notice while :data:`TEACHER_STUDENT_DELIVERY` is off. A claim
that showed nothing gets none; a side draft gives its owner one and nobody else. A notice names a
record and a person, never marks or answers.

Every function takes the caller's :class:`~sqlalchemy.orm.Session` and none commits. The batch
runs in a savepoint, so a refused or failed batch leaves nothing behind even if the caller catches
the error and commits the outer transaction. A batch is idempotent: it acts on what is left, in
record order (teacher papers, then uploads, each by id), so a replay finds nothing and a resume
carries on. Locks follow v17 §4.1: switch rows (main then MCQ), then a student upload's progress
row before the upload, or a teacher paper's batch before the paper, then the record's generations
by id, then its publications. Raw SQL here is constant ``text()`` with bound
parameters; it reads ``uploads`` and ``teacher_papers`` without the soft-delete filter on purpose,
because a deleted record's content is exactly what "restore cannot revive it" is about, and it
does so without the ORM escape hatch (``tests/test_include_deleted_scope.py`` lists its few
users). It writes around the ORM too, so a session that already loaded one of these rows must
refresh it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

import sqlalchemy as sa

from lemely.db.missing_pages_repo import (
    MAIN_SWITCH,
    MCQ_SWITCH,
    MissingPagesError,
    NotFoundError,
    Switch,
    lock_switches,
)
from lemely.db.scheme_retention import mark_unused

if TYPE_CHECKING:
    import datetime
    import uuid

    from sqlalchemy.orm import Session

#: Retire reason on a publication, and ``hold_reason`` on a generation, a drain leaves behind.
SHUTDOWN: Final = "shutdown"

#: Teacher-to-student delivery of a partial result is D4 (v17 §5.3) and release 1 does not build
#: it: ``publish_in`` refuses it. Until it does, a teacher paper's student has no entitlement to a
#: shutdown notice, whatever a stored publication says. Turn this on only together with D4's own
#: current-access rule; the notice code then still requires the paper's *current* link.
TEACHER_STUDENT_DELIVERY: bool = False

RecordKind = Literal["upload", "teacher_paper"]

_UPLOAD: Final = "upload"
_TEACHER_PAPER: Final = "teacher_paper"
_OWNER: Final = "owner"
_STUDENT: Final = "student"


class DrainBlockedError(MissingPagesError):
    """A row that ended without a result still holds content (409 ``drain_blocked``)."""

    def __init__(self, blockers: int) -> None:
        super().__init__("drain_blocked")
        self.blockers = blockers


@dataclass(frozen=True, slots=True)
class Notice:
    """An in-app notice on a record: who sees it and in what role. No marks, no answers."""

    record_kind: str
    record_id: uuid.UUID
    user_id: uuid.UUID
    role: str


@dataclass(frozen=True, slots=True)
class DrainResult:
    """What one batch did. ``done`` is true once the pending marker is clear.

    ``runs_released`` counts records a superseded main claim left ``processing`` and the batch
    returned to ordinary work.
    """

    switch: str
    epoch: int
    done: bool
    records: int
    remaining: int
    publications_retired: int
    restorable_finalised: int
    generations_withdrawn: int
    claims_superseded: int
    runs_released: int
    notices: int


@dataclass(frozen=True, slots=True)
class DrainPreview:
    """What a drain would do now, and who would see a notice for it.

    ``epoch`` is the epoch every batch of this drain must name; ``pending`` is false when the
    marker is already clear (a finished drain, so nothing is left to do).
    """

    switch: str
    epoch: int
    pending: bool
    records: int
    live_publications: int
    restorable_publications: int
    generations_to_withdraw: int
    claims_to_supersede: int
    blockers: int
    notices: tuple[Notice, ...]


# --- the sets the drain works on ----------------------------------------------------------------


def _affected(alias: str) -> str:
    """A feature generation (never the official result) behind the switch being drained.

    ``alias`` names the ``marking_generations`` row; ``:mcq_only`` is true for the MCQ switch.
    """
    return (
        f"({alias}.scope <> 'complete' "
        f"AND (NOT :mcq_only OR {alias}.format IS NULL OR {alias}.format = 'mcq'))"
    )


_AFFECTED: Final = _affected("g")
_LIVE_STATES: Final = "('claimed','draft','current','replaced')"
_READABLE_STATES: Final = "('draft','current','replaced')"
_ENDED_STATES: Final = "('held','failed','superseded','withdrawn')"
#: Still to do on a generation: content or a claim to retire, a live or restorable publication.
_NEEDS_WORK: Final = f"""(
    g.state IN {_LIVE_STATES}
    OR EXISTS (
        SELECT 1 FROM result_publications p
        WHERE p.generation_id = g.id AND (p.retired_at IS NULL OR p.retire_reason = 'delete')
    )
)"""  # noqa: S608 - constants

_RECORDS_TO_DO: Final = f"""
    SELECT 'upload' AS kind, g.upload_id AS record_id
    FROM marking_generations g
    WHERE g.upload_id IS NOT NULL AND {_AFFECTED} AND {_NEEDS_WORK}
    UNION
    SELECT 'teacher_paper' AS kind, g.teacher_paper_id AS record_id
    FROM marking_generations g
    WHERE g.teacher_paper_id IS NOT NULL AND {_AFFECTED} AND {_NEEDS_WORK}
"""  # noqa: S608 - constants
_NEXT_RECORDS: Final = sa.text(
    f"SELECT kind, record_id FROM ({_RECORDS_TO_DO}) r ORDER BY kind, record_id LIMIT :batch"  # noqa: S608 - constants
)
_COUNT_RECORDS: Final = sa.text(
    f"SELECT count(*) FROM ({_RECORDS_TO_DO}) r"  # noqa: S608 - constants
)

_COUNT_BLOCKERS: Final = sa.text(
    f"""
    SELECT count(*) FROM marking_generations g
    WHERE {_AFFECTED} AND g.state IN {_ENDED_STATES} AND (
        g.report IS NOT NULL OR g.report_sha256 IS NOT NULL OR g.resolved_inputs IS NOT NULL
        OR g.scope_snapshot IS NOT NULL OR g.mark_scheme IS NOT NULL OR g.metadata IS NOT NULL
        OR g.page_crops IS NOT NULL OR g.progress IS NOT NULL OR g.awarded_marks IS NOT NULL
        OR g.supplied_marks IS NOT NULL OR g.flagged_leaf_ids <> '[]'::jsonb
        OR g.review_row_ids <> '[]'::jsonb
    )
    """  # noqa: S608 - constants
)

_PREVIEW_GENERATIONS: Final = sa.text(
    f"""
    SELECT
        count(*) FILTER (WHERE g.state IN {_READABLE_STATES}) AS to_withdraw,
        count(*) FILTER (WHERE g.state = 'claimed') AS to_supersede
    FROM marking_generations g WHERE {_AFFECTED}
    """  # noqa: S608 - constants
)
_PREVIEW_PUBLICATIONS: Final = sa.text(
    f"""
    SELECT
        count(*) FILTER (WHERE p.retired_at IS NULL) AS live,
        count(*) FILTER (WHERE p.retire_reason = 'delete') AS restorable
    FROM result_publications p JOIN marking_generations g ON g.id = p.generation_id
    WHERE {_AFFECTED}
    """  # noqa: S608 - constants
)

#: The notices a drain is about to leave, read from the rows before it changes them, with the
#: entitlement :func:`shutdown_notice` will apply afterwards: the owner of every *live* record
#: that loses readable content, and the student of every live publication or restorable one whose
#: stored student is the record's current one (an upload's student is its owner; a teacher paper's
#: only while teacher-to-student delivery is built). A deleted record is told nothing until it is
#: restored; a recipient revoked earlier, for any reason, has no matching current link.
#: ``:record_id`` narrows to one record.
_NOTICE_CANDIDATES: Final = sa.text(
    f"""
    SELECT 'upload' AS kind, g.upload_id AS record_id, u.user_id AS user_id, 'owner' AS role
    FROM marking_generations g JOIN uploads u ON u.id = g.upload_id
    WHERE {_AFFECTED} AND g.state IN {_READABLE_STATES} AND u.deleted_at IS NULL
      AND (CAST(:record_id AS uuid) IS NULL OR g.upload_id = CAST(:record_id AS uuid))
    UNION
    SELECT 'teacher_paper', g.teacher_paper_id, t.uploaded_by, 'owner'
    FROM marking_generations g JOIN teacher_papers t ON t.id = g.teacher_paper_id
    WHERE {_AFFECTED} AND g.state IN {_READABLE_STATES} AND t.deleted_at IS NULL
      AND (CAST(:record_id AS uuid) IS NULL OR g.teacher_paper_id = CAST(:record_id AS uuid))
    UNION
    SELECT 'upload', p.upload_id, p.student_id, 'student'
    FROM result_publications p
    JOIN marking_generations g ON g.id = p.generation_id
    JOIN uploads u ON u.id = p.upload_id
    WHERE {_AFFECTED} AND (p.retired_at IS NULL OR p.retire_reason = 'delete')
      AND p.student_id = u.user_id AND u.deleted_at IS NULL
      AND (CAST(:record_id AS uuid) IS NULL OR p.upload_id = CAST(:record_id AS uuid))
    UNION
    SELECT 'teacher_paper', p.teacher_paper_id, p.student_id, 'student'
    FROM result_publications p
    JOIN marking_generations g ON g.id = p.generation_id
    JOIN teacher_papers t ON t.id = p.teacher_paper_id
    WHERE CAST(:teacher_delivery AS boolean) AND {_AFFECTED}
      AND (p.retired_at IS NULL OR p.retire_reason = 'delete')
      AND p.student_id = t.student_id AND t.deleted_at IS NULL
      AND (CAST(:record_id AS uuid) IS NULL OR p.teacher_paper_id = CAST(:record_id AS uuid))
    """  # noqa: S608 - constants
)

#: One record, one person, as the record is now (see :func:`shutdown_notice`). Each statement
#: finds the record only while it is live and the person is its current owner (or, for a
#: teacher paper, its current student) and says which kinds of evidence the drain left on it.
_UPLOAD_NOTICE: Final = sa.text(
    """
    SELECT
        EXISTS (
            SELECT 1 FROM marking_generations g
            WHERE g.upload_id = u.id AND g.state = 'withdrawn' AND g.hold_reason = 'shutdown'
        ) AS withdrawn,
        EXISTS (
            SELECT 1 FROM result_publications p
            WHERE p.upload_id = u.id AND p.student_id = u.user_id AND p.retire_reason = 'shutdown'
        ) AS retired
    FROM uploads u
    WHERE u.id = :record_id AND u.user_id = :user_id AND u.deleted_at IS NULL
    """
)
_PAPER_NOTICE: Final = sa.text(
    """
    SELECT
        (t.uploaded_by = :user_id AND EXISTS (
            SELECT 1 FROM marking_generations g
            WHERE g.teacher_paper_id = t.id AND g.state = 'withdrawn'
              AND g.hold_reason = 'shutdown'
        )) AS withdrawn,
        (CAST(:teacher_delivery AS boolean) AND t.student_id = :user_id AND EXISTS (
            SELECT 1 FROM result_publications p
            WHERE p.teacher_paper_id = t.id AND p.student_id = t.student_id
              AND p.retire_reason = 'shutdown'
        )) AS retired
    FROM teacher_papers t
    WHERE t.id = :record_id AND t.deleted_at IS NULL
    """
)

# --- locks on one record, in v17 §4.1 order ------------------------------------------------------

_LOCK_PROGRESS: Final = sa.text(
    "SELECT attempt FROM marking_progress WHERE paper_id = :id FOR UPDATE"
)
_LOCK_UPLOAD: Final = sa.text("SELECT id FROM uploads WHERE id = :id FOR UPDATE")
_READ_PAPER_BATCH: Final = sa.text("SELECT batch_id FROM teacher_papers WHERE id = :id")
_LOCK_BATCH: Final = sa.text("SELECT id FROM teacher_upload_batches WHERE id = :batch FOR UPDATE")
_LOCK_PAPER: Final = sa.text("SELECT id FROM teacher_papers WHERE id = :id FOR UPDATE")

# --- giving a record back to ordinary work -------------------------------------------------------

#: What a released run shows its owner. Public copy: no internal names, no cause beyond the switch,
#: and what to do next. A teacher paper stores it in ``teacher_papers.error`` (which the UI shows
#: only for the sentences it allows, so ``routers/marking.py`` lists this one); a student upload
#: stores it on its progress row, as an ordinary failed run stores its message. The next claim
#: clears it in both places.
RELEASED_RUN_MESSAGE: Final = (
    "This run was stopped because the feature was switched off. Mark it again to get results."
)

#: Only a record still ``processing`` under the superseded claim's own stamp / attempt: a newer
#: ordinary run holds another one, a finished run is not ``processing``, and a side claim never
#: calls these. ``updated_at`` moves as it does for every ORM status change (``TimestampMixin``).
#:
#: There is deliberately no ``deleted_at`` filter. A soft-deleted record still in ``processing``
#: is released like any other: nothing holds its run any more, and a later restore would
#: otherwise bring it back stuck in ``processing`` with no run that could ever finish it.
_RELEASE_UPLOAD: Final = sa.text(
    """
    UPDATE uploads SET status = 'failed', updated_at = now()
    WHERE id = :id AND status = 'processing'
    RETURNING id
    """
)
_RELEASE_PAPER: Final = sa.text(
    """
    UPDATE teacher_papers SET status = 'failed', error = :message, updated_at = now()
    WHERE id = :id AND status = 'processing'
      AND run_started_at IS NOT DISTINCT FROM CAST(:stamp AS timestamptz)
    RETURNING id
    """
)
#: An upload has no error column of its own: its failure text lives on the progress row, which
#: ``MarkingProgressRepository.set_error`` writes for an ordinary failed run. The same write, here
#: under the row lock ``_lock_record`` already holds (the repository opens its own transaction and
#: would wait on it), fenced to the attempt the released claim owned.
_STOP_UPLOAD_PROGRESS: Final = sa.text(
    """
    UPDATE marking_progress SET error = :message, updated_at = now()
    WHERE paper_id = :id AND attempt = :attempt
    """
)


@dataclass(frozen=True, slots=True)
class _RecordSql:
    """The statements that act on one record, for the column that names it."""

    lock_generations: sa.TextClause
    lock_publications: sa.TextClause
    retire_live: sa.TextClause
    finalise_restorable: sa.TextClause
    clear_generations: sa.TextClause


def _record_sql(*, column: str) -> _RecordSql:
    """Build the per-record statements; ``column`` is a literal from this file."""
    return _RecordSql(
        lock_generations=sa.text(
            f"SELECT g.id FROM marking_generations g "  # noqa: S608 - constants
            f"WHERE g.{column} = :id ORDER BY g.id FOR UPDATE"
        ),
        lock_publications=sa.text(
            f"SELECT p.id FROM result_publications p "  # noqa: S608 - constants
            f"WHERE p.{column} = :id ORDER BY p.id FOR UPDATE"
        ),
        retire_live=sa.text(
            f"""
            UPDATE result_publications p
            SET retired_at = clock_timestamp(), retire_reason = 'shutdown'
            FROM marking_generations g
            WHERE g.id = p.generation_id AND p.{column} = :id AND p.retired_at IS NULL
              AND {_AFFECTED}
            RETURNING p.id
            """  # noqa: S608 - constants
        ),
        finalise_restorable=sa.text(
            f"""
            UPDATE result_publications p
            SET retire_reason = 'shutdown', retired_lease = NULL
            FROM marking_generations g
            WHERE g.id = p.generation_id AND p.{column} = :id AND p.retire_reason = 'delete'
              AND {_AFFECTED}
            RETURNING p.id
            """  # noqa: S608 - constants
        ),
        clear_generations=sa.text(
            f"""
            UPDATE marking_generations g
            SET state = CASE g.state WHEN 'claimed' THEN 'superseded' ELSE 'withdrawn' END,
                hold_reason = 'shutdown',
                finished_at = COALESCE(g.finished_at, clock_timestamp()),
                report = NULL, report_sha256 = NULL, resolved_inputs = NULL,
                scope_snapshot = NULL, mark_scheme = NULL, metadata = NULL, page_crops = NULL,
                progress = NULL, awarded_marks = NULL, supplied_marks = NULL,
                flagged_leaf_ids = '[]'::jsonb, review_row_ids = '[]'::jsonb
            WHERE g.{column} = :id AND {_AFFECTED} AND g.state IN {_LIVE_STATES}
            RETURNING g.state, g.lane, g.run_stamp, g.run_attempt, g.scheme_version_id
            """  # noqa: S608 - constants
        ),
    )


_RECORD_SQL: Final = {
    _UPLOAD: _record_sql(column="upload_id"),
    _TEACHER_PAPER: _record_sql(column="teacher_paper_id"),
}

_CLEAR_MARKER: Final = sa.text(
    """
    UPDATE feature_switches
    SET pending_drain_epoch = NULL, changed_by = :actor_id, changed_at = clock_timestamp()
    WHERE name = :name AND pending_drain_epoch IS NOT NULL
    """
)


# --- the drain -----------------------------------------------------------------------------------


def _locked_off_switch(session: Session, name: str, *, exclusive: bool) -> Switch:
    """Lock both switch rows (main then MCQ) and return ``name``'s, which must be off."""
    rows = lock_switches(session, exclusive=exclusive)
    row = {MAIN_SWITCH: rows.main, MCQ_SWITCH: rows.mcq}.get(name)
    if row is None:
        raise NotFoundError
    if row.enabled:
        raise MissingPagesError("not_draining")
    return row


def _drain_epoch(row: Switch) -> int:
    """The epoch a drain of this switch is bound to: the pending marker's, else its own."""
    return row.epoch if row.pending_drain_epoch is None else row.pending_drain_epoch


def _refuse_stale(row: Switch, epoch: int) -> None:
    """Refuse ``stale_drain`` unless ``epoch`` is the one this switch is draining (under lock)."""
    if epoch != _drain_epoch(row):
        raise MissingPagesError("stale_drain")


def _count(session: Session, stmt: sa.TextClause, **params: object) -> int:
    return int(session.execute(stmt, params).scalar_one())


def _notices(session: Session, *, mcq_only: bool, record_id: uuid.UUID | None) -> set[Notice]:
    """One notice per (record, person); a person who is the owner is told as the owner."""
    found: dict[tuple[str, uuid.UUID, uuid.UUID], Notice] = {}
    rows = session.execute(
        _NOTICE_CANDIDATES,
        {
            "mcq_only": mcq_only,
            "record_id": record_id,
            "teacher_delivery": TEACHER_STUDENT_DELIVERY,
        },
    )
    for row in rows:
        key = (row.kind, row.record_id, row.user_id)
        if key not in found or row.role == _OWNER:
            found[key] = Notice(row.kind, row.record_id, row.user_id, row.role)
    return set(found.values())


def preview_drain(session: Session, name: str, *, epoch: int | None = None) -> DrainPreview:
    """What :func:`drain` would do to ``name`` now, and who would see a notice. Writes nothing.

    Like the drain, only for a switch that is off. The notice count is the number the drain will
    leave: both come from the same rows and the same entitlement (§6.2: the preview never says
    "emailed"). The result carries the ``epoch`` every batch must name. Pass ``epoch`` to have a
    request made against an earlier shutdown refused ``stale_drain``. The switch rows are taken
    ``FOR SHARE`` and never upgraded; run the batches in their own transactions.
    """
    row = _locked_off_switch(session, name, exclusive=False)
    if epoch is not None:
        _refuse_stale(row, epoch)
    mcq_only = name == MCQ_SWITCH
    generations = session.execute(_PREVIEW_GENERATIONS, {"mcq_only": mcq_only}).one()
    publications = session.execute(_PREVIEW_PUBLICATIONS, {"mcq_only": mcq_only}).one()
    notices = sorted(
        _notices(session, mcq_only=mcq_only, record_id=None),
        key=lambda n: (n.record_kind, str(n.record_id), str(n.user_id), n.role),
    )
    return DrainPreview(
        switch=name,
        epoch=_drain_epoch(row),
        pending=row.pending_drain_epoch is not None,
        records=_count(session, _COUNT_RECORDS, mcq_only=mcq_only),
        live_publications=publications.live,
        restorable_publications=publications.restorable,
        generations_to_withdraw=generations.to_withdraw,
        claims_to_supersede=generations.to_supersede,
        blockers=_count(session, _COUNT_BLOCKERS, mcq_only=mcq_only),
        notices=tuple(notices),
    )


def _lock_record(session: Session, kind: str, record_id: uuid.UUID) -> int:
    """Lock one record in §4.1 order; return a student's official attempt (``0`` for a paper).

    A student upload locks its progress row (if it has one) before the upload, the order the
    pinned claim takes; a teacher paper locks its batch row (if any) before the paper, as
    ``lock_paper_chain`` does. The attempt is read under the progress lock, so it cannot move.
    """
    if kind == _UPLOAD:
        attempt = session.execute(_LOCK_PROGRESS, {"id": record_id}).scalar_one_or_none()
        session.execute(_LOCK_UPLOAD, {"id": record_id})
        return attempt or 0
    batch_id = session.execute(_READ_PAPER_BATCH, {"id": record_id}).scalar_one_or_none()
    if batch_id is not None:
        session.execute(_LOCK_BATCH, {"batch": batch_id})
    session.execute(_LOCK_PAPER, {"id": record_id})
    return 0


def _release_run(
    session: Session,
    kind: str,
    record_id: uuid.UUID,
    *,
    stamp: datetime.datetime | None,
    attempt: int | None,
    official_attempt: int,
) -> bool:
    """Move a record off ``processing`` if the superseded main claim still owns that status.

    Called under the record's locks. A teacher paper must still carry the claim's stamp; a student
    upload's progress row must still be at the claim's attempt. Anything newer is an ordinary run
    the drain has no business ending. A released record gets :data:`RELEASED_RUN_MESSAGE` as its
    reason, and that includes a soft-deleted one (see ``_RELEASE_UPLOAD``).
    """
    if kind == _TEACHER_PAPER:
        params = {"id": record_id, "stamp": stamp, "message": RELEASED_RUN_MESSAGE}
        return session.execute(_RELEASE_PAPER, params).first() is not None
    if attempt != official_attempt:
        return False
    if session.execute(_RELEASE_UPLOAD, {"id": record_id}).first() is None:
        return False
    session.execute(
        _STOP_UPLOAD_PROGRESS,
        {"id": record_id, "attempt": official_attempt, "message": RELEASED_RUN_MESSAGE},
    )
    return True


def drain(
    session: Session,
    name: str,
    *,
    actor_id: uuid.UUID | None,
    epoch: int,
    batch_size: int | None = None,
) -> DrainResult:
    """Run one batch of the drain of switch ``name``; the caller commits, and repeats until done.

    ``epoch`` is the one :func:`preview_drain` reported; it is checked under the exclusive switch
    locks, and another epoch is refused ``stale_drain``. ``batch_size`` caps the records swept
    (``None`` sweeps all). Records go teacher papers first, then uploads, each by id. ``done`` is
    true once nothing is left and the pending marker is clear, which lets ``switch_on`` run.
    Refused with ``not_draining`` while the switch is on (a drain over live content would wipe it),
    ``stale_drain`` for a request bound to another epoch, ``drain_blocked`` while an ended row
    holds content, and ``not_found`` for an unknown or absent switch. A refused batch is undone
    whole (it runs in a savepoint), even if the caller catches the error and commits. Replaying a
    finished drain does nothing.
    """
    if batch_size is not None and batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    switch = _locked_off_switch(session, name, exclusive=True)
    _refuse_stale(switch, epoch)
    with session.begin_nested():
        return _drain_batch(session, name, switch, actor_id=actor_id, batch_size=batch_size)


def _drain_batch(
    session: Session,
    name: str,
    switch: Switch,
    *,
    actor_id: uuid.UUID | None,
    batch_size: int | None,
) -> DrainResult:
    """One batch, under the switch locks ``drain`` holds and inside its savepoint."""
    mcq_only = name == MCQ_SWITCH
    batch = session.execute(_NEXT_RECORDS, {"mcq_only": mcq_only, "batch": batch_size}).all()
    retired = finalised = withdrawn = superseded = released = 0
    notices: set[Notice] = set()
    for kind, record_id in batch:
        sql = _RECORD_SQL[kind]
        params = {"id": record_id, "mcq_only": mcq_only}
        official_attempt = _lock_record(session, kind, record_id)
        session.execute(sql.lock_generations, params)
        session.execute(sql.lock_publications, params)
        notices |= _notices(session, mcq_only=mcq_only, record_id=record_id)
        retired += len(session.execute(sql.retire_live, params).all())
        finalised += len(session.execute(sql.finalise_restorable, params).all())
        let_go: set[uuid.UUID] = set()  # scheme copies a cleared generation pointed at
        for state, lane, stamp, attempt, version_id in session.execute(
            sql.clear_generations, params
        ).all():
            if version_id is not None:
                let_go.add(version_id)
            if state != "superseded":  # a claim is superseded; everything readable is withdrawn
                withdrawn += 1
                continue
            superseded += 1
            if lane == "main" and _release_run(
                session,
                kind,
                record_id,
                stamp=stamp,
                attempt=attempt,
                official_attempt=official_attempt,
            ):
                released += 1
        # Last lock of the record: a scheme copy that nothing live uses now starts its retention
        # clock (a copy a surviving generation still points at keeps no clock).
        mark_unused(session, let_go)

    # Recheck under the same lock, before the marker goes: nothing left to do, nothing holding
    # content. A refusal here undoes the batch (the savepoint), not only what the caller rolls back.
    remaining = _count(session, _COUNT_RECORDS, mcq_only=mcq_only)
    if blockers := _count(session, _COUNT_BLOCKERS, mcq_only=mcq_only):
        raise DrainBlockedError(blockers)
    done = remaining == 0
    if done:
        session.execute(_CLEAR_MARKER, {"name": name, "actor_id": actor_id})
    return DrainResult(
        switch=name,
        epoch=_drain_epoch(switch),
        done=done,
        records=len(batch),
        remaining=remaining,
        publications_retired=retired,
        restorable_finalised=finalised,
        generations_withdrawn=withdrawn,
        claims_superseded=superseded,
        runs_released=released,
        notices=len(notices),
    )


def shutdown_notice(
    session: Session, *, record_kind: RecordKind, record_id: uuid.UUID, user_id: uuid.UUID
) -> Notice | None:
    """The in-app notice a drain left on one record for one person, or ``None``.

    **The caller authorises first.** Call this only after the route has independently checked,
    for this request, that ``user_id`` may see this record today. This function adds its own
    fail-closed reading of the record as it is now, so a stored publication can never widen
    access:

    * a deleted record has none (restore it and the notice is back: the evidence stays);
    * an upload's notice goes to its current owner, who is its only student;
    * a teacher paper's goes to its current uploader; to its current student only while
      :data:`TEACHER_STUDENT_DELIVERY` is on, and then only if the stored publication still names
      the paper's current link. A publication's own ``student_id`` is history, not a grant;
    * a person who is both owner and recipient is told once, as the owner.

    Reads no notification preference and no mail cap, so none can hide one; no marks or answers.
    """
    if record_kind == _UPLOAD:
        found = session.execute(_UPLOAD_NOTICE, {"record_id": record_id, "user_id": user_id})
    elif record_kind == _TEACHER_PAPER:
        found = session.execute(
            _PAPER_NOTICE,
            {
                "record_id": record_id,
                "user_id": user_id,
                "teacher_delivery": TEACHER_STUDENT_DELIVERY,
            },
        )
    else:
        raise ValueError(f"unknown record kind {record_kind!r}")
    row = found.one_or_none()
    # An upload's student is its owner, so for an upload the owner's role comes first as well.
    role = None if row is None else _OWNER if row.withdrawn else _STUDENT if row.retired else None
    return None if role is None else Notice(record_kind, record_id, user_id, role)


__all__ = [
    "RELEASED_RUN_MESSAGE",
    "SHUTDOWN",
    "TEACHER_STUDENT_DELIVERY",
    "DrainBlockedError",
    "DrainPreview",
    "DrainResult",
    "Notice",
    "RecordKind",
    "drain",
    "preview_drain",
    "shutdown_notice",
]
