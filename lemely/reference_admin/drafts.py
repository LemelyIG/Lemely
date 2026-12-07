"""Staged edits with optimistic revisions and immutable live bases."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from lemely.db.models.admin_audit import AdminAuditLog
from lemely.db.models.reference_admin import ReferenceDraft
from lemely.reference_admin.canonical import canonical_json, key_id, state_sha256
from lemely.reference_admin.datasets._table import TableDataset
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.limits import DRAFT_BODY_MAX_BYTES
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Change, Issue, JsonDict

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import Dataset, DatasetId, RowState

Op = Literal["upsert", "delete"]


@dataclass(frozen=True)
class DraftView:
    id: uuid.UUID
    dataset: DatasetId
    key: JsonDict
    key_id: str
    op: Op
    payload: JsonDict | None
    base_sha256: str | None
    revision: int
    origin: str
    status: str
    import_id: uuid.UUID | None
    upload_id: uuid.UUID | None
    changeset_id: uuid.UUID | None
    created_by: uuid.UUID | None
    created_at: datetime

    @classmethod
    def from_record(cls, draft: ReferenceDraft) -> DraftView:
        return cls(
            draft.id,
            cast("DatasetId", draft.dataset),
            cast("JsonDict", draft.natural_key),
            draft.key_id,
            cast("Op", draft.op),
            cast("JsonDict | None", draft.payload),
            draft.base_sha256,
            draft.revision,
            draft.origin,
            draft.status,
            draft.import_id,
            draft.upload_id,
            draft.changeset_id,
            draft.created_by,
            draft.created_at,
        )

    def as_dict(self) -> JsonDict:
        return {
            "id": str(self.id),
            "dataset": self.dataset,
            "key": self.key,
            "keyId": self.key_id,
            "op": self.op,
            "payload": self.payload,
            "baseSha256": self.base_sha256,
            "revision": self.revision,
            "origin": self.origin,
            "status": self.status,
            "importId": _id_text(self.import_id),
            "uploadId": _id_text(self.upload_id),
            "changesetId": _id_text(self.changeset_id),
            "createdBy": _id_text(self.created_by),
            "createdAt": self.created_at.isoformat(),
        }


def _id_text(value: uuid.UUID | None) -> str | None:
    return str(value) if value is not None else None


def state_hash(state: RowState | None) -> str | None:
    return state_sha256(state) if state is not None else None


def current_row(key: JsonDict, state: RowState | None) -> JsonDict | None:
    if state is None:
        return None
    return {
        "key": key,
        "keyId": key_id(key),
        "row": state.row,
        "owner": state.owner,
        "rowSha256": state_sha256(state),
    }


def write_audit(
    session: Session,
    *,
    action: str,
    target_kind: str,
    target_id: uuid.UUID,
    admin_id: uuid.UUID,
    reason: str,
    facts: JsonDict,
) -> None:
    session.execute(
        sa.insert(AdminAuditLog).values(
            action=action,
            target_kind=target_kind,
            target_id=target_id,
            admin_user_id=admin_id,
            reason=reason,
            after=facts,
        )
    )


def pending_draft_stmt(dataset: DatasetId, keys: list[str]) -> sa.Select[tuple[ReferenceDraft]]:
    return sa.select(ReferenceDraft).where(
        ReferenceDraft.dataset == dataset,
        ReferenceDraft.key_id.in_(keys),
        ReferenceDraft.status == "pending",
    )


def insert_draft(
    session: Session,
    change: Change,
    *,
    base_sha256: str | None,
    origin: str,
    admin_id: uuid.UUID | None,
    import_id: uuid.UUID | None = None,
    upload_id: uuid.UUID | None = None,
    automation_run_id: uuid.UUID | None = None,
) -> ReferenceDraft | None:
    """Insert a pending draft, or ``None`` when the key already has one.

    Only an automation (``origin`` ``automation:<job>``) drafts without an admin, and only it
    names a run; a person's draft always names its admin.
    """
    automated = origin.startswith("automation:")
    if (admin_id is None) != automated or (automation_run_id is None) == automated:
        msg = "an automation draft names its run and no admin; any other names its admin"
        raise ValueError(msg)
    return session.scalar(
        insert(ReferenceDraft)
        .values(
            dataset=change.dataset,
            natural_key=change.key,
            key_id=key_id(change.key),
            op=change.op,
            payload=change.payload,
            base_sha256=base_sha256,
            origin=origin,
            created_by=admin_id,
            import_id=import_id,
            upload_id=upload_id,
            automation_run_id=automation_run_id,
            staged_payload=change.payload if automated else None,
        )
        .on_conflict_do_nothing(
            index_elements=[ReferenceDraft.dataset, ReferenceDraft.key_id],
            index_where=sa.text("status = 'pending'"),
        )
        .returning(ReferenceDraft)
    )


def _audit_draft(session: Session, draft: DraftView, admin_id: uuid.UUID, *, discard: bool) -> None:
    write_audit(
        session,
        action="reference.draft_discard" if discard else "reference.draft",
        target_kind="reference_draft",
        target_id=draft.id,
        admin_id=admin_id,
        reason="Discarded a reference draft." if discard else "Saved a reference draft.",
        facts={
            "dataset": draft.dataset,
            "key": draft.key,
            "keyId": draft.key_id,
            "baseSha256": draft.base_sha256,
            "revision": draft.revision,
            "payloadSha256": hashlib.sha256(canonical_json(draft.payload)).hexdigest(),
        },
    )


def key_issues(ds: Dataset, key: JsonDict) -> list[Issue]:
    """Why the key cannot even be looked up."""
    assert isinstance(ds, TableDataset)  # noqa: S101 -- every registry dataset is one
    kind = ds.kind_of(key)
    if kind is None:
        return [Issue(0, "key", f"{ds.id} has no such row kind")]
    return [Issue(0, f.field, f.message, f.level) for f in kind.key_findings(key)]


def save_draft(
    session: Session,
    *,
    dataset: DatasetId,
    op: Op,
    key: JsonDict,
    payload: JsonDict | None,
    base_sha256: str | None,
    draft_revision: int | None,
    origin: str,
    admin_id: uuid.UUID,
    import_id: uuid.UUID | None = None,
    upload_id: uuid.UUID | None = None,
) -> DraftView:
    """Save one draft and its audit row in the caller's transaction."""
    try:
        body = canonical_json({"key": key, "payload": payload})
    except (ValueError, RecursionError) as exc:
        raise invalid([Issue(None, "payload", "Use finite JSON values.")]) from exc
    if len(body) > DRAFT_BODY_MAX_BYTES:
        raise AdminError("too_large", 413)
    ds = REGISTRY[dataset]
    change = Change(dataset, key, op, payload)
    if issues_of_key := key_issues(ds, key):
        raise invalid(issues_of_key)
    kid = key_id(key)
    pending_stmt = pending_draft_stmt(dataset, [kid]).with_for_update()
    existing = session.scalar(pending_stmt)
    if existing is not None:
        view = DraftView.from_record(existing)
        if draft_revision is None:
            raise AdminError("draft_exists", draft=view.as_dict())
        if draft_revision != existing.revision or base_sha256 != existing.base_sha256:
            raise AdminError("draft_changed", draft=view.as_dict())
    elif draft_revision is not None:
        raise AdminError("draft_changed", draft=None)

    live = ds.state(session, [key], lock=False).get(kid)
    if existing is None and base_sha256 != state_hash(live):
        raise AdminError("row_changed", current=current_row(key, live))
    if live is not None and (reason := ds.protected(live)) is not None:
        raise AdminError("protected_row", reason=reason)
    # A stale editor is told the row moved before its content is judged.
    issues = ds.validate(session, [change], staging=True)
    if any(i.level == "error" for i in issues):
        raise invalid(issues)
    if live is not None and op == "upsert" and canonical_json(payload) == canonical_json(live.row):
        raise invalid([Issue(0, "payload", "The draft is identical to the live row.")])

    if existing is None:
        record = insert_draft(
            session,
            change,
            base_sha256=base_sha256,
            origin=origin,
            admin_id=admin_id,
            import_id=import_id,
            upload_id=upload_id,
        )
        if record is None:
            winner = session.scalar(pending_stmt)
            if winner is None:
                current = ds.state(session, [key], lock=False).get(kid)
                raise AdminError("row_changed", current=current_row(key, current))
            raise AdminError("draft_exists", draft=DraftView.from_record(winner).as_dict())
    else:
        record = session.execute(
            sa.update(ReferenceDraft)
            .where(ReferenceDraft.id == existing.id)
            .values(op=op, payload=payload, revision=existing.revision + 1)
            .returning(ReferenceDraft)
            .execution_options(populate_existing=True)
        ).scalar_one()
    result = DraftView.from_record(record)
    _audit_draft(session, result, admin_id, discard=False)
    return result


def discard_draft(
    session: Session, *, draft_id: uuid.UUID, revision: int, admin_id: uuid.UUID
) -> None:
    """Discard the pending revision and audit it in the caller's transaction."""
    draft = session.scalar(
        sa.select(ReferenceDraft).where(ReferenceDraft.id == draft_id).with_for_update()
    )
    if draft is None:
        raise AdminError("not_found", 404)
    view = DraftView.from_record(draft)
    if draft.status != "pending" or revision != draft.revision:
        raise AdminError("draft_changed", draft=view.as_dict())
    session.execute(
        sa.update(ReferenceDraft).where(ReferenceDraft.id == draft_id).values(status="discarded")
    )
    _audit_draft(session, view, admin_id, discard=True)
