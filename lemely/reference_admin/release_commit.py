"""Commit a previewed release in production (releases, Task 7; plan R4-R7, R9, R11, R12, R24).

A commit call checks the caller's transfer, diffs it once without locks and
refuses a preview that no longer matches before anything else happens. Files
still staged are then promoted to the corpus bucket for at most
:data:`limits.RELEASE_PROMOTE_SECONDS`, and the call answers :class:`Promoting`
(202); only a call with nothing left to promote writes. That write is one READ
COMMITTED transaction: the reference lock taken exclusively before the
changeset is inserted (so ``position`` follows lock order), the transfer row
locked and checked again, the rows locked and diffed again with the objects
looked up before the locks, and the preview hash compared once more. Any
refusal writes nothing. A retry of an answered commit (same transfer, same
preview) returns the release it made, also when that commit lands while the
retry is still checking.

The whole call answers within :data:`limits.RELEASE_REQUEST_SECONDS`: one
deadline, taken when it starts, bounds the checks, the storage lookups and
the promotion, and the transaction gets at most what is left of it (Postgres
ends a transaction still running then, so the exclusive lock is never held
past it).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from lemely.db.models.reference_admin import ReferenceChangeset
from lemely.db.models.reference_release import ReleaseChunk, ReleaseFile, ReleaseTransfer
from lemely.reference_admin import changesets, limits
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.changesets import ChangesetView, get_changeset, plain_reason
from lemely.reference_admin.datasets.corpus_files import released, stat_objects
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.drafts import state_hash, write_audit
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.guards import lock_reference
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.release_diff import (
    WRITTEN,
    compute_diff,
    next_release_no,
    preview_sha256,
    verdict,
)
from lemely.reference_admin.release_files import promote_files
from lemely.reference_admin.release_transfer import _own, _require_production, load_rows
from lemely.reference_admin.types import (
    Change,
    ChangeRow,
    Issue,
    ReferenceConflict,
    ReferenceInvalid,
)
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Mapping, Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.storage import CorpusStore, ObjectStat
    from lemely.reference_admin.release_diff import Accept, DiffRow, ReleaseDiff
    from lemely.reference_admin.types import DatasetId, JsonDict
    from lemely.runtime.config import Settings

__all__ = ["Promoting", "commit_release"]

#: Lock timeout, deadlock, serialization failure, statement or transaction timeout:
#: nothing was written.
_BUSY: Final = frozenset({"55P03", "40P01", "40001", "57014", "25P04"})
_CORPUS: Final = "corpus_files"
#: Rows whose corpus object must be in the bucket when the release commits.
_STORED: Final = frozenset({"added", "changed", "drift", "adopted"})


@dataclass(frozen=True)
class Promoting:
    """202: files were promoted or remain; send the same commit again."""

    remaining: int


def _busy() -> AdminError:
    return AdminError("busy_retry", 503)


def _answered(
    session: Session, transfer: ReleaseTransfer, preview: str, *, expired: bool
) -> ChangesetView | None:
    """The release an answered commit made, or ``None`` while the transfer is open."""
    if transfer.status == "committed" and transfer.changeset_id is not None:
        source = session.scalar(
            sa.select(ReferenceChangeset.source).where(
                ReferenceChangeset.id == transfer.changeset_id
            )
        )
        if source is not None and source.get("previewSha256") == preview:
            return get_changeset(session, transfer.changeset_id)
        raise AdminError("transfer_closed")
    if transfer.status != "open":
        raise AdminError("transfer_closed")
    if expired:
        raise AdminError("bundle_expired")
    return None


def _refuse(
    session: Session,
    diff: ReleaseDiff,
    transfer: ReleaseTransfer,
    *,
    preview: str,
    accept: Accept,
) -> int:
    """Refuse a stale preview or an uncommittable release; the release number otherwise."""
    next_no = next_release_no(session)
    current = preview_sha256(
        manifest_sha256=transfer.manifest_sha256, next_no=next_no, diff=diff, accept=accept
    )
    if current != preview:
        raise AdminError("preview_stale")
    judged = verdict(diff, accept)
    errors = [check for check in judged.checks if check.level == "error"]
    codes = {check.code for check in errors}
    if "drift" in codes:
        raise AdminError("drift_unaccepted")
    if "removals" in codes:
        raise AdminError("removals_unaccepted")
    if errors:
        raise invalid([Issue(None, check.code, check.message) for check in errors])
    if not judged.committable:
        raise invalid([Issue(None, "release", "This release changes nothing.")])
    return next_no


def _lookup(
    store: CorpusStore, sha256s: Sequence[str], deadline: Deadline
) -> dict[str, ObjectStat | None]:
    """Look objects up before any lock; a storage failure or the deadline is 503 ``busy_retry``."""
    try:
        return stat_objects(store, sha256s, deadline=deadline)
    except ExternalServiceError:
        raise _busy() from None


def _objects(
    store: CorpusStore, diff: ReleaseDiff, deadline: Deadline
) -> Mapping[str, ObjectStat | None]:
    """Look up every object the release's corpus rows need; 409 ``files_unstaged`` if one is gone.

    Runs before the transaction: no storage call is made under its locks.
    """
    sizes = {
        cast("str", row.target["sha256"]): row.target.get("bytes")
        for row in diff.rows
        if row.dataset == _CORPUS and row.category in _STORED and row.target is not None
    }
    found = _lookup(store, sorted(sizes), deadline)
    gone = sorted(
        sha for sha, size in sizes.items() if (stat := found[sha]) is None or stat.size != size
    )
    if gone:
        raise AdminError("files_unstaged", files=gone)
    return found


def _staged_count(session: Session, transfer_id: uuid.UUID) -> int:
    return int(
        session.execute(
            sa.select(sa.func.count()).where(
                ReleaseFile.transfer_id == transfer_id, ReleaseFile.status == "staged"
            )
        ).scalar_one()
    )


def _reason(given: str, next_no: int, written: Sequence[DiffRow]) -> str:
    if given:
        return given
    datasets: set[DatasetId] = {row.dataset for row in written}
    labels = ", ".join(REGISTRY[dataset].label.lower() for dataset in sorted(datasets))
    count = len(written)
    return f"Released R-{next_no:04d}: {count} {'row' if count == 1 else 'rows'} of {labels}."


def _summary(written: Sequence[DiffRow]) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = {}
    for row in written:
        counts = summary.setdefault(
            row.dataset, {"added": 0, "changed": 0, "removed": 0, "adopted": 0}
        )
        counts["changed" if row.category == "drift" else row.category] += 1
    return summary


def _write(
    session: Session,
    *,
    transfer: ReleaseTransfer,
    diff: ReleaseDiff,
    next_no: int,
    preview: str,
    given: str,
    admin_id: uuid.UUID,
    budget: Callable[[], None],
) -> ChangesetView:
    written = [row for row in diff.rows if row.category in WRITTEN]
    changes: dict[DatasetId, list[Change]] = {}
    for row in written:
        change = (
            Change(row.dataset, row.key, "delete", None)
            if row.category == "removed"
            else Change(row.dataset, row.key, "upsert", row.target)
        )
        changes.setdefault(row.dataset, []).append(change)
    reason = _reason(given, next_no, written)
    manifest = cast("JsonDict", transfer.manifest)
    budget()
    changeset_id = session.execute(
        sa.insert(ReferenceChangeset)
        .values(
            kind="release",
            datasets=sorted(changes),
            summary=_summary(written),
            reason=reason,
            request_id=transfer.id,
            request_sha256=preview,
            created_by=admin_id,
            release_no=next_no,
            source={
                "manifestSha256": transfer.manifest_sha256,
                "bundleId": manifest["bundleId"],
                "referenceVersion": manifest["referenceVersion"],
                "previewSha256": preview,
            },
        )
        .returning(ReferenceChangeset.id)
    ).scalar_one()
    changesets._checkpoint("changeset")
    done: list[ChangeRow] = []
    with released(session):
        # Other datasets reference subjects, so the catalogue's rows are written first.
        # Alphabetical order already puts it first; the key says so on purpose.
        for dataset in sorted(changes, key=lambda name: (name != "catalogue", name)):
            budget()
            done += REGISTRY[dataset].apply(session, changes[dataset], owner=str(changeset_id))
    changesets._checkpoint("apply")
    budget()
    changesets._record(session, changeset_id, done)
    session.execute(
        sa.update(ReleaseTransfer)
        .where(ReleaseTransfer.id == transfer.id)
        .values(status="committed", changeset_id=changeset_id)
    )
    session.execute(sa.delete(ReleaseChunk).where(ReleaseChunk.transfer_id == transfer.id))
    changesets._checkpoint("transfer")
    counts: dict[str, JsonValue] = {
        c: 0 for c in ("added", "changed", "removed", "adopted", "drift")
    }
    for row in written:
        counts[row.category] = cast("int", counts[row.category]) + 1
    write_audit(
        session,
        action="reference.release",
        target_kind="reference_changeset",
        target_id=changeset_id,
        admin_id=admin_id,
        reason=reason,
        facts={
            "releaseNo": next_no,
            "transferId": str(transfer.id),
            "manifestSha256": transfer.manifest_sha256,
            "bundleId": manifest["bundleId"],
            "previewSha256": preview,
            "driftSha256": diff.drift_sha256,
            "removalsSha256": diff.removals_sha256,
            "counts": counts,
            "kept": sum(1 for row in diff.rows if row.category == "kept"),
            "drift": counts["drift"],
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
        },
    )
    changesets._checkpoint("audit")
    view = get_changeset(session, changeset_id)
    assert view is not None  # noqa: S101 -- inserted above
    return view


def _transaction(
    sm: sessionmaker[Session],
    *,
    transfer_id: uuid.UUID,
    preview: str,
    accept: Accept,
    given: str,
    admin_id: uuid.UUID,
    objects: Mapping[str, ObjectStat | None],
    request: Deadline,
) -> ChangesetView:
    if request.left() < limits.RELEASE_MIN_COMMIT_SECONDS:
        raise _busy()
    seconds = min(limits.RELEASE_COMMIT_SECONDS, request.left())
    deadline = Deadline.after(seconds)
    try:
        with sm.begin() as session:

            def budget() -> None:
                """Give the next statements what is left of the budget, or give up."""
                deadline.bound(session)

            session.execute(sa.text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            # Postgres ends the transaction (and its locks) at the budget, whatever runs.
            session.execute(
                sa.text(f"SET LOCAL transaction_timeout = '{max(1, int(seconds * 1000))}ms'")
            )
            session.execute(
                sa.text(f"SET LOCAL lock_timeout = '{limits.RELEASE_LOCK_TIMEOUT_SECONDS:g}s'")
            )
            session.execute(sa.text("SET LOCAL idle_in_transaction_session_timeout = '60s'"))
            budget()
            lock_reference(session, shared=False)
            transfer, expired = _own(session, transfer_id, admin_id, lock=True)
            answered = _answered(session, transfer, preview, expired=expired)
            if answered is not None:
                return answered
            rows = load_rows(session, transfer_id, deadline=deadline)
            diff = compute_diff(
                session,
                rows=rows,
                transfer_id=transfer_id,
                lock=True,
                objects=objects,
                deadline=deadline,
            )
            next_no = _refuse(session, diff, transfer, preview=preview, accept=accept)
            return _write(
                session,
                transfer=transfer,
                diff=diff,
                next_no=next_no,
                preview=preview,
                given=given,
                admin_id=admin_id,
                budget=budget,
            )
    except ReferenceConflict as exc:
        rows_named = cast("list[object]", exc.rows)
        raise AdminError(exc.code, rows=rows_named, reason=exc.reason) from exc
    except ReferenceInvalid as exc:
        raise invalid([Issue(None, exc.field, exc.message)]) from exc
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in _BUSY:
            raise _busy() from exc
        raise


def _landed(
    sm: sessionmaker[Session], transfer_id: uuid.UUID, admin_id: uuid.UUID, preview: str
) -> ChangesetView | None:
    """The release a commit of this very preview made meanwhile, read afresh; else ``None``."""
    with sm() as session:
        try:
            transfer, expired = _own(session, transfer_id, admin_id, lock=False)
            if transfer.status != "committed":
                return None
            return _answered(session, transfer, preview, expired=expired)
        except AdminError:
            return None


def _prepare(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    preview: str,
    accept: Accept,
    admin_id: uuid.UUID,
    deadline: Deadline,
) -> ChangesetView | Promoting | Mapping[str, ObjectStat | None]:
    """Everything before the transaction: a replay, 202, or the objects the commit needs."""
    try:
        return _prepared(
            sm,
            store,
            transfer_id=transfer_id,
            preview=preview,
            accept=accept,
            admin_id=admin_id,
            deadline=deadline,
        )
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) in _BUSY:
            raise _busy() from exc
        raise


def _prepared(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    preview: str,
    accept: Accept,
    admin_id: uuid.UUID,
    deadline: Deadline,
) -> ChangesetView | Promoting | Mapping[str, ObjectStat | None]:
    with sm() as session:
        # No statement of the unlocked checks may outlast the request either.
        deadline.bound(session)
        transfer, expired = _own(session, transfer_id, admin_id, lock=False)
        answered = _answered(session, transfer, preview, expired=expired)
        if answered is not None:
            return answered
        rows = load_rows(session, transfer_id, deadline=deadline)
        corpus = rows.get(_CORPUS, [])
        known = _lookup(store, [cast("str", row["sha256"]) for row in corpus], deadline)
        diff = compute_diff(
            session,
            rows=rows,
            transfer_id=transfer_id,
            lock=False,
            objects=known,
            deadline=deadline,
        )
        _refuse(session, diff, transfer, preview=preview, accept=accept)
        staged = _staged_count(session, transfer_id)
    if corpus:
        deadline.check()  # nothing left to promote with: busy, not 202
        seconds = min(limits.RELEASE_PROMOTE_SECONDS, deadline.left())
        remaining = promote_files(
            sm, store, transfer_id=transfer_id, deadline=time.monotonic() + seconds
        )
        if staged or remaining:
            return Promoting(remaining)
    return _objects(store, diff, deadline)


def commit_release(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    transfer_id: uuid.UUID,
    preview_sha256: str,
    accept: Accept,
    reason: str | None,
    admin_id: uuid.UUID,
    settings: Settings,
) -> ChangesetView | Promoting:
    """Commit the caller's previewed transfer as the next release, or promote its files first.

    409 ``release_in_production`` outside production (before any query); 404
    ``not_found`` for another admin's transfer; 409 ``transfer_closed``,
    ``bundle_expired``, ``preview_stale``, ``drift_unaccepted``,
    ``removals_unaccepted``, ``files_unstaged{files}``, ``object_conflict``;
    422 ``invalid`` for a failing check or reason; 503 ``busy_retry``.
    """
    _require_production(settings)
    deadline = Deadline.after(limits.RELEASE_REQUEST_SECONDS - limits.RELEASE_ANSWER_MARGIN_SECONDS)
    given = plain_reason(reason)
    try:
        prepared = _prepare(
            sm,
            store,
            transfer_id=transfer_id,
            preview=preview_sha256,
            accept=accept,
            admin_id=admin_id,
            deadline=deadline,
        )
    except AdminError:
        # A commit of this same preview may have landed while this call checked
        # (the release number moved, the files closed): that is this call's answer.
        landed = _landed(sm, transfer_id, admin_id, preview_sha256)
        if landed is None:
            raise
        return landed
    if isinstance(prepared, ChangesetView | Promoting):
        return prepared
    return _transaction(
        sm,
        transfer_id=transfer_id,
        preview=preview_sha256,
        accept=accept,
        given=given,
        admin_id=admin_id,
        objects=prepared,
        request=deadline,
    )
