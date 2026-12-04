"""The drain of the missing-pages feature (design v17 §6.2 step 2; build slice B8 S4).

``switch_off`` (slice 1) disables a switch, raises its epoch and sets a drain-pending marker; this
module empties what the switch stood for and only then clears the marker, which is what lets
``switch_on`` run. One call, :func:`drain`, does one batch under the exclusive switch rows and the
record locks:

* retires the live partial publications behind the switch with ``shutdown``;
* withdraws drafts, current and replaced content (a side draft too, and a deleted record's);
* supersedes claims, whether leased, queued or expired, and clears every content column of each
  row it moves (the ``cleared`` constraint of migration 0065 is the shape; the drain meets it);
* makes previously retired but restorable publications final (retired by a delete, reason
  ``delete``): their reason becomes ``shutdown`` and their ``retired_lease`` is dropped, so no
  restore can revive them;
* refuses, and rolls the batch back, while a row that ended without a result still holds content
  (the constraint says none can; a non-zero count blocks the drain);
* clears ``pending_drain_epoch`` once nothing is left, rechecked under the same lock.

No official result or complete draft is touched: only generations whose scope is not ``complete``
are affected. The main switch affects every feature generation; the MCQ switch only those whose
format is ``mcq`` or not yet known, never a theory run (§6.2).

**Notices are derived, not written** (D1, decided 2026-12-01: in-app only, no email). The drain
inserts no ``notifications`` and no ``email_outbox`` row, so no preference and no mail cap can
suppress one. The rows it leaves behind are the notices: a generation ``withdrawn`` with
``hold_reason = 'shutdown'`` is the uploader's, and a publication retired with ``shutdown`` is the
student's. :func:`shutdown_notices` reads them. A claim that showed nothing, and a recipient
revoked before the drain, get none; a side draft gives its owner one and nobody else. A notice
names a record and a person, never marks or answers.

Every function takes the caller's :class:`~sqlalchemy.orm.Session` and none commits, so an
interrupted batch rolls back whole. A batch is idempotent: it acts on what is left, in record
order (teacher papers, then uploads, each by id), so a replay finds nothing and a resume carries on.
Locks follow v17 §4.1: switch rows (main then MCQ), the record, its generations by id, then its
publications. Raw SQL here is constant ``text()`` with bound parameters; it reads ``uploads`` and
``teacher_papers`` without the soft-delete filter on purpose, because a deleted record's content
is exactly what "restore cannot revive it" is about, and it does so without the ORM escape hatch
(``tests/test_include_deleted_scope.py`` lists its few users).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa

from lemely.db.missing_pages_repo import (
    MAIN_SWITCH,
    MCQ_SWITCH,
    MissingPagesError,
    NotFoundError,
    Switch,
    lock_switches,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

#: Retire reason on a publication, and ``hold_reason`` on a generation, a drain leaves behind.
SHUTDOWN: Final = "shutdown"

_UPLOAD: Final = "upload"
_TEACHER_PAPER: Final = "teacher_paper"
_OWNER: Final = "owner"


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
    """What one batch did. ``done`` is true once the pending marker is clear."""

    switch: str
    epoch: int
    done: bool
    records: int
    remaining: int
    publications_retired: int
    restorable_finalised: int
    generations_withdrawn: int
    claims_superseded: int
    notices: int


@dataclass(frozen=True, slots=True)
class DrainPreview:
    """What a drain would do now, and who would see a notice for it."""

    switch: str
    records: int
    live_publications: int
    restorable_publications: int
    generations_to_withdraw: int
    claims_to_supersede: int
    blockers: int
    notices: tuple[Notice, ...]


# --- the sets the drain works on ----------------------------------------------------------------

#: A feature generation (never the official result) behind the switch being drained. ``g`` is the
#: generation, ``:mcq_only`` is true for the MCQ switch.
_AFFECTED: Final = (
    "(g.scope <> 'complete' AND (NOT :mcq_only OR g.format IS NULL OR g.format = 'mcq'))"
)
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

#: The notices a drain is about to write, read from the rows before it changes them: the owner of
#: every record that loses readable content, and the student of every publication that is live or
#: restorable (not one revoked earlier for another reason). ``:record_id`` narrows to one record.
_NOTICE_CANDIDATES: Final = sa.text(
    f"""
    SELECT 'upload' AS kind, g.upload_id AS record_id, u.user_id AS user_id, 'owner' AS role
    FROM marking_generations g JOIN uploads u ON u.id = g.upload_id
    WHERE {_AFFECTED} AND g.state IN {_READABLE_STATES}
      AND (CAST(:record_id AS uuid) IS NULL OR g.upload_id = CAST(:record_id AS uuid))
    UNION
    SELECT 'teacher_paper', g.teacher_paper_id, t.uploaded_by, 'owner'
    FROM marking_generations g JOIN teacher_papers t ON t.id = g.teacher_paper_id
    WHERE {_AFFECTED} AND g.state IN {_READABLE_STATES}
      AND (CAST(:record_id AS uuid) IS NULL OR g.teacher_paper_id = CAST(:record_id AS uuid))
    UNION
    SELECT 'upload', p.upload_id, p.student_id, 'student'
    FROM result_publications p JOIN marking_generations g ON g.id = p.generation_id
    WHERE {_AFFECTED} AND p.upload_id IS NOT NULL
      AND (p.retired_at IS NULL OR p.retire_reason = 'delete')
      AND (CAST(:record_id AS uuid) IS NULL OR p.upload_id = CAST(:record_id AS uuid))
    UNION
    SELECT 'teacher_paper', p.teacher_paper_id, p.student_id, 'student'
    FROM result_publications p JOIN marking_generations g ON g.id = p.generation_id
    WHERE {_AFFECTED} AND p.teacher_paper_id IS NOT NULL
      AND (p.retired_at IS NULL OR p.retire_reason = 'delete')
      AND (CAST(:record_id AS uuid) IS NULL OR p.teacher_paper_id = CAST(:record_id AS uuid))
    """  # noqa: S608 - constants
)

#: The notices a drain left behind, for one person (see the module docstring).
_SHUTDOWN_NOTICES: Final = sa.text(
    """
    SELECT 'upload' AS kind, g.upload_id AS record_id, u.user_id AS user_id, 'owner' AS role
    FROM marking_generations g JOIN uploads u ON u.id = g.upload_id
    WHERE u.user_id = :user_id AND g.state = 'withdrawn' AND g.hold_reason = 'shutdown'
    UNION
    SELECT 'teacher_paper', g.teacher_paper_id, t.uploaded_by, 'owner'
    FROM marking_generations g JOIN teacher_papers t ON t.id = g.teacher_paper_id
    WHERE t.uploaded_by = :user_id AND g.state = 'withdrawn' AND g.hold_reason = 'shutdown'
    UNION
    SELECT 'upload', p.upload_id, p.student_id, 'student'
    FROM result_publications p
    WHERE p.student_id = :user_id AND p.upload_id IS NOT NULL AND p.retire_reason = 'shutdown'
    UNION
    SELECT 'teacher_paper', p.teacher_paper_id, p.student_id, 'student'
    FROM result_publications p
    WHERE p.student_id = :user_id AND p.teacher_paper_id IS NOT NULL
      AND p.retire_reason = 'shutdown'
    """
)


@dataclass(frozen=True, slots=True)
class _RecordSql:
    """The statements that act on one record, for the column that names it."""

    lock_record: sa.TextClause
    lock_generations: sa.TextClause
    lock_publications: sa.TextClause
    retire_live: sa.TextClause
    finalise_restorable: sa.TextClause
    clear_generations: sa.TextClause


def _record_sql(*, table: str, column: str) -> _RecordSql:
    """Build the per-record statements; ``table`` and ``column`` are literals from this file."""
    return _RecordSql(
        lock_record=sa.text(
            f"SELECT id FROM {table} WHERE id = :id FOR UPDATE"  # noqa: S608 - constants
        ),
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
            RETURNING g.state
            """  # noqa: S608 - constants
        ),
    )


