"""Preview a bounded CSV or JSON file and stage its edits atomically."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from pydantic import TypeAdapter, ValidationError

from lemely.reference_admin.canonical import canonical_json, key_id
from lemely.reference_admin.datasets._table import Kind, TableDataset
from lemely.reference_admin.drafts import insert_draft, pending_draft_stmt, state_hash, write_audit
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.limits import IMPORT_MAX_BYTES, IMPORT_MAX_ROWS
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Change, Issue, JsonDict, RowState

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import DatasetId

ImportFormat = Literal["csv", "json"]
ImportStatus = Literal["added", "changed", "unchanged"]
_FORMULA_PREFIXES = "=+-@\t\r"


@dataclass(frozen=True)
class ImportRow:
    row: int
    key: JsonDict
    key_id: str
    base_sha256: str | None
    status: ImportStatus
    payload: JsonDict


@dataclass(frozen=True)
class ImportPreview:
    preview_sha256: str
    counts: dict[str, int]
    rows: list[ImportRow]
    issues: list[Issue]


@dataclass(frozen=True)
class ImportResult:
    created: int
    import_id: uuid.UUID | None


def _file_error(message: str) -> AdminError:
    return invalid([Issue(None, None, message)])


def _columns(kind: Kind) -> dict[str, TypeAdapter[object]]:
    return {
        field.alias or name: TypeAdapter(field.annotation)
        for name, field in kind.model.model_fields.items()
    }


class _RepeatedFieldError(ValueError):
    """A JSON cell names one field twice; which value counts is not guessed."""


def _cell_object(pairs: list[tuple[str, JsonValue]]) -> JsonDict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _RepeatedFieldError
    return obj


def _cell(raw: str, adapter: TypeAdapter[object]) -> JsonValue:
    """One CSV cell as JSON: empty is null; a leading quote is the export's escape.

    The export quotes text starting with a formula prefix or a quote, and writes
    the empty string as a lone quote. One quote is removed only before those, so
    a hand-written ``'abc`` keeps its quote.
    """
    if not raw:
        return None
    if raw[0] == "'" and (len(raw) == 1 or raw[1] in _FORMULA_PREFIXES + "'"):
        raw = raw[1:]
        if not raw:
            return raw
    try:
        adapter.validate_python(raw, strict=True)
    except ValidationError:
        try:
            return cast("JsonValue", json.loads(raw, object_pairs_hook=_cell_object))
        except _RepeatedFieldError:
            raise
        except ValueError:
            pass
    return raw


def _csv_rows(ds: TableDataset, text: str) -> tuple[list[JsonDict], list[Issue]]:
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    header = next(reader, [])
    schemas = {kind.name: _columns(kind) for kind in ds.kinds}
    known = set().union(*(schema.keys() for schema in schemas.values()))
    if not header or len(header) != len(set(header)) or set(header) - known:
        raise _file_error("CSV needs a header with distinct, known columns.")
    rows: list[JsonDict] = []
    issues: list[Issue] = []
    for index, cells in enumerate(reader):
        if index == IMPORT_MAX_ROWS:
            raise _file_error(f"Import at most {IMPORT_MAX_ROWS} rows.")
        if len(cells) != len(header):
            raise _file_error(f"CSV row {index + 1} has the wrong number of columns.")
        values = dict(zip(header, cells, strict=True))
        # The only single-table dataset with a kind column is corpus files. Its
        # kind is an editable value, so it does not select a CSV schema.
        schema = schemas.get(None) if len(schemas) == 1 else schemas.get(values.get("kind"))
        if schema is None:
            issues.append(Issue(index, "kind", "Unknown row kind."))
            rows.append({})
            continue
        if set(schema) - values.keys():
            raise _file_error("CSV is missing columns for one or more row kinds.")
        for name in values.keys() - schema.keys():
            if values[name]:
                issues.append(Issue(index, name, "This column belongs to another row kind."))
        row: JsonDict = {}
        for name, adapter in schema.items():
            try:
                row[name] = _cell(values[name], adapter)
            except _RepeatedFieldError:
                issues.append(Issue(index, name, "This JSON value names a field twice."))
                row[name] = values[name]
        rows.append(row)
    if len(schemas) == 1 and set(header) != known:
        raise _file_error("CSV is missing required columns.")
    return rows, issues


def _json_object(pairs: list[tuple[str, JsonValue]]) -> JsonDict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _file_error("JSON objects must have distinct fields.")
    return obj


def _read(
    ds: TableDataset, fmt: ImportFormat, content: str
) -> tuple[bytes, list[JsonDict], list[Issue]]:
    try:
        raw = content.encode("utf-8")
        if len(raw) > IMPORT_MAX_BYTES:
            raise AdminError("too_large", 413)
        text = content.removeprefix("\ufeff")
        if fmt == "csv" and ds.id != "mark_schemes":
            rows, issues = _csv_rows(ds, text)
        elif fmt == "json":
            parsed = json.loads(text, object_pairs_hook=_json_object)
            if not isinstance(parsed, list) or any(not isinstance(row, dict) for row in parsed):
                raise _file_error("JSON must be an array of row objects.")
            rows, issues = cast("list[JsonDict]", parsed), []
        else:
            raise _file_error(
                "Mark schemes require JSON." if ds.id == "mark_schemes" else "Choose CSV or JSON."
            )
        # Reject non-finite JSON numbers and unencodable strings on either path.
        canonical_json(rows)
    except (ValueError, csv.Error, RecursionError) as exc:
        raise _file_error("Use well-formed UTF-8 CSV or JSON with finite numbers.") from exc
    if len(rows) > IMPORT_MAX_ROWS:
        raise _file_error(f"Import at most {IMPORT_MAX_ROWS} rows.")
    return raw, rows, issues


def preview_import(
    session: Session, *, dataset: DatasetId, format: ImportFormat, content: str
) -> ImportPreview:
    """Validate the file and pin every addressable row's live state to the preview."""
    ds = REGISTRY[dataset]
    assert isinstance(ds, TableDataset)  # noqa: S101 -- all registry datasets have table schemas
    raw, payloads, issues = _read(ds, format, content)
    changes: list[Change] = []
    indices: list[int] = []
    for index, payload in enumerate(payloads):
        kind = ds.kind_of(payload)
        if kind is None:
            if not any(i.row == index and i.field == "kind" for i in issues):
                issues.append(Issue(index, "kind", "Unknown row kind."))
            continue
        try:
            key = kind.key_of(payload)
        except ValueError as exc:
            issues.append(Issue(index, "key", str(exc)))
            continue
        if findings := kind.key_findings(key):
            issues.extend(Issue(index, f.field, f.message, f.level) for f in findings)
            continue
        changes.append(Change(dataset, key, "upsert", payload))
        indices.append(index)

    unique = {key_id(c.key): c.key for c in changes}
    copies = Counter(key_id(c.key) for c in changes)
    live = ds.state(session, list(unique.values()), lock=False)
    for finding in ds.validate(session, changes):
        original = indices[finding.row] if finding.row is not None else None
        level = finding.level
        if finding.row is not None and _unchanged(changes[finding.row], live, copies):
            # Rows the import leaves as they are stage nothing: an exported
            # legacy row today's rules refuse does not block the round trip.
            level = "warning"
        issues.append(Issue(original, finding.field, finding.message, level))
    pending = (
        {draft.key_id for draft in session.scalars(pending_draft_stmt(dataset, list(unique)))}
        if unique
        else set()
    )

    rows: list[ImportRow] = []
    counts = {"added": 0, "changed": 0, "unchanged": 0}
    for index, change in zip(indices, changes, strict=True):
        assert change.payload is not None  # noqa: S101 -- imports only upsert
        kid = key_id(change.key)
        state = live.get(kid)
        status: ImportStatus = "added"
        if state is not None:
            status = (
                "unchanged"
                if canonical_json(state.row) == canonical_json(change.payload)
                else "changed"
            )
            if status == "changed" and (reason := ds.protected(state)) is not None:
                issues.append(Issue(index, "key", f"This row is locked ({reason})."))
        if kid in pending:
            issues.append(Issue(index, "key", "A draft is already pending for this row."))
        counts[status] += 1
        rows.append(ImportRow(index, change.key, kid, state_hash(state), status, change.payload))
    digest = hashlib.sha256(
        canonical_json(
            {
                "dataset": dataset,
                "format": format,
                "contentSha256": hashlib.sha256(raw).hexdigest(),
                "live": {kid: state_hash(live.get(kid)) for kid in unique},
            }
        )
    ).hexdigest()
    return ImportPreview(digest, counts, rows, issues)


