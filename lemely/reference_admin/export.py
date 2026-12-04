"""Every live row of a dataset as a file the importer reads back unchanged.

Rows stream from a server-side cursor, one row kind after another, each in key
order (primary key last, so equal keys still sort the same way). A row carries
no owner. CSV cells starting with ``= + - @``, tab or CR get a leading ``'``,
which the importer removes, so a spreadsheet never runs one as a formula.
"""

from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING, Final, Literal

from lemely.reference_admin.canonical import canonical_json

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.datasets._table import Kind, TableDataset
    from lemely.reference_admin.types import JsonDict

ExportFormat = Literal["csv", "json"]
#: Must match the importer's (``lemely.reference_admin.imports``); the round-trip test proves it.
FORMULA_PREFIXES: Final = "=+-@\t\r"
_BATCH: Final = 200


def columns(ds: TableDataset) -> list[str]:
    """The CSV header: every field of every row kind, in declaration order."""
    found: dict[str, None] = {}
    for kind in ds.kinds:
        for name, field in kind.model.model_fields.items():
            found[field.alias or name] = None
    return list(found)


def csv_cell(value: JsonValue) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else canonical_json(value).decode()
    return "'" + text if not text or text[0] in FORMULA_PREFIXES + "'" else text


def _rows(session: Session, kind: Kind) -> Iterator[JsonDict]:
    names = {field.alias or name: name for name, field in kind.model.model_fields.items()}
    order = [kind.column(names[a]) for a in kind.key_fields if names[a] not in kind.virtual]
    stmt = kind.select().order_by(*order, kind.pk)
    for raw in session.execute(stmt, execution_options={"yield_per": _BATCH}).mappings():
        yield kind.row_from(raw)


def rows(session: Session, ds: TableDataset) -> Iterator[JsonDict]:
    for kind in ds.kinds:
        yield from _rows(session, kind)


def stream(session: Session, ds: TableDataset, fmt: ExportFormat) -> Iterator[bytes]:
    """The file in chunks; the first chunk always exists (header or ``[``)."""
    return _csv(session, ds) if fmt == "csv" else _json(session, ds)


def _csv(session: Session, ds: TableDataset) -> Iterator[bytes]:
    header = columns(ds)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    buffer.write("\ufeff")
    writer.writerow(header)
    for count, row in enumerate(rows(session, ds), start=1):
        writer.writerow([csv_cell(row.get(name)) for name in header])
        if count % _BATCH == 0:
            yield buffer.getvalue().encode()
            buffer.seek(0)
            buffer.truncate()
    yield buffer.getvalue().encode()


def _json(session: Session, ds: TableDataset) -> Iterator[bytes]:
    chunk = [b"["]
    for index, row in enumerate(rows(session, ds)):
        chunk.append((b"," if index else b"") + canonical_json(row))
        if len(chunk) >= _BATCH:
            yield b"".join(chunk)
            chunk = []
    chunk.append(b"]")
    yield b"".join(chunk)
