"""Bodies and answers of ``/api/admin/reference/release`` (the plan's HTTP tables, camelCase).

Bodies are strict and refuse unknown fields, like the reference console's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import JsonValue, StringConstraints

from lemely.reference_admin.canonical import key_id
from lemely.web.schemas_admin_reference import Sha256, _Body, release_label, state_dto

if TYPE_CHECKING:
    from lemely.reference_admin.release_diff import DiffRow
    from lemely.reference_admin.release_preview import ReleasePreview
    from lemely.reference_admin.release_transfer import TransferView
    from lemely.reference_admin.types import JsonDict

#: Longest copy link accepted; a V4 signed link is well under 4 KiB.
URL_MAX_CHARS = 8192


class BundleBody(_Body):
    datasets: list[str]


class LinkBody(_Body):
    sha256: Sha256


class TransferBody(_Body):
    manifest: dict[str, JsonValue]
    manifestSha256: Sha256


class FileBody(_Body):
    sha256: Sha256
    url: Annotated[str, StringConstraints(min_length=1, max_length=URL_MAX_CHARS)]


class AcceptBody(_Body):
    """The drift and removal lists the admin ticked, by the hashes the preview answered."""

    driftSha256: Sha256 | None
    removalsSha256: Sha256 | None


class PreviewBody(_Body):
    accept: AcceptBody


class CommitBody(_Body):
    previewSha256: Sha256
    accept: AcceptBody
    reason: str | None = None


def transfer_dto(view: TransferView) -> JsonDict:
    return {
        "id": str(view.id),
        "status": view.status,
        "missingChunks": list(view.missing_chunks),
        "files": [
            {"sha256": f.sha256, "bytes": f.bytes, "status": f.status, "error": f.error}
            for f in view.files
        ],
        "changesetId": None if view.changeset_id is None else str(view.changeset_id),
        "releaseNo": view.release_no,
        "expiresAt": view.expires_at.isoformat(),
    }


def diff_row_dto(row: DiffRow) -> JsonDict:
    return {
        "dataset": row.dataset,
        "key": row.key,
        "keyId": key_id(row.key),
        "category": row.category,
        "live": state_dto(row.live),
        "target": row.target,
        "note": row.note,
    }


def release_preview_dto(preview: ReleasePreview, *, samples: int) -> JsonDict:
    counts: dict[str, dict[str, int]] = {}
    shown: list[JsonValue] = []
    for row in preview.diff.rows:
        per = counts.setdefault(row.dataset, {})
        per[row.category] = per.get(row.category, 0) + 1
        if row.category != "unchanged" and per[row.category] <= samples:
            shown.append(diff_row_dto(row))
    return {
        "previewSha256": preview.preview_sha256,
        "nextReleaseNo": preview.next_release_no,
        "label": release_label(preview.next_release_no),
        "counts": {name: dict(per) for name, per in counts.items()},
        "samples": shown,
        "checks": [
            {"code": c.code, "level": c.level, "message": c.message, "count": c.count}
            for c in preview.verdict.checks
        ],
        "issues": [
            {"dataset": i.dataset, "key": i.key, "field": i.field, "message": i.message}
            for i in preview.diff.issues
        ],
        "impact": {
            "students": preview.impact.students,
            "subjects": len(preview.impact.subjects),
        },
        "driftSha256": preview.diff.drift_sha256,
        "removalsSha256": preview.diff.removals_sha256,
        "committable": preview.verdict.committable,
    }
