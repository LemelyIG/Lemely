"""Retention of the private mark scheme a missing-pages run was marked against.

Owner decisions of 2026-12-04:

* when the drain withdraws work, a private scheme copy (``upload_scheme_versions.scheme``) that
  only withdrawn or drained work uses is **kept for thirty days**, then a scheduled job erases it;
* a rerun reuses a cached copy when the source hash matches **exactly**, and never an erased one
  (and, so that a copy built by another kind of source or from other inputs is not mistaken for
  it, only when the stored ``source_kind`` and ``input_identity`` match as well, and it is not
  retired: review I4);
* a user delete still clears a generation's ``mark_scheme`` and report at once; this module does
  not touch that.

**The clock is ``unused_since``** (migration 0078), not ``finished_at`` (which the drain
``COALESCE``s) and not ``retired_at``. A version *stops being used* when no generation that is
live (``claimed``, ``draft``, ``current`` or ``replaced``) points at it and no publication of a
generation that points at it is live or restorable (not retired, or retired only by a delete).
:func:`mark_unused` starts the clock at that moment; :func:`find_reusable_scheme` clears it when a
rerun reuses the copy. A version whose clock is not running is never erased.

**Erasing** (:func:`erase_unused_schemes`) sets ``scheme = NULL`` and
``retired_at = COALESCE(retired_at, now)`` on a version whose clock is thirty days old or more and
which nothing live uses. The row stays: ended generations keep pointing at it and the
``live_has_scheme`` check (``retired_at IS NOT NULL OR scheme IS NOT NULL``) holds. The job is
idempotent: an erased version has no scheme and is not picked again.

**Keeping the clock true.** The clock follows the references, but a writer that ends or adds a
reference can miss :func:`mark_unused` or :func:`find_reusable_scheme`, and the database cannot
stop it (the foreign key takes only ``KEY SHARE``, which ``NO KEY UPDATE`` does not conflict
with). :func:`reconcile_clocks` is the safety net the job runs next to the erase: it **clears** a
running clock on a copy something still uses (otherwise the copy loses its thirty days of grace
when it is freed, because ``mark_unused`` never moves a running clock: review m1), and it
**starts** a clock on a copy nothing uses whose clock is not running, once the copy is a day
old so that the moment between its store and its first reference never counts (otherwise an
ender that forgot ``mark_unused`` keeps the copy forever: review I2). Neither erases or reads a
scheme, both skip a row a writer holds, and both are bounded by a limit, so a pass that finds
either is a signal that some writer broke the contract, not a way for it to stay broken. What it
cannot do is undo a generation that already points at an erased copy: that needs a database
constraint. The erase itself never trusts a clock: it checks the references again under the lock
(a statement of its own), so a clock started wrongly cannot erase a copy something uses.

**Locks.** A version row is locked ``FOR NO KEY UPDATE`` by all three writers. It is the last lock
taken: the drain takes it after the record, generation and publication locks (v17 §4.1), and a
claim path that reuses a copy must too. The erase job takes no other lock, so it cannot be one
side of a cycle; it skips a row someone else holds (``SKIP LOCKED``) and takes it on the next pass,
and it re-checks the clock, the scheme and the references in a second statement once it holds the
rows. A reuse that holds the row (clock cleared, caller not yet committed) therefore beats the job
whichever of them is first.

**Who ends a reference today: only the drain** (it calls :func:`mark_unused`). Checked on this
branch: a user's soft delete and its restore (``deletion_repo``) and a teacher paper's delete write
``deleted_at`` and withdraw review items, never a generation, publication or scheme row, so a
deleted record's generations stay live and its copy stays in use until the hard purge; the hard
purge and an account purge delete the ``uploads`` row, and ``upload_scheme_versions`` and
``marking_generations`` cascade from it, so the copy goes with it at once; ``publish_in`` only
moves ``current`` to ``replaced`` (still live) and retires a publication as ``superseded`` (its
generation stays live). Any writer added later that ends the last reference to a copy (a delete
that withdraws or clears generations) or retires a copy must call :func:`mark_unused` for the
affected versions in the same transaction, after its record, generation and publication locks;
one that points a generation at a copy again must go through :func:`find_reusable_scheme`.

**What the first-readable writer must do** (it does not exist yet, so ``find_reusable_scheme`` and
:func:`translate_erased_scheme` have no caller; TODO(retention)). It is *not* the claim: a
``claimed`` generation carries no ``scheme_version_id`` (migration 0077 asks for one only from the
readable states) and the claim does not know the ``source_revision`` or ``input_identity`` a reuse
must match (v17 §2.3: the scheme resolves after the claim, where the run reads its inputs). The
writer that stores a run's first readable generation, behind
:func:`~lemely.db.missing_pages_lifecycle.begin_fenced`, calls :func:`find_reusable_scheme` in the
transaction that writes the new generation's ``scheme_version_id`` and wraps that write in
:func:`translate_erased_scheme`. The foreign key alone does not stop a generation pointing at a
copy the job has just emptied; the lock and the ``scheme IS NOT NULL`` re-check inside
:func:`find_reusable_scheme` do, and the guard trigger of migration 0079 is the last word.

Every function takes the caller's :class:`~sqlalchemy.orm.Session` and none commits. Raw SQL is
constant ``text()`` with bound parameters. Ownership is not checked here: ``upload_id`` comes from a
caller that has already authorised the record.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Final, NamedTuple

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from lemely.db.models.missing_pages import UploadSchemeVersion

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable, Iterator
    from datetime import datetime

    from sqlalchemy.orm import Session

#: How long a scheme copy outlives its last use.
RETENTION: Final = timedelta(days=30)

#: How far past due a copy may be before an admin sees it as a stalled job rather than a job that
#: has not run in the last instant (the same one-day margin as ``purge_backlog``).
BACKLOG_GRACE: Final = timedelta(days=1)

#: How old a copy must be before :func:`reconcile_clocks` may start a clock on it. A copy is
#: unreferenced for a moment between its store and the first reference write; a clock started in
#: that moment could erase a copy the next write is about to use. It reuses the one-day margin of
#: :data:`BACKLOG_GRACE`, which dwarfs any request or lease.
NEW_COPY_GRACE: Final = BACKLOG_GRACE

#: The constraint name the database reports when a generation is written against an erased copy
#: (the trigger of migration 0079); :func:`translate_erased_scheme` recognises it by this name.
ERASED_SCHEME_CONSTRAINT: Final = "ck_marking_generations_scheme_not_erased"

#: Versions erased by one run. The sweeper runs every minute; the rest wait for the next pass.
DEFAULT_ERASE_LIMIT: Final = 100

#: The statement-level clock: ``now`` when a caller injects one (a test, the sweeper's clock),
#: else the database's transaction time.
_NOW: Final = "COALESCE(CAST(:now AS timestamptz), now())"

_LIVE_STATES: Final = "('claimed','draft','current','replaced')"

#: A version (alias ``v``) something still uses: a live generation points at it, or a generation
#: that points at it has a publication that is live or restorable (retired only by a delete).
_IN_USE: Final = f"""EXISTS (
    SELECT 1 FROM marking_generations g
    WHERE g.scheme_version_id = v.id
      AND (
          g.state IN {_LIVE_STATES}
          OR EXISTS (
              SELECT 1 FROM result_publications p
              WHERE p.generation_id = g.id
                AND (p.retired_at IS NULL OR p.retire_reason = 'delete')
          )
      )
)"""  # noqa: S608 - constants

_LOCK_VERSIONS: Final = sa.text(
    "SELECT v.id FROM upload_scheme_versions v WHERE v.id = ANY(CAST(:ids AS uuid[])) "
    "ORDER BY v.id FOR NO KEY UPDATE"
)

_MARK_UNUSED: Final = sa.text(
    f"""
    UPDATE upload_scheme_versions v
    SET unused_since = clock_timestamp()
    WHERE v.id = ANY(CAST(:ids AS uuid[]))
      AND v.unused_since IS NULL AND v.scheme IS NOT NULL AND NOT {_IN_USE}
    RETURNING v.id
    """  # noqa: S608 - constants
)

#: Step one of the erase: take the due rows, oldest first, skipping any a writer holds and any
#: still in use (those never count against the limit, so they cannot starve later due rows).
_LOCK_DUE: Final = sa.text(
    f"""
    SELECT v.id FROM upload_scheme_versions v
    WHERE v.unused_since <= {_NOW} - CAST(:age AS interval)
      AND v.scheme IS NOT NULL AND NOT {_IN_USE}
    ORDER BY v.unused_since, v.id
    LIMIT :limit
    FOR NO KEY UPDATE OF v SKIP LOCKED
    """  # noqa: S608 - constants
)

#: Step two: with the rows held, check again (a statement of its own, so it sees what committed
#: while the rows were being taken) and erase only what is still due and unused.
_ERASE: Final = sa.text(
    f"""
    UPDATE upload_scheme_versions v
    SET scheme = NULL, retired_at = COALESCE(v.retired_at, {_NOW})
    WHERE v.id = ANY(CAST(:ids AS uuid[]))
      AND v.unused_since <= {_NOW} - CAST(:age AS interval)
      AND v.scheme IS NOT NULL AND NOT {_IN_USE}
    RETURNING v.id
    """  # noqa: S608 - constants
)

#: Repair, step one: running clocks on copies something still uses. Oldest first, skipping any a
#: writer holds, so a reuse or a drain in flight is never waited for.
_LOCK_STALE_CLOCKS: Final = sa.text(
    f"""
    SELECT v.id FROM upload_scheme_versions v
    WHERE v.unused_since IS NOT NULL AND v.scheme IS NOT NULL AND {_IN_USE}
    ORDER BY v.unused_since, v.id
    LIMIT :limit
    FOR NO KEY UPDATE OF v SKIP LOCKED
    """  # noqa: S608 - constants
)
_CLEAR_CLOCKS: Final = sa.text(
    f"""
    UPDATE upload_scheme_versions v
    SET unused_since = NULL
    WHERE v.id = ANY(CAST(:ids AS uuid[]))
      AND v.unused_since IS NOT NULL AND v.scheme IS NOT NULL AND {_IN_USE}
    RETURNING v.id
    """  # noqa: S608 - constants
)
#: Repair, step two: copies nothing uses, no clock is running on and that are older than the
#: grace for a new copy. Oldest copy first.
_LOCK_UNCLOCKED: Final = sa.text(
    f"""
    SELECT v.id FROM upload_scheme_versions v
    WHERE v.unused_since IS NULL AND v.scheme IS NOT NULL AND NOT {_IN_USE}
      AND v.created_at <= {_NOW} - CAST(:grace AS interval)
    ORDER BY v.created_at, v.id
    LIMIT :limit
    FOR NO KEY UPDATE OF v SKIP LOCKED
    """  # noqa: S608 - constants
)
_START_CLOCKS: Final = sa.text(
    f"""
    UPDATE upload_scheme_versions v
    SET unused_since = {_NOW}
    WHERE v.id = ANY(CAST(:ids AS uuid[]))
      AND v.unused_since IS NULL AND v.scheme IS NOT NULL AND NOT {_IN_USE}
    RETURNING v.id
    """  # noqa: S608 - constants
)
_BACKLOG: Final = sa.text(
    f"""
    SELECT count(*) FROM upload_scheme_versions v
    WHERE v.unused_since < {_NOW} - CAST(:age AS interval)
      AND v.scheme IS NOT NULL AND NOT {_IN_USE}
    """  # noqa: S608 - constants
)


def mark_unused(session: Session, version_ids: Iterable[uuid.UUID]) -> int:
    """Start the thirty-day clock on each version that nothing live uses any more.

    Call it after the writes that ended references, in the same transaction and under the record's
    locks (the drain does). A version still used, already marked, or already erased is left as it
    is, so a replay or a second ender cannot move a running clock. Returns how many it started.
    """
    ids = sorted(set(version_ids))
    if not ids:
        return 0
    session.execute(_LOCK_VERSIONS, {"ids": ids})
    return len(session.execute(_MARK_UNUSED, {"ids": ids}).all())


def erase_unused_schemes(
    session: Session, *, now: datetime | None = None, limit: int = DEFAULT_ERASE_LIMIT
) -> int:
    """Erase up to ``limit`` scheme copies unused for :data:`RETENTION` or longer; return how many.

    ``now`` defaults to the database's clock. Idempotent: a copy already erased is not picked
    again, and a copy with no running clock or any live use is never picked. Works in the
    caller's transaction and does not commit; the rows it erased stay locked until the caller does.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    params: dict[str, object] = {"now": now, "age": RETENTION}
    due = session.execute(_LOCK_DUE, {**params, "limit": limit}).scalars().all()
    if not due:
        return 0
    return len(session.execute(_ERASE, {**params, "ids": sorted(due)}).all())


