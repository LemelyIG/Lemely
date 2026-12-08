"""Bodies and answers of ``/api/admin/reference`` (the plan's HTTP table, camelCase).

Bodies are strict and refuse unknown fields. Answers are plain JSON built here,
so the field names live in one place.
"""

from __future__ import annotations

import uuid  # noqa: TC003 -- pydantic needs it at runtime
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, JsonValue, StringConstraints

if TYPE_CHECKING:
    from lemely.reference_admin.changesets import ChangesetView, RollbackPreview, Status
    from lemely.reference_admin.coverage import Coverage
    from lemely.reference_admin.imports import ImportPreview
    from lemely.reference_admin.types import ChangeRow, Issue, JsonDict, Row, RowState

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SaveDraftBody(_Body):
    op: Literal["upsert", "delete"]
    key: dict[str, JsonValue]
    payload: dict[str, JsonValue] | None = None
    #: Required, and null when the row does not exist yet.
    baseSha256: Sha256 | None
    draftRevision: int | None = None
    #: ``anomaly_fix``: opened from an anomaly's Fix. ``automation:<job>`` is set only in-process.
    origin: Literal["admin", "anomaly_fix"]


class ImportPreviewBody(_Body):
    format: Literal["csv", "json"]
    content: str


class ImportCommitBody(ImportPreviewBody):
    previewSha256: str


class DraftRefBody(_Body):
    id: uuid.UUID
    revision: int


class PublishBody(_Body):
    requestId: uuid.UUID
    drafts: list[DraftRefBody]
    reason: str | None = None


class RollbackBody(_Body):
    """Staging's rollback (phase 2): no preview, nothing kept."""

    requestId: uuid.UUID
    reason: str | None = None


class ProductionRollbackBody(RollbackBody):
    """Production's rollback or restore: the preview it was shown, and R13's choice."""

    previewSha256: Sha256
    keepBlocked: bool = False


class RollbackPreviewBody(_Body):
    """No fields: the changeset is in the path."""


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def issue_dto(issue: Issue) -> JsonDict:
    return {"row": issue.row, "field": issue.field, "message": issue.message, "level": issue.level}


def state_dto(state: RowState | None) -> JsonDict | None:
    return None if state is None else {"row": state.row, "owner": state.owner}


def row_dto(row: Row, *, draft: JsonDict | None = None) -> JsonDict:
    """A row; ``draft`` replaces the row's own draft object (adding its base and staleness)."""
    return {
        "keyId": row.key_id,
        "key": row.key,
        "row": row.row,
        "rowSha256": row.row_sha256,
        "owner": row.owner,
        "lockedReason": row.locked_reason,
        "draft": row.draft if draft is None else draft,
        "updatedAt": row.updated_at,
    }


def release_label(release_no: int) -> str:
    """How admins name a release: ``R-0004``."""
    return f"R-{release_no:04d}"


def changeset_dto(view: ChangesetView, status: Status | None = None) -> JsonDict:
    """A changeset; ``status`` (R14) where the route read it, else ``status`` is null."""
    summary: JsonDict = {name: dict(counts) for name, counts in view.summary.items()}
    return {
        "id": str(view.id),
        "position": view.position,
        "kind": view.kind,
        "datasets": [str(name) for name in sorted(view.datasets)],
        "summary": summary,
        "reason": view.reason,
        "requestId": str(view.request_id),
        "revertsId": _text(view.reverts_id),
        "rolledBackBy": _text(view.rolled_back_by),
        "createdBy": _text(view.created_by),
        "createdAt": view.created_at.isoformat(),
        "releaseNo": view.release_no,
        "kept": None if view.kept is None else [dict(entry) for entry in view.kept],
        "status": None if status is None else status.status,
        "revertTargetId": None if status is None else _text(status.revert_target_id),
    }


def rollback_preview_dto(preview: RollbackPreview) -> JsonDict:
    return {
        "previewSha256": preview.preview_sha256,
        "counts": {"undoable": preview.undoable, "blocked": len(preview.blocked)},
        "blocked": [b.as_dict() for b in preview.blocked],
    }


def change_row_dto(row: ChangeRow) -> JsonDict:
    return {
        "dataset": row.dataset,
        "key": row.key,
        "before": state_dto(row.before),
        "after": state_dto(row.after),
    }


def preview_dto(preview: ImportPreview) -> JsonDict:
    return {
        "previewSha256": preview.preview_sha256,
        "counts": dict(preview.counts),
        "rows": [
            {
                "row": r.row,
                "key": r.key,
                "keyId": r.key_id,
                "baseSha256": r.base_sha256,
                "status": r.status,
                "payload": r.payload,
            }
            for r in preview.rows
        ],
        "issues": [issue_dto(i) for i in preview.issues],
    }


def coverage_dto(coverage: Coverage) -> JsonDict:
    return {
        "sessions": list(coverage.sessions),
        "subjects": [
            {
                "code": s.code,
                "name": s.name,
                "cells": [
                    {"session": c.session, "state": c.state, "have": c.have, "expected": c.expected}
                    for c in s.cells
                ],
            }
            for s in coverage.subjects
        ],
    }