_RECORD_SQL: Final = {
    _UPLOAD: _record_sql(table="uploads", column="upload_id"),
    _TEACHER_PAPER: _record_sql(table="teacher_papers", column="teacher_paper_id"),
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


def _count(session: Session, stmt: sa.TextClause, **params: object) -> int:
    return int(session.execute(stmt, params).scalar_one())


def _notices(session: Session, *, mcq_only: bool, record_id: uuid.UUID | None) -> set[Notice]:
    """One notice per (record, person); a person who is the owner is told as the owner."""
    found: dict[tuple[str, uuid.UUID, uuid.UUID], Notice] = {}
    rows = session.execute(_NOTICE_CANDIDATES, {"mcq_only": mcq_only, "record_id": record_id})
    for row in rows:
        key = (row.kind, row.record_id, row.user_id)
        if key not in found or row.role == _OWNER:
            found[key] = Notice(row.kind, row.record_id, row.user_id, row.role)
    return set(found.values())


def preview_drain(session: Session, name: str) -> DrainPreview:
    """What :func:`drain` would do to ``name`` now, and who would see a notice. Writes nothing.

    Like the drain, only for a switch that is off. The notice count is the number the drain will
    write: both come from the same rows (§6.2: the preview never says "emailed").
    """
    _locked_off_switch(session, name, exclusive=False)
    mcq_only = name == MCQ_SWITCH
    generations = session.execute(_PREVIEW_GENERATIONS, {"mcq_only": mcq_only}).one()
    publications = session.execute(_PREVIEW_PUBLICATIONS, {"mcq_only": mcq_only}).one()
    notices = sorted(
        _notices(session, mcq_only=mcq_only, record_id=None),
        key=lambda n: (n.record_kind, str(n.record_id), str(n.user_id), n.role),
    )
    return DrainPreview(
        switch=name,
        records=_count(session, _COUNT_RECORDS, mcq_only=mcq_only),
        live_publications=publications.live,
        restorable_publications=publications.restorable,
        generations_to_withdraw=generations.to_withdraw,
        claims_to_supersede=generations.to_supersede,
        blockers=_count(session, _COUNT_BLOCKERS, mcq_only=mcq_only),
        notices=tuple(notices),
    )


def drain(
    session: Session, name: str, *, actor_id: uuid.UUID | None, batch_size: int | None = None
) -> DrainResult:
    """Run one batch of the drain of switch ``name``; the caller commits, and repeats until done.

    ``batch_size`` caps the records swept (``None`` sweeps all). Records go teacher papers first,
    then uploads, each by id. ``done`` is true once nothing is left and the pending marker is
    clear, which lets ``switch_on`` run. Refused with ``not_draining`` while the switch is on (a
    drain over live content would wipe it), ``drain_blocked`` while an ended row holds content
    (the batch is then rolled back by the caller's rollback), and ``not_found`` for an unknown or
    absent switch. Replaying a finished drain does nothing.
    """
    if batch_size is not None and batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    switch = _locked_off_switch(session, name, exclusive=True)
    mcq_only = name == MCQ_SWITCH
    batch = session.execute(_NEXT_RECORDS, {"mcq_only": mcq_only, "batch": batch_size}).all()
    retired = finalised = withdrawn = superseded = 0
    notices: set[Notice] = set()
    for kind, record_id in batch:
        sql = _RECORD_SQL[kind]
        params = {"id": record_id, "mcq_only": mcq_only}
        session.execute(sql.lock_record, params)
        session.execute(sql.lock_generations, params)
        session.execute(sql.lock_publications, params)
        notices |= _notices(session, mcq_only=mcq_only, record_id=record_id)
        retired += len(session.execute(sql.retire_live, params).all())
        finalised += len(session.execute(sql.finalise_restorable, params).all())
        for state in session.execute(sql.clear_generations, params).scalars():
            if state == "superseded":
                superseded += 1
            else:
                withdrawn += 1

    # Recheck under the same lock, before the marker goes: nothing left to do, nothing holding
    # content. A refusal here rolls the whole batch back with the caller's transaction.
    remaining = _count(session, _COUNT_RECORDS, mcq_only=mcq_only)
    if blockers := _count(session, _COUNT_BLOCKERS, mcq_only=mcq_only):
        raise DrainBlockedError(blockers)
    done = remaining == 0
    if done:
        session.execute(_CLEAR_MARKER, {"name": name, "actor_id": actor_id})
    return DrainResult(
        switch=name,
        epoch=switch.epoch,
        done=done,
        records=len(batch),
        remaining=remaining,
        publications_retired=retired,
        restorable_finalised=finalised,
        generations_withdrawn=withdrawn,
        claims_superseded=superseded,
        notices=len(notices),
    )


def shutdown_notices(session: Session, user_id: uuid.UUID) -> list[Notice]:
    """The in-app notices a drain left for ``user_id``, derived from the rows it wrote.

    Reads no notification preference and no mail cap, so none can hide one. The uploader is told
    for each record whose content was withdrawn, a student for each publication retired with
    ``shutdown``; a person who is both is told once, as the owner. Ordered by record.
    """
    found: dict[tuple[str, uuid.UUID], Notice] = {}
    for row in session.execute(_SHUTDOWN_NOTICES, {"user_id": user_id}):
        key = (row.kind, row.record_id)
        if key not in found or row.role == _OWNER:
            found[key] = Notice(row.kind, row.record_id, row.user_id, row.role)
    return sorted(found.values(), key=lambda n: (n.record_kind, str(n.record_id)))


__all__ = [
    "SHUTDOWN",
    "DrainBlockedError",
    "DrainPreview",
    "DrainResult",
    "Notice",
    "drain",
    "preview_drain",
    "shutdown_notices",
]
