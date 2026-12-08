"""Publish drafts and roll a changeset back.

This is the only path by which an admin edit reaches the tables students are
graded against. Each call is one READ COMMITTED transaction: it takes the
reference lock exclusively *before* inserting the changeset (so ``position``
follows lock order), re-checks everything under row locks, and collects every
reason to refuse before it writes anything. A changeset is append-only;
"rolled back by" is derived from ``reverts_id``.

Production rolls back (and restores) only what the admin previewed (R13): the
call names the preview's hash, which is recomputed under the lock, and may
keep the blocked rows the preview listed instead of refusing. It waits as a
release does (:mod:`lemely.reference_admin.limits`).
"""

from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import aliased

from lemely.db.models.reference_admin import (
    ReferenceChangeRow,
    ReferenceChangeset,
    ReferenceDraft,
)
from lemely.reference_admin import limits
from lemely.reference_admin.canonical import canonical_json, key_id
from lemely.reference_admin.datasets.corpus_files import CorpusFilesDataset
from lemely.reference_admin.datasets.mark_schemes import MarkSchemesDataset
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.drafts import DraftView, state_hash, write_audit
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.gate import PRODUCTION_SERVICE
from lemely.reference_admin.guards import lock_reference
from lemely.reference_admin.limits import PUBLISH_MAX_DRAFTS
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.release_diff import DiffRow, _in_use
from lemely.reference_admin.types import (
    Change,
    ChangeRow,
    Issue,
    JsonDict,
    ReferenceConflict,
    ReferenceInvalid,
    RowState,
)
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from datetime import datetime

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.reference_admin.types import DatasetId

LOCK_TIMEOUT_MS = 5_000

#: Lock timeout, deadlock, serialization failure: nothing was written, try again.
_BUSY = frozenset({"55P03", "40P01", "40001"})
#: Production also ends a transaction past the time budget or left idle too long.
_BUSY_PRODUCTION = _BUSY | {"25P04", "25P03"}
OBJECT_MISSING = "object_missing"
IN_USE = "in_use"
_KIND_TEXT = {"publish": "Published", "rollback": "Rolled back"}

Counts = dict[str, int]


@dataclass(frozen=True)
class DraftRef:
    """A draft at the revision the admin reviewed."""

    id: uuid.UUID
    revision: int


@dataclass(frozen=True)
class ChangesetView:
    id: uuid.UUID
    position: int
    kind: Literal["publish", "rollback", "release"]
    datasets: list[DatasetId]
    summary: dict[str, Counts]
    reason: str
    request_id: uuid.UUID
    reverts_id: uuid.UUID | None
    rolled_back_by: uuid.UUID | None
    created_by: uuid.UUID | None
    created_at: datetime
    release_no: int | None = None
    #: The blocked rows a production rollback left alone (R13).
    kept: list[JsonDict] | None = None


@dataclass(frozen=True)
class Blocker:
    """One row a rollback cannot restore, and why.

    ``by_release`` names the later release that changed the row; ``message``
    says in admin words what still uses an ``in_use`` row.
    """

    dataset: DatasetId
    key: JsonDict
    reason: str
    by_release: int | None = None
    message: str | None = None

    def as_dict(self) -> JsonDict:
        return {
            "dataset": self.dataset,
            "key": self.key,
            "keyId": key_id(self.key),
            "reason": self.reason,
            "byRelease": self.by_release,
            "message": self.message,
        }


@dataclass(frozen=True)
class RollbackPreview:
    """What a production rollback of one changeset would do now."""

    preview_sha256: str
    undoable: int
    blocked: tuple[Blocker, ...]


@dataclass(frozen=True)
class Status:
    """Where a changeset stands; ``revert_target_id`` is what Roll back or Restore undoes."""

    status: Literal["live", "rolled_back", "superseded"]
    revert_target_id: uuid.UUID


def _checkpoint(step: str) -> None:
    """Called after each write step; tests inject faults and pauses here."""


# ---------------------------------------------------------------------------
# Reads.
# ---------------------------------------------------------------------------


def get_changeset(session: Session, changeset_id: uuid.UUID) -> ChangesetView | None:
    revert = aliased(ReferenceChangeset)
    found = session.execute(
        sa.select(ReferenceChangeset, revert.id)
        .outerjoin(revert, revert.reverts_id == ReferenceChangeset.id)
        .where(ReferenceChangeset.id == changeset_id)
    ).first()
    if found is None:
        return None
    record, rolled_back_by = found
    return ChangesetView(
        id=record.id,
        position=record.position,
        kind=cast("Literal['publish', 'rollback', 'release']", record.kind),
        datasets=cast("list[DatasetId]", list(record.datasets)),
        summary=cast("dict[str, Counts]", record.summary),
        reason=record.reason,
        request_id=record.request_id,
        reverts_id=record.reverts_id,
        rolled_back_by=rolled_back_by,
        created_by=record.created_by,
        created_at=record.created_at,
        release_no=record.release_no,
        kept=cast("list[JsonDict] | None", record.kept),
    )