def _unchanged(change: Change, live: Mapping[str, RowState], copies: Counter[str]) -> bool:
    """Whether ``change`` leaves its row as it is.

    A key the file names twice never does: the other copy would be staged, so its
    findings keep their level.
    """
    kid = key_id(change.key)
    state = live.get(kid)
    return (
        copies[kid] == 1
        and state is not None
        and canonical_json(state.row) == canonical_json(change.payload)
    )


def commit_import(
    session: Session,
    *,
    dataset: DatasetId,
    format: ImportFormat,
    content: str,
    preview_sha256: str,
    admin_id: uuid.UUID,
) -> ImportResult:
    """Stage the preview in a savepoint so any conflict cancels the entire import."""
    preview = preview_import(session, dataset=dataset, format=format, content=content)
    if preview.preview_sha256 != preview_sha256:
        raise AdminError("preview_stale")
    if any(i.level == "error" for i in preview.issues):
        raise invalid(preview.issues)
    changed = sorted(
        (row for row in preview.rows if row.status != "unchanged"), key=lambda r: r.key_id
    )
    import_id = uuid.uuid4() if changed else None
    with session.begin_nested():
        for row in changed:
            if (
                insert_draft(
                    session,
                    Change(dataset, row.key, "upsert", row.payload),
                    base_sha256=row.base_sha256,
                    origin="import",
                    admin_id=admin_id,
                    import_id=import_id,
                )
                is None
            ):
                raise invalid([Issue(row.row, "key", "A draft is already pending for this row.")])
        if import_id is not None:
            write_audit(
                session,
                action="reference.import",
                target_kind="reference_import",
                target_id=import_id,
                admin_id=admin_id,
                reason="Staged a reference import.",
                facts={
                    "dataset": dataset,
                    "previewSha256": preview_sha256,
                    "rows": [
                        {
                            "key": row.key,
                            "keyId": row.key_id,
                            "baseSha256": row.base_sha256,
                            "payloadSha256": hashlib.sha256(
                                canonical_json(row.payload)
                            ).hexdigest(),
                        }
                        for row in changed
                    ],
                },
            )
    return ImportResult(len(changed), import_id)