class ClockRepairs(NamedTuple):
    """What one :func:`reconcile_clocks` pass changed; both counts are zero when writers behave."""

    cleared: int
    started: int


def reconcile_clocks(
    session: Session, *, now: datetime | None = None, limit: int = DEFAULT_ERASE_LIMIT
) -> ClockRepairs:
    """Make every clock agree with the references: the safety net behind the writers' contract.

    Clears the running clock of a copy a live generation or publication still uses (review m1:
    a freed copy then gets the full thirty days, not what is left of an old clock), and starts a
    clock at ``now`` on a copy nothing uses whose clock is not running, once the copy is
    :data:`NEW_COPY_GRACE` old so that the moment between its store and its first reference
    never starts one (review I2: an ender that forgot :func:`mark_unused` no longer keeps the
    copy forever). Up to ``limit`` rows per kind; a row a writer holds is skipped and taken on
    the next pass; each row is checked again under its lock, so a reference that committed
    meanwhile wins. Idempotent, works in the caller's transaction and does not commit. Run it in
    the same pass as :func:`erase_unused_schemes`.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    params: dict[str, object] = {"now": now, "limit": limit}
    stale = session.execute(_LOCK_STALE_CLOCKS, {"limit": limit}).scalars().all()
    cleared = len(session.execute(_CLEAR_CLOCKS, {"ids": sorted(stale)}).all()) if stale else 0
    unclocked = (
        session.execute(_LOCK_UNCLOCKED, {**params, "grace": NEW_COPY_GRACE}).scalars().all()
    )
    started = (
        len(session.execute(_START_CLOCKS, {"now": now, "ids": sorted(unclocked)}).all())
        if unclocked
        else 0
    )
    return ClockRepairs(cleared=cleared, started=started)


def erase_backlog(session: Session, *, now: datetime | None = None) -> int:
    """Copies more than :data:`BACKLOG_GRACE` past their erase time and still holding a scheme.

    A healthy job keeps this at zero; a rising count means the erase is falling behind, which
    nothing else on the admin screen would show, since the copy is invisible to every tenant.
    """
    age = RETENTION + BACKLOG_GRACE
    return int(session.execute(_BACKLOG, {"now": now, "age": age}).scalar_one())


def find_reusable_scheme(
    session: Session,
    upload_id: uuid.UUID,
    source_revision: str,
    *,
    source_kind: str,
    input_identity: str,
) -> UploadSchemeVersion | None:
    """The cached scheme of ``upload_id`` that was built from exactly this source and these inputs.

    A copy matches only when ``source_revision`` (the source hash), ``source_kind`` and
    ``input_identity`` all equal what it was stored with: the same bytes under another kind of
    source, or built from other inputs, are not the same scheme (review I4). Exact equality only
    (no prefix, case folding or trimming); an empty hash, kind or identity matches nothing. Never
    a copy whose scheme was erased, and never a retired one: retiring withdraws a copy from use,
    so only the live version can be a cache hit. Of several matches the newest version wins.
    A match is **taken**: the row is locked ``FOR NO KEY UPDATE`` and its ``unused_since`` is
    cleared, in the caller's transaction, so the erase job neither erases it under the caller nor
    after a commit. Call this in the transaction that writes the new generation's
    ``scheme_version_id``; if the caller rolls back, the clock is as it was. The copy is read from
    the returned row's ``scheme``.
    """
    if not (source_revision and source_kind and input_identity):
        return None
    row = session.execute(
        sa.select(UploadSchemeVersion)
        .where(
            UploadSchemeVersion.upload_id == upload_id,
            UploadSchemeVersion.source_revision == source_revision,
            UploadSchemeVersion.source_kind == source_kind,
            UploadSchemeVersion.input_identity == input_identity,
            UploadSchemeVersion.scheme.is_not(None),
            UploadSchemeVersion.retired_at.is_(None),
        )
        .order_by(UploadSchemeVersion.version.desc())
        .limit(1)
        # Re-read the row if the session already holds it: the lock may have waited for an erase.
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.unused_since is not None:
        row.unused_since = None
        session.flush()
    return row


class SchemeErasedError(Exception):
    """A generation was written against a scheme copy the retention job has erased."""


@contextmanager
def translate_erased_scheme() -> Iterator[None]:
    """Turn the database's refusal of an erased copy into :class:`SchemeErasedError`.

    Wrap the statement that writes ``marking_generations.scheme_version_id``: the flush of a run's
    first readable generation, in the writer behind ``begin_fenced`` (not the claim, whose
    ``claimed`` row has no ``scheme_version_id``). Any other
    :class:`~sqlalchemy.exc.IntegrityError` passes through untouched. The statement has failed, so
    the caller's transaction is unusable until it rolls back (or the write ran in a savepoint): the
    handler stores a fresh copy and writes again, or reports the failure.
    """
    try:
        yield
    except IntegrityError as exc:
        diag = getattr(exc.orig, "diag", None)
        if getattr(diag, "constraint_name", None) != ERASED_SCHEME_CONSTRAINT:
            raise
        raise SchemeErasedError("the scheme copy was erased") from exc


__all__ = [
    "BACKLOG_GRACE",
    "DEFAULT_ERASE_LIMIT",
    "ERASED_SCHEME_CONSTRAINT",
    "RETENTION",
    "ClockRepairs",
    "SchemeErasedError",
    "erase_backlog",
    "erase_unused_schemes",
    "find_reusable_scheme",
    "mark_unused",
    "reconcile_clocks",
    "translate_erased_scheme",
]