def change_rows(session: Session, changeset_id: uuid.UUID) -> list[ChangeRow]:
    """The rows of a changeset in the order they were written."""
    records = session.scalars(
        sa.select(ReferenceChangeRow)
        .where(ReferenceChangeRow.changeset_id == changeset_id)
        .order_by(ReferenceChangeRow.seq)
    )
    return [
        ChangeRow(
            dataset=cast("DatasetId", r.dataset),
            key=cast("JsonDict", r.natural_key),
            before=_state_from(r.before),
            after=_state_from(r.after),
        )
        for r in records
    ]


def _state_from(stored: object) -> RowState | None:
    if stored is None:
        return None
    state = cast("JsonDict", stored)
    return RowState(row=cast("JsonDict", state["row"]), owner=cast("str | None", state["owner"]))


def _state_json(state: RowState | None) -> JsonDict | None:
    return None if state is None else {"row": state.row, "owner": state.owner}


def _lock_live(
    session: Session, keys: Sequence[tuple[DatasetId, JsonDict]]
) -> dict[tuple[DatasetId, str], RowState]:
    """Lock the live rows in ``(dataset, key id)`` order and return their states."""
    by_dataset: dict[DatasetId, list[JsonDict]] = {}
    for dataset, key in keys:
        by_dataset.setdefault(dataset, []).append(key)
    return {
        (dataset, kid): state
        for dataset in sorted(by_dataset)
        for kid, state in REGISTRY[dataset].state(session, by_dataset[dataset], lock=True).items()
    }


# ---------------------------------------------------------------------------
# The transaction publish and rollback share.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Request:
    kind: Literal["publish", "rollback"]
    request_id: uuid.UUID
    sha256: str
    reason: str
    admin_id: uuid.UUID
    reverts_id: uuid.UUID | None = None


def plain_reason(reason: str | None) -> str:
    """The admin's reason, stripped; 422 for text Postgres cannot store."""
    given = (reason or "").strip()
    # Postgres text holds neither NUL nor an unpaired surrogate.
    if any(c == "\x00" or "\ud800" <= c <= "\udfff" for c in given):
        raise invalid([Issue(None, "reason", "Use plain text.")])
    return given


def _request(
    kind: Literal["publish", "rollback"],
    request_id: uuid.UUID,
    reason: str | None,
    admin_id: uuid.UUID,
    facts: JsonDict,
    *,
    reverts_id: uuid.UUID | None = None,
) -> _Request:
    given = plain_reason(reason)
    body: JsonDict = {"kind": kind, "reason": given, "adminId": str(admin_id), **facts}
    digest = hashlib.sha256(canonical_json(body)).hexdigest()
    return _Request(kind, request_id, digest, given, admin_id, reverts_id)


def _run(
    sm: sessionmaker[Session],
    request: _Request,
    work: Callable[[Session], ChangesetView],
    *,
    prepare: Callable[[Session], None] | None = None,
    request_deadline: Deadline | None = None,
) -> ChangesetView:
    """One transaction: lock, replay an answered request, or do ``work``.

    ``prepare`` runs before the exclusive lock, for slow checks (object
    storage) that must not hold every other reference writer. A
    ``request_deadline`` makes it production's transaction.
    """
    with _transaction(sm, request=request_deadline) as session:
        if prepare is not None:
            # A replay needs no checks; changesets are append-only, so a
            # committed answer seen here is still the answer under the lock.
            answered = _answered(session, request)
            if answered is not None:
                return answered
            prepare(session)
        lock_reference(session, shared=False)
        answered = _answered(session, request)
        return answered if answered is not None else work(session)


def _request_deadline() -> Deadline:
    """When a production rollback must have answered, as a release commit must."""
    return Deadline.after(limits.RELEASE_REQUEST_SECONDS - limits.RELEASE_ANSWER_MARGIN_SECONDS)


