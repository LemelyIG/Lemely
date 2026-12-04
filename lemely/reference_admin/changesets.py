"""Publish drafts and roll a changeset back.

This is the only path by which an admin edit reaches the tables students are
graded against. Each call is one READ COMMITTED transaction: it takes the
reference lock exclusively *before* inserting the changeset (so ``position``
follows lock order), re-checks everything under row locks, and collects every
reason to refuse before it writes anything. A changeset is append-only;
"rolled back by" is derived from ``reverts_id``.
"""

from __future__ import annotations

import hashlib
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
from lemely.reference_admin.canonical import canonical_json, key_id
from lemely.reference_admin.drafts import DraftView, state_hash, write_audit
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.guards import lock_reference
from lemely.reference_admin.limits import PUBLISH_MAX_DRAFTS
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import (
    Change,
    ChangeRow,
    Issue,
    JsonDict,
    ReferenceConflict,
    ReferenceInvalid,
    RowState,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.reference_admin.types import DatasetId

LOCK_TIMEOUT_MS = 5_000

#: Lock timeout, deadlock, serialization failure: nothing was written, try again.
_BUSY = frozenset({"55P03", "40P01", "40001"})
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
    kind: Literal["publish", "rollback"]
    datasets: list[DatasetId]
    summary: dict[str, Counts]
    reason: str
    request_id: uuid.UUID
    reverts_id: uuid.UUID | None
    rolled_back_by: uuid.UUID | None
    created_by: uuid.UUID | None
    created_at: datetime


@dataclass(frozen=True)
class Blocker:
    """One row a rollback cannot restore, and why."""

    dataset: DatasetId
    key: JsonDict
    reason: str

    def as_dict(self) -> JsonDict:
        return {
            "dataset": self.dataset,
            "key": self.key,
            "keyId": key_id(self.key),
            "reason": self.reason,
        }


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
        kind=cast("Literal['publish', 'rollback']", record.kind),
        datasets=cast("list[DatasetId]", list(record.datasets)),
        summary=cast("dict[str, Counts]", record.summary),
        reason=record.reason,
        request_id=record.request_id,
        reverts_id=record.reverts_id,
        rolled_back_by=rolled_back_by,
        created_by=record.created_by,
        created_at=record.created_at,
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


def _request(
    kind: Literal["publish", "rollback"],
    request_id: uuid.UUID,
    reason: str | None,
    admin_id: uuid.UUID,
    facts: JsonDict,
    *,
    reverts_id: uuid.UUID | None = None,
) -> _Request:
    given = (reason or "").strip()
    # Postgres text holds neither NUL nor an unpaired surrogate.
    if any(c == "\x00" or "\ud800" <= c <= "\udfff" for c in given):
        raise invalid([Issue(None, "reason", "Use plain text.")])
    body: JsonDict = {"kind": kind, "reason": given, "adminId": str(admin_id), **facts}
    digest = hashlib.sha256(canonical_json(body)).hexdigest()
    return _Request(kind, request_id, digest, given, admin_id, reverts_id)


def _run(
    sm: sessionmaker[Session],
    request: _Request,
    work: Callable[[Session], ChangesetView],
    *,
    prepare: Callable[[Session], None] | None = None,
) -> ChangesetView:
    """One transaction: lock, replay an answered request, or do ``work``.

    ``prepare`` runs before the exclusive lock, for slow checks (object
    storage) that must not hold every other reference writer.
    """
    try:
        with sm.begin() as session:
            session.execute(sa.text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            session.execute(sa.text(f"SET LOCAL lock_timeout = {int(LOCK_TIMEOUT_MS)}"))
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
    except ReferenceConflict as exc:
        rows = cast("list[object]", exc.rows)
        raise AdminError(exc.code, rows=rows, reason=exc.reason) from exc
    except ReferenceInvalid as exc:
        raise invalid([Issue(None, exc.field, exc.message)]) from exc
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        if state in _BUSY:
            raise AdminError("busy_retry") from exc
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
    session: Session, request: _Request, planned: Sequence[ChangeRow], reason: str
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
) -> ChangesetView:
    """Write the one audit row (keys and hashes only) and read the result back."""
    facts: JsonDict = {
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
    # Other datasets reference subjects, so the catalogue's rows are written first.
    for dataset in sorted(changes, key=lambda name: (name != "catalogue", name)):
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
) -> ChangesetView:
    """Restore every row the changeset wrote, or refuse and write nothing (D18)."""
    request = _request(
        "rollback",
        request_id,
        reason,
        admin_id,
        {"changesetId": str(changeset_id)},
        reverts_id=changeset_id,
    )
    return _run(sm, request, lambda session: _rollback(session, request, changeset_id))


def rollback_blockers(session: Session, rows: Sequence[ChangeRow]) -> list[Blocker]:
    """Every row that no longer equals the changeset's ``after`` (D18), all of them.

    Locks the live rows. This is the whole check: R13's later exception relaxes
    it by deciding what to do with the list.
    """
    live = _lock_live(session, [(row.dataset, row.key) for row in rows])
    blocked: list[Blocker] = []
    for row in rows:
        state = live.get((row.dataset, key_id(row.key)))
        protected = None if state is None else REGISTRY[row.dataset].protected(state)
        if protected is not None:
            blocked.append(Blocker(row.dataset, row.key, protected))
        elif state_hash(state) != state_hash(row.after):
            blocked.append(Blocker(row.dataset, row.key, "changed"))
    return blocked


def _rollback(session: Session, request: _Request, target_id: uuid.UUID) -> ChangesetView:
    target = get_changeset(session, target_id)
    if target is None:
        raise AdminError("not_found", 404)
    if target.rolled_back_by is not None:
        raise AdminError("already_rolled_back", by=str(target.rolled_back_by))
    rows = change_rows(session, target_id)
    if blocked := rollback_blockers(session, rows):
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


def _refuse_invalid_restore(session: Session, planned: Sequence[ChangeRow]) -> None:
    """Refuse a rollback that would leave the data inconsistent as a whole.

    Each restored row was live once, but rows changed since by other
    changesets may no longer fit it (a topic put back under a topic that now
    sits beneath it). The live rows not restored are the context.
    """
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
            Issue(None if f.row is None else at[f.row], f.field, f.message, f.level)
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