@contextmanager
def _transaction(sm: sessionmaker[Session], *, request: Deadline | None) -> Iterator[Session]:
    """A READ COMMITTED transaction that commits when the block ends.

    With ``request`` (production) it waits as a release does: the release lock
    timeout, an idle limit, and one time budget, what the request has left up
    to the commit budget, which Postgres enforces: past it the transaction
    rolls back with 503 ``busy_retry``. Storage is looked up before it opens.
    """
    busy, status = (_BUSY, 409) if request is None else (_BUSY_PRODUCTION, 503)
    if request is not None and request.left() < limits.RELEASE_MIN_COMMIT_SECONDS:
        raise AdminError("busy_retry", 503)
    try:
        with sm.begin() as session:
            session.execute(sa.text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            if request is not None:
                seconds = min(limits.RELEASE_COMMIT_SECONDS, request.left())
                budget_ms = max(1, int(seconds * 1000))
                session.execute(sa.text(f"SET LOCAL transaction_timeout = '{budget_ms}ms'"))
                session.execute(
                    sa.text(f"SET LOCAL lock_timeout = '{limits.RELEASE_LOCK_TIMEOUT_SECONDS:g}s'")
                )
                session.execute(sa.text("SET LOCAL idle_in_transaction_session_timeout = '60s'"))
            else:
                session.execute(sa.text(f"SET LOCAL lock_timeout = {int(LOCK_TIMEOUT_MS)}"))
            yield session
    except ReferenceConflict as exc:
        rows = cast("list[object]", exc.rows)
        raise AdminError(exc.code, rows=rows, reason=exc.reason) from exc
    except ReferenceInvalid as exc:
        raise invalid([Issue(None, exc.field, exc.message)]) from exc
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        if state in busy:
            raise AdminError("busy_retry", status) from exc
        # A unique violation cannot reach here: row writes map theirs to
        # ``rows_changed`` with the row named, and the exclusive reference lock
        # serializes every changeset insert behind the request-id check.
        raise


def _answered(session: Session, request: _Request) -> ChangesetView | None:
    """The changeset this request already produced, if any."""
    found = session.execute(
        sa.select(ReferenceChangeset.id, ReferenceChangeset.request_sha256).where(
            ReferenceChangeset.request_id == request.request_id
        )
    ).first()
    if found is None:
        return None
    if found.request_sha256 != request.sha256:
        raise AdminError("request_reused")
    return get_changeset(session, found.id)


def _insert_changeset(
    session: Session,
    request: _Request,
    planned: Sequence[ChangeRow],
    reason: str,
    *,
    kept: list[JsonDict] | None = None,
) -> uuid.UUID:
    """Insert the changeset; its summary is fixed here because it is append-only."""
    changeset_id = session.execute(
        sa.insert(ReferenceChangeset)
        .values(
            kind=request.kind,
            datasets=sorted({row.dataset for row in planned}),
            summary=_summary(planned),
            reason=reason,
            request_id=request.request_id,
            request_sha256=request.sha256,
            created_by=request.admin_id,
            reverts_id=request.reverts_id,
            kept=kept,
        )
        .returning(ReferenceChangeset.id)
    ).scalar_one()
    _checkpoint("changeset")
    return changeset_id


def _summary(rows: Sequence[ChangeRow]) -> dict[str, Counts]:
    summary: dict[str, Counts] = {}
    for row in rows:
        counts = summary.setdefault(row.dataset, {"added": 0, "changed": 0, "removed": 0})
        if row.before is None:
            counts["added"] += 1
        elif row.after is None:
            counts["removed"] += 1
        else:
            counts["changed"] += 1
    return summary


def _reason(request: _Request, planned: Sequence[ChangeRow]) -> str:
    if request.reason:
        return request.reason
    datasets: set[DatasetId] = {r.dataset for r in planned}
    labels = ", ".join(REGISTRY[dataset].label.lower() for dataset in sorted(datasets))
    count = len(planned)
    return f"{_KIND_TEXT[request.kind]} {count} {'row' if count == 1 else 'rows'} of {labels}."


def _record(session: Session, changeset_id: uuid.UUID, done: Sequence[ChangeRow]) -> None:
    session.execute(
        sa.insert(ReferenceChangeRow),
        [
            {
                "changeset_id": changeset_id,
                "seq": seq,
                "dataset": row.dataset,
                "key_id": key_id(row.key),
                "natural_key": row.key,
                "before": _state_json(row.before),
                "after": _state_json(row.after),
            }
            for seq, row in enumerate(done, start=1)
        ],
    )
    _checkpoint("change_rows")


def _finish(
    session: Session,
    request: _Request,
    changeset_id: uuid.UUID,
    reason: str,
    done: Sequence[ChangeRow],
    extra: JsonDict | None = None,
) -> ChangesetView:
    """Write the one audit row (keys and hashes only) and read the result back."""
    facts: JsonDict = {
        **(extra or {}),
        "requestId": str(request.request_id),
        "revertsId": None if request.reverts_id is None else str(request.reverts_id),
        "rows": [
            {
                "dataset": row.dataset,
                "key": row.key,
                "keyId": key_id(row.key),
                "beforeSha256": state_hash(row.before),
                "afterSha256": state_hash(row.after),
            }
            for row in done
        ],
    }
    write_audit(
        session,
        action=f"reference.{request.kind}",
        target_kind="reference_changeset",
        target_id=changeset_id,
        admin_id=request.admin_id,
        reason=reason,
        facts=facts,
    )
    _checkpoint("audit")
    view = get_changeset(session, changeset_id)
    assert view is not None  # noqa: S101 -- inserted above
    return view


# ---------------------------------------------------------------------------
# Publish.
# ---------------------------------------------------------------------------


def publish(
    sm: sessionmaker[Session],
    *,
    request_id: uuid.UUID,
    drafts: Sequence[DraftRef],
    reason: str | None,
    admin_id: uuid.UUID,
) -> ChangesetView:
    """Apply the drafts in one changeset, or refuse and write nothing."""
    if not drafts or len(drafts) > PUBLISH_MAX_DRAFTS:
        raise invalid([Issue(None, "drafts", f"Publish 1 to {PUBLISH_MAX_DRAFTS} drafts.")])
    if len({ref.id for ref in drafts}) != len(drafts):
        raise invalid([Issue(None, "drafts", "Each draft may be listed once.")])
    ordered = sorted(drafts, key=lambda ref: str(ref.id))
    request = _request(
        "publish",
        request_id,
        reason,
        admin_id,
        {"drafts": [{"id": str(ref.id), "revision": ref.revision} for ref in ordered]},
    )
    return _run(
        sm,
        request,
        lambda session: _publish(session, request, ordered),
        prepare=lambda session: _preflight(session, ordered),
    )


def _preflight(session: Session, refs: Sequence[DraftRef]) -> None:
    """Run each dataset's slow checks on the drafts as they stand, unlocked.

    A draft edited before the lock is taken fails its revision check anyway.
    """
    drafts = [
        DraftView.from_record(draft)
        for draft in session.scalars(
            sa.select(ReferenceDraft).where(ReferenceDraft.id.in_([ref.id for ref in refs]))
        )
    ]
    for dataset, changes in _changes(drafts).items():
        REGISTRY[dataset].preflight(session, changes)


def _publish(session: Session, request: _Request, refs: Sequence[DraftRef]) -> ChangesetView:
    drafts = _lock_drafts(session, refs)
    live = _lock_live(session, [(d.dataset, d.key) for d in drafts])
    _refuse_blocked(session, drafts, live)
    changes = _changes(drafts)
    planned = [
        ChangeRow(
            dataset=d.dataset,
            key=d.key,
            before=live.get((d.dataset, d.key_id)),
            after=None if d.payload is None else RowState(row=d.payload, owner=None),
        )
        for d in drafts
    ]
    reason = _reason(request, planned)
    changeset_id = _insert_changeset(session, request, planned, reason)
    done: list[ChangeRow] = []
    for dataset in sorted(changes, key=_dataset_rank):
        done += REGISTRY[dataset].apply(session, changes[dataset], owner=str(changeset_id))
    _checkpoint("apply")
    _record(session, changeset_id, done)
    session.execute(
        sa.update(ReferenceDraft)
        .where(ReferenceDraft.id.in_([d.id for d in drafts]))
        .values(status="published", changeset_id=changeset_id)
    )
    _checkpoint("drafts")
    return _finish(session, request, changeset_id, reason, done)


def _lock_drafts(session: Session, refs: Sequence[DraftRef]) -> list[DraftView]:
    """Lock the drafts in id order; every one must be pending at its revision."""
    found = {
        draft.id: DraftView.from_record(draft)
        for draft in session.scalars(
            sa.select(ReferenceDraft)
            .where(ReferenceDraft.id.in_([ref.id for ref in refs]))
            .order_by(ReferenceDraft.id)
            .with_for_update()
        )
    }
    changed: list[JsonDict] = []
    for ref in refs:
        draft = found.get(ref.id)
        if draft is None:
            changed.append({"id": str(ref.id), "revision": None, "status": None})
        elif draft.status != "pending" or draft.revision != ref.revision:
            changed.append({"id": str(ref.id), "revision": draft.revision, "status": draft.status})
    if changed:
        raise AdminError("draft_changed", drafts=changed)
    return [found[ref.id] for ref in refs]


def _dataset_rank(dataset: DatasetId) -> tuple[bool, str]:
    """Other datasets reference subjects, so publish writes the catalogue first."""
    return (dataset != "catalogue", dataset)


def draft_ids_in_publish_order(
    session: Session, drafts: Sequence[tuple[uuid.UUID, Change]]
) -> list[uuid.UUID]:
    """Use publish's dependency ordering before the review list is paged."""
    by_dataset: dict[DatasetId, list[Change]] = {}
    draft_ids: dict[int, uuid.UUID] = {}
    for draft_id, change in drafts:
        by_dataset.setdefault(change.dataset, []).append(change)
        draft_ids[id(change)] = draft_id
    return [
        draft_ids[id(change)]
        for dataset in sorted(by_dataset, key=_dataset_rank)
        for change in REGISTRY[dataset].order(session, by_dataset[dataset])
    ]


def _changes(drafts: Sequence[DraftView]) -> dict[DatasetId, list[Change]]:
    changes: dict[DatasetId, list[Change]] = {}
    for d in drafts:
        changes.setdefault(d.dataset, []).append(Change(d.dataset, d.key, d.op, d.payload))
    return changes


def _refuse_blocked(
    session: Session,
    drafts: Sequence[DraftView],
    live: dict[tuple[DatasetId, str], RowState],
) -> None:
    """Collect every stale, protected and invalid draft; refuse if there is one."""
    stale: list[JsonDict] = []
    protected: list[JsonDict] = []
    for d in drafts:
        state = live.get((d.dataset, d.key_id))
        facts: JsonDict = {
            "draftId": str(d.id),
            "dataset": d.dataset,
            "key": d.key,
            "keyId": d.key_id,
        }
        if state_hash(state) != d.base_sha256:
            stale.append({**facts, "baseSha256": d.base_sha256, "currentSha256": state_hash(state)})
        reason = None if state is None else REGISTRY[d.dataset].protected(state)
        if reason is not None:
            protected.append({**facts, "reason": reason})

    issues: list[JsonDict] = []
    changes = _changes(drafts)
    every = [change for group in changes.values() for change in group]
    for dataset, group in changes.items():
        of_dataset = [d for d in drafts if d.dataset == dataset]
        context = [change for change in every if change.dataset != dataset]
        for issue in REGISTRY[dataset].validate(session, group, context=context):
            if issue.level == "error":
                draft = None if issue.row is None else of_dataset[issue.row]
                issues.append(
                    {
                        "draftId": None if draft is None else str(draft.id),
                        "dataset": dataset,
                        "field": issue.field,
                        "message": issue.message,
                        "level": issue.level,
                    }
                )
    if not (stale or protected or issues):
        return
    if stale:
        raise AdminError("stale_drafts", rows=stale, protected=protected, issues=issues)
    if protected:
        raise AdminError(
            "protected_row",
            reason=protected[0]["reason"],
            rows=protected,
            protected=protected,
            issues=issues,
        )
    raise AdminError("invalid", 422, issues=issues)


# ---------------------------------------------------------------------------
# Rollback.
# ---------------------------------------------------------------------------


def rollback(
    sm: sessionmaker[Session],
    *,
    changeset_id: uuid.UUID,
    request_id: uuid.UUID,
    reason: str | None,
    admin_id: uuid.UUID,
    preview_sha256: str | None = None,
    keep_blocked: bool = False,
) -> ChangesetView:
    """Restore every row the changeset wrote, or refuse and write nothing (D18).

    Without ``preview_sha256`` this is staging's rollback (phase 2). With it,
    the production rollback of :func:`preview_rollback`'s answer: a different
    answer now is 409 ``preview_stale``; any blocked row is 409
    ``rollback_blocked`` unless ``keep_blocked``, which undoes the other rows
    and records the blocked ones in ``kept`` (R13). Production always needs
    the preview. Restore is the rollback of a rollback.
    """
    if preview_sha256 is None:
        if keep_blocked or os.environ.get("K_SERVICE") == PRODUCTION_SERVICE:
            raise invalid([Issue(None, "previewSha256", "Preview the rollback first.")])
        request = _request(
            "rollback",
            request_id,
            reason,
            admin_id,
            {"changesetId": str(changeset_id)},
            reverts_id=changeset_id,
        )
        replayed = _replayed(sm, request)
        if replayed is not None:
            return replayed
        missing = _missing_objects(sm, changeset_id, None)
        return _run(sm, request, lambda session: _rollback(session, request, changeset_id, missing))
    request = _request(
        "rollback",
        request_id,
        reason,
        admin_id,
        {
            "changesetId": str(changeset_id),
            "previewSha256": preview_sha256,
            "keepBlocked": keep_blocked,
        },
        reverts_id=changeset_id,
    )
    deadline = _request_deadline()
    replayed = _replayed(sm, request)
    if replayed is not None:  # a replay asks storage nothing
        return replayed
    gone = _missing_objects(sm, changeset_id, deadline)

    def work(session: Session) -> ChangesetView:
        return _rollback_kept(session, request, changeset_id, gone, preview_sha256, keep_blocked)

    return _run(sm, request, work, request_deadline=deadline)


class _Discard(Exception):
    """Ends the preview's transaction with a rollback."""


def preview_rollback(sm: sessionmaker[Session], *, changeset_id: uuid.UUID) -> RollbackPreview:
    """Run the production rollback in a transaction that always rolls back.

    The same code as :func:`rollback`, under the same lock: the rows it would
    undo, every blocked row and why, and the hash the rollback must name.
    """
    found: list[RollbackPreview] = []
    deadline = _request_deadline()
    gone = _missing_objects(sm, changeset_id, deadline)
    try:
        with _transaction(sm, request=deadline) as session:
            lock_reference(session, shared=False)
            undo = _undo(session, changeset_id, gone)
            found.append(RollbackPreview(undo.sha256, len(undo.done), undo.blocked))
            raise _Discard
    except _Discard:
        pass
    return found[0]


def changeset_status(session: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Status]:
    """Each changeset's status and the newest link of its revert chain (R14).

    ``rolled_back`` when that link is a rollback of it (an odd number of
    rollbacks); otherwise ``superseded`` when a later release stands, else ``live``.
    """
    if not ids:
        return {}
    records = session.execute(
        sa.select(
            ReferenceChangeset.id,
            ReferenceChangeset.position,
            ReferenceChangeset.kind,
            ReferenceChangeset.reverts_id,
        ).where(
            sa.or_(
                ReferenceChangeset.id.in_(ids),
                ReferenceChangeset.kind == "release",
                ReferenceChangeset.reverts_id.is_not(None),
            )
        )
    ).all()
    revert_of = {r.reverts_id: r.id for r in records if r.reverts_id is not None}

    def chain(changeset: uuid.UUID) -> tuple[uuid.UUID, bool]:
        newest, undone = changeset, False
        while newest in revert_of:
            newest, undone = revert_of[newest], not undone
        return newest, undone

    standing = [r.position for r in records if r.kind == "release" and not chain(r.id)[1]]
    found: dict[uuid.UUID, Status] = {}
    for record in records:
        if record.id not in ids:
            continue
        newest, undone = chain(record.id)
        if undone:
            status: Literal["live", "rolled_back", "superseded"] = "rolled_back"
        elif any(position > record.position for position in standing):
            status = "superseded"
        else:
            status = "live"
        found[record.id] = Status(status, newest)
    return found


def rollback_blockers(session: Session, rows: Sequence[ChangeRow]) -> list[Blocker]:
    """Every row that no longer equals the changeset's ``after`` (D18), all of them.

    Locks the live rows. This is the whole check: R13's later exception relaxes
    it by deciding what to do with the list.
    """
    return _blockers(session, rows, set())[0]


def _blockers(
    session: Session, rows: Sequence[ChangeRow], gone: set[str]
) -> tuple[list[Blocker], dict[tuple[DatasetId, str], RowState]]:
    """The blocked rows and the locked live states; ``gone`` are missing objects."""
    live = _lock_live(session, [(row.dataset, row.key) for row in rows])
    blocked: list[Blocker] = []
    for row in rows:
        state = live.get((row.dataset, key_id(row.key)))
        protected = None if state is None else REGISTRY[row.dataset].protected(state)
        if protected is not None:
            blocked.append(Blocker(row.dataset, row.key, protected))
        elif state_hash(state) != state_hash(row.after):
            blocked.append(Blocker(row.dataset, row.key, "changed"))
        elif _object_gone(row, gone):
            blocked.append(Blocker(row.dataset, row.key, OBJECT_MISSING))
    return blocked, live


def _object_gone(row: ChangeRow, gone: set[str]) -> bool:
    return (
        row.dataset == "corpus_files"
        and row.before is not None
        and str(row.before.row.get("sha256")) in gone
    )


def _replayed(sm: sessionmaker[Session], request: _Request) -> ChangesetView | None:
    """The changeset this request already produced (read before any storage call)."""
    with sm() as session:
        return _answered(session, request)


def _missing_objects(
    sm: sessionmaker[Session], changeset_id: uuid.UUID, deadline: Deadline | None
) -> set[str]:
    """Objects the corpus rows a rollback puts back need but storage lacks.

    Called before the transaction opens: no storage call runs inside it, so
    slow storage never holds a lock or idles a transaction. The change rows
    are append-only, so what is read here still holds under the lock.
    """
    with sm() as session:
        wanted = [
            row.before.row
            for row in change_rows(session, changeset_id)
            if row.dataset == "corpus_files" and row.before is not None
        ]
    if not wanted:
        return set()
    dataset = REGISTRY["corpus_files"]
    assert isinstance(dataset, CorpusFilesDataset)  # noqa: S101 -- registry contract
    try:
        return dataset.missing_objects(wanted, deadline=deadline)
    except ExternalServiceError as exc:
        raise AdminError("busy_retry", 503) from exc


def _target(session: Session, target_id: uuid.UUID) -> ChangesetView:
    target = get_changeset(session, target_id)
    if target is None:
        raise AdminError("not_found", 404)
    if target.rolled_back_by is not None:
        raise AdminError("already_rolled_back", by=str(target.rolled_back_by))
    return target


def _rollback(
    session: Session, request: _Request, target_id: uuid.UUID, gone: set[str]
) -> ChangesetView:
    _target(session, target_id)
    rows = change_rows(session, target_id)
    if blocked := _blockers(session, rows, gone)[0]:
        raise AdminError("rows_changed", rows=[b.as_dict() for b in blocked])
    planned = [ChangeRow(r.dataset, r.key, before=r.after, after=r.before) for r in rows]
    _refuse_invalid_restore(session, planned)
    reason = _reason(request, planned)
    changeset_id = _insert_changeset(session, request, planned, reason)
    done, in_use = _restore(session, rows)
    if in_use:
        raise AdminError("has_dependents", rows=[b.as_dict() for b in in_use])
    _checkpoint("apply")
    _record(session, changeset_id, done)
    return _finish(session, request, changeset_id, reason, done)


@dataclass(frozen=True)
class _Undo:
    done: list[ChangeRow]
    blocked: tuple[Blocker, ...]
    sha256: str


def _undo(session: Session, target_id: uuid.UUID, gone: set[str]) -> _Undo:
    """Undo every row no blocker holds; name every blocked row (under the lock).

    The caller commits it (a rollback) or discards it (the preview).
    """
    target = _target(session, target_id)
    rows = change_rows(session, target_id)
    blocked, live = _blockers(session, rows, gone)
    blocked = _name_releases(session, blocked, target.position)
    while True:  # each pass holds more rows, so it ends
        held = {_ref(b) for b in blocked}
        undoable = [r for r in rows if _ref(r) not in held]
        more = {
            _ref(b): b
            for b in _hold_in_use(session, undoable) + _hold_totals(session, rows, undoable, live)
        }
        if not more:
            break
        blocked += more.values()
    places = [i for i, r in enumerate(rows) if _ref(r) not in held]
    _refuse_invalid_restore(
        session,
        [ChangeRow(r.dataset, r.key, before=r.after, after=r.before) for r in undoable],
        places=places,
    )
    done, in_use = _restore(session, undoable)
    blocked += [Blocker(b.dataset, b.key, IN_USE, message=b.reason) for b in in_use]
    blocked.sort(key=lambda b: (b.dataset, key_id(b.key)))
    body: JsonDict = {
        "changesetId": str(target_id),
        "rows": [
            {
                "dataset": r.dataset,
                "keyId": key_id(r.key),
                "live": state_hash(live.get((r.dataset, key_id(r.key)))),
                "target": state_hash(r.before),
            }
            for r in rows
        ],
        "blocked": [b.as_dict() for b in blocked],
    }
    sha = hashlib.sha256(canonical_json(body)).hexdigest()
    return _Undo(done, tuple(blocked), sha)


def _ref(row: ChangeRow | Blocker) -> tuple[DatasetId, str]:
    return row.dataset, key_id(row.key)


def _hold_in_use(session: Session, undoable: Sequence[ChangeRow]) -> list[Blocker]:
    """Rows the undo would delete that something staying still uses: blocked, not refused.

    Child topics the same undo deletes do not count. ``_restore`` still catches
    a dependent that appears between this look and the delete. The release
    diff's batched check answers it: a few queries, not two per row.
    """
    deleted = [
        DiffRow(row.dataset, row.key, "removed", None, None, None)
        for row in undoable
        if row.before is None
    ]
    return [
        Blocker(dataset, row.key, IN_USE, message=issue.message)
        for dataset, row, issue in _in_use(session, deleted, skip=set(), deadline=None)
        if row is not None
    ]


def _paper_of(fields: JsonDict) -> tuple[str, str, int]:
    """The syllabus paper a paper key or a scheme row names."""
    return (
        str(fields.get("board")),
        str(fields.get("subjectCode")),
        cast("int", fields.get("paperNumber")),
    )


def _hold_totals(
    session: Session,
    rows: Sequence[ChangeRow],
    undoable: Sequence[ChangeRow],
    live: Mapping[tuple[DatasetId, str], RowState],
) -> list[Blocker]:
    """Papers and schemes whose totals would disagree once the undo is done.

    Only a scheme's own write checks it against its paper's total, and a
    kept scheme is not written: so a paper is held when its restored total
    disagrees with a writable scheme that stays, and a restored scheme is held
    when it disagrees with a paper that stays because it is held.
    """
    papers = [r for r in rows if r.dataset == "catalogue" and r.key.get("kind") == "paper"]
    if not papers:
        return []
    schemes = REGISTRY["mark_schemes"]
    assert isinstance(schemes, MarkSchemesDataset)  # noqa: S101 -- registry contract
    going = {_ref(r) for r in undoable}
    staying = [
        state
        for state in schemes.paper_schemes(session, {_paper_of(r.key) for r in papers})
        if ("mark_schemes", key_id(schemes.key(state.row))) not in going
        and schemes.protected(state) is None
    ]
    held: list[Blocker] = []
    for paper in papers:
        if _ref(paper) in going:
            total = None if paper.before is None else paper.before.row.get("totalMarks")
            marks = {
                mark
                for state in staying
                if _paper_of(state.row) == _paper_of(paper.key)
                and isinstance(mark := state.row.get("maximumMark"), int)
            }
            if isinstance(total, int) and marks - {total}:
                shown = ", ".join(sorted(str(m) for m in marks - {total}))
                message = (
                    f"A mark scheme that stays says {shown} marks; the paper would total {total}."
                )
                held.append(Blocker(paper.dataset, paper.key, IN_USE, message=message))
            continue
        kept = live.get(_ref(paper))
        total = None if kept is None else kept.row.get("totalMarks")
        for row in undoable:
            restored = row.before
            if (
                row.dataset == "mark_schemes"
                and restored is not None
                and total is not None
                and _paper_of(restored.row) == _paper_of(paper.key)
                and schemes.protected(restored) is None
                and restored.row.get("maximumMark") != total
            ):
                message = f"Its paper stays at {total} marks."
                held.append(Blocker(row.dataset, row.key, IN_USE, message=message))
    return held


def _name_releases(session: Session, blocked: list[Blocker], after: int) -> list[Blocker]:
    """Name the newest later release that wrote each ``changed`` row."""
    changed = {(b.dataset, key_id(b.key)) for b in blocked if b.reason == "changed"}
    if not changed:
        return blocked
    found = session.execute(
        sa.text(
            "SELECT DISTINCT ON (r.dataset, r.key_id) r.dataset, r.key_id, c.release_no "
            "FROM reference_change_rows r "
            "JOIN reference_changesets c ON c.id = r.changeset_id "
            "WHERE c.kind = 'release' AND c.position > :after AND r.key_id = ANY(:keys) "
            "ORDER BY r.dataset, r.key_id, c.position DESC"
        ),
        {"after": after, "keys": sorted({kid for _, kid in changed})},
    )
    names = {(d, kid): no for d, kid, no in found if (d, kid) in changed}
    return [
        Blocker(b.dataset, b.key, b.reason, by_release=names.get((b.dataset, key_id(b.key))))
        if b.reason == "changed"
        else b
        for b in blocked
    ]


def _rollback_kept(
    session: Session,
    request: _Request,
    target_id: uuid.UUID,
    gone: set[str],
    preview_sha256: str,
    keep_blocked: bool,
) -> ChangesetView:
    undo = _undo(session, target_id, gone)
    if undo.sha256 != preview_sha256:
        raise AdminError("preview_stale")
    if undo.blocked and not (keep_blocked and undo.done):
        raise AdminError("rollback_blocked", rows=[b.as_dict() for b in undo.blocked])
    _checkpoint("apply")
    kept = [b.as_dict() for b in undo.blocked] or None
    reason = _reason(request, undo.done)
    changeset_id = _insert_changeset(session, request, undo.done, reason, kept=kept)
    _record(session, changeset_id, undo.done)
    extra: JsonDict = {
        "previewSha256": preview_sha256,
        "keepBlocked": keep_blocked,
        "kept": cast("list[JsonValue]", kept),
    }
    return _finish(session, request, changeset_id, reason, undo.done, extra)


def _refuse_invalid_restore(
    session: Session, planned: Sequence[ChangeRow], *, places: Sequence[int] | None = None
) -> None:
    """Refuse a rollback that would leave the data inconsistent as a whole.

    Each restored row was live once, but rows changed since by other
    changesets may no longer fit it (a topic put back under a topic that now
    sits beneath it). The live rows not restored are the context. ``places``:
    each planned row's place in the changeset, when only some are restored.
    """
    where = list(range(len(planned))) if places is None else list(places)
    changes = [
        Change(
            dataset=row.dataset,
            key=row.key,
            op="delete" if row.after is None else "upsert",
            payload=None if row.after is None else row.after.row,
        )
        for row in planned
    ]
    issues: list[Issue] = []
    datasets: set[DatasetId] = {change.dataset for change in changes}
    for dataset in sorted(datasets):
        at = [i for i, change in enumerate(changes) if change.dataset == dataset]
        group = [changes[i] for i in at]
        context = [change for change in changes if change.dataset != dataset]
        found = REGISTRY[dataset].validate(session, group, context=context, restoring=True)
        issues += [  # ``row`` is the change row's place in the changeset
            Issue(None if f.row is None else where[at[f.row]], f.field, f.message, f.level)
            for f in found
            if f.level == "error"
        ]
    if issues:
        raise invalid(issues)


def _restore(session: Session, rows: Sequence[ChangeRow]) -> tuple[list[ChangeRow], list[Blocker]]:
    """Undo the writes newest first; collect every row something still depends on.

    Taking a row out again may fail on what came to depend on it. Each such
    write runs in a savepoint so the rest are still tried and all are named;
    the other writes go to their dataset in runs, read back once per run.
    """
    done: list[ChangeRow] = []
    in_use: list[Blocker] = []
    run: list[ChangeRow] = []  # newest first

    def flush() -> None:
        if run:
            done.extend(REGISTRY[run[0].dataset].restore(session, list(reversed(run))))
            run.clear()

    for row in reversed(rows):
        ds = REGISTRY[row.dataset]
        if row.before is not None or not ds.can_have_dependents(session, row.key):
            if run and run[0].dataset != row.dataset:
                flush()
            run.append(row)
            continue
        flush()
        try:
            with session.begin_nested():
                done += ds.restore(session, [row])
        except ReferenceConflict as exc:
            if exc.code != "has_dependents":
                raise
            in_use.append(Blocker(row.dataset, row.key, exc.reason or "in_use"))
    flush()
    return done, in_use
