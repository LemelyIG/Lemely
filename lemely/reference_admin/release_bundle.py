"""The bundle staging freezes for a release (plan R2, R8, Task 2).

A bundle is every releasable row of the chosen datasets, read in one ``REPEATABLE READ, READ ONLY``
snapshot and stored as an ``outgoing`` transfer: a manifest and canonical-JSON chunks of at most
:data:`~lemely.reference_admin.limits.CHUNK_MAX_BYTES`. Chunks read later come from that store, so
a publish between two reads changes nothing the browser carries.

A row travels without owner (``content_sha256``, R8) and without ids or timestamps (D17). Rows
that cannot be released are left out and counted in ``excluded``: rows with no unique key (D8,
``locked``), rows D6 protects (``protected``) and keys whose only state is a pending draft
(``pendingDrafts``). Only the admin who made a bundle reads it.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, cast

import sqlalchemy as sa

from lemely.db.models.reference_release import ReleaseChunk, ReleaseTransfer
from lemely.reference_admin import limits
from lemely.reference_admin.canonical import canonical_json, content_sha256, key_id
from lemely.reference_admin.datasets._table import TableDataset
from lemely.reference_admin.datasets.corpus_files import object_path
from lemely.reference_admin.datasets.exam_dates import NO_UNIQUE_KEY
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.gate import reference_writable
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Issue

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.types import DatasetId, JsonDict
    from lemely.runtime.config import Settings

#: The manifest layout this code writes and production reads.
MANIFEST_FORMAT: Final = 1


@dataclass(frozen=True)
class Bundle:
    """``POST /bundles`` → ``{manifest, manifestSha256, expiresAt}``; ``id`` is ``bundleId``."""

    id: uuid.UUID
    manifest: JsonDict
    manifest_sha256: str
    expires_at: datetime


@dataclass(frozen=True)
class DatasetExport:
    """One dataset's releasable rows in ``key_id`` order, and what was left out."""

    rows: list[JsonDict]
    locked: int
    protected: int
    pending_drafts: int


def manifest_sha256(manifest: JsonDict) -> str:
    return hashlib.sha256(canonical_json(manifest)).hexdigest()


def _require_staging(settings: Settings) -> None:
    if not reference_writable(settings, os.environ.get("K_SERVICE")):
        raise AdminError("edit_in_staging", 409)


def _datasets(names: Sequence[str]) -> list[TableDataset]:
    if not names:
        raise invalid([Issue(row=None, field="datasets", message="Choose at least one dataset.")])
    chosen: dict[str, TableDataset] = {}
    for name in names:
        ds = REGISTRY.get(cast("DatasetId", name))
        if ds is None:
            raise AdminError("dataset_unavailable", 404, dataset=name)
        assert isinstance(ds, TableDataset)  # noqa: S101 -- every registry dataset is one
        chosen[name] = ds
    return list(chosen.values())


@dataclass
class _Budget:
    """The rows a bundle keeps so far, checked as each is read.

    A dataset past the limits is refused before it is held in memory. :func:`_chunks` and
    :func:`create_bundle` still apply the exact limits to the chunks; these bytes leave out
    chunk framing.
    """

    rows: int = 0
    bytes: int = 0

    def keep(self, dataset: str, row: JsonDict) -> None:
        size = len(canonical_json(row))
        self.rows += 1
        self.bytes += size
        if (
            self.rows > limits.BUNDLE_MAX_ROWS
            or self.bytes > limits.BUNDLE_MAX_BYTES
            or len(_chunk_body(dataset, 0, [])) + size > limits.CHUNK_MAX_BYTES
        ):
            raise AdminError("too_large", 413, dataset=dataset)


#: Rows fetched from the server per round trip while a dataset is exported.
_EXPORT_BATCH: Final = 200


def export_dataset(session: Session, ds: TableDataset, *, budget: _Budget) -> DatasetExport:
    """Every releasable live row of ``ds``, without owner, in ``key_id`` order.

    Rows are streamed and counted against ``budget`` as they are read: 413 ``too_large``
    once the bundle passes its limits or a row no chunk can hold.
    """
    by_id: dict[str, JsonDict] = {}
    live_ids: set[str] = set()
    locked = protected = 0
    for kind in ds.kinds:
        query = kind.select().execution_options(yield_per=_EXPORT_BATCH)
        for raw in session.execute(query).mappings():
            state = kind.live_from(raw).state
            kid = key_id(kind.key_of(state.row))
            live_ids.add(kid)
            reason = kind.protected(state)
            if reason == NO_UNIQUE_KEY:
                locked += 1
            elif reason is not None:
                protected += 1
            else:
                if kid not in by_id:
                    budget.keep(ds.id, state.row)
                by_id[kid] = state.row
    drafted = session.execute(
        sa.text(
            "SELECT DISTINCT key_id FROM reference_drafts WHERE dataset = :d AND status = 'pending'"
        ),
        {"d": ds.id},
    ).scalars()
    pending = sum(1 for kid in drafted if str(kid) not in live_ids)
    rows = [by_id[kid] for kid in sorted(by_id)]
    return DatasetExport(rows=rows, locked=locked, protected=protected, pending_drafts=pending)


def _chunk_body(dataset: str, seq: int, rows: Sequence[bytes]) -> bytes:
    """``canonical_json({"dataset", "seq", "rows"})`` from rows already in canonical JSON."""
    head = b'{"dataset":' + canonical_json(dataset) + b',"rows":['
    return head + b",".join(rows) + b'],"seq":' + str(seq).encode() + b"}"


def _chunks(dataset: str, rows: Sequence[JsonDict]) -> list[bytes]:
    """Rows in order, each chunk closed before it would pass the chunk limit."""
    limit = limits.CHUNK_MAX_BYTES
    chunks: list[bytes] = []
    current: list[bytes] = []
    size = len(_chunk_body(dataset, 0, []))  # grows with the digits of ``seq``
    for row in rows:
        encoded = canonical_json(row)
        added = len(encoded) + (1 if current else 0)
        if current and size + added > limit:
            chunks.append(_chunk_body(dataset, len(chunks), current))
            current = []
            size = len(_chunk_body(dataset, len(chunks), []))
            added = len(encoded)
        if size + added > limit:
            raise AdminError("too_large", 413, dataset=dataset)
        current.append(encoded)
        size += added
    if current:
        chunks.append(_chunk_body(dataset, len(chunks), current))
    return chunks


def schema_revision(session: Session) -> str:
    """The migration head(s) this database is at; ``none`` where Alembic never ran."""
    if not session.execute(sa.text("SELECT to_regclass('alembic_version')")).scalar_one():
        return "none"
    revision = session.execute(
        sa.text("SELECT string_agg(version_num, ',' ORDER BY version_num) FROM alembic_version")
    ).scalar_one()
    return str(revision or "none")


def _snapshot(
    sm: sessionmaker[Session], datasets: Sequence[TableDataset]
) -> tuple[dict[str, DatasetExport], int, str, datetime]:
    """Each dataset, the reference version, the schema revision and the time: one snapshot."""
    with sm() as session, session.begin():
        session.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        now = session.execute(sa.text("SELECT now()")).scalar_one()
        version = int(
            session.execute(sa.text("SELECT version FROM reference_version")).scalar_one()
        )
        revision = schema_revision(session)
        budget = _Budget()  # shared: the row and byte limits are the whole bundle's
        exports: dict[str, DatasetExport] = {
            ds.id: export_dataset(session, ds, budget=budget) for ds in datasets
        }
    return exports, version, revision, now


def _entry(ds: TableDataset, export: DatasetExport, chunks: Sequence[bytes]) -> JsonDict:
    rows_sha256 = hashlib.sha256(
        "".join(content_sha256(row) for row in export.rows).encode()
    ).hexdigest()
    listed: list[JsonValue] = [
        {"seq": seq, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
        for seq, body in enumerate(chunks)
    ]
    return {
        "schemaVersion": ds.schema_version,
        "count": len(export.rows),
        "rowsSha256": rows_sha256,
        "chunks": listed,
        "excluded": {
            "locked": export.locked,
            "protected": export.protected,
            "pendingDrafts": export.pending_drafts,
        },
    }


def _delete_expired(session: Session) -> None:
    """Expired transfers that never committed go, chunks with them; committed ones stay."""
    session.execute(
        sa.delete(ReleaseTransfer).where(
            ReleaseTransfer.expires_at <= sa.func.now(), ReleaseTransfer.status != "committed"
        )
    )


def create_bundle(
    sm: sessionmaker[Session],
    *,
    datasets: Sequence[str],
    admin_id: uuid.UUID,
    settings: Settings,
) -> Bundle:
    """Freeze ``datasets`` as one snapshot and store it for ``admin_id`` (R2).

    409 ``edit_in_staging`` outside staging, before any query; 404 ``dataset_unavailable`` for an
    id that is not a releasable dataset; 422 ``empty_dataset`` for one with no releasable row;
    413 ``too_large`` past the bundle limits or for a row no chunk can hold.
    """
    _require_staging(settings)
    chosen = _datasets(datasets)
    with sm.begin() as session:
        _delete_expired(session)
    exports, version, revision, now = _snapshot(sm, chosen)
    entries: dict[str, JsonValue] = {}
    bodies: dict[str, list[bytes]] = {}
    total = 0
    for ds in chosen:
        export = exports[ds.id]
        if not export.rows:
            raise AdminError("empty_dataset", 422, dataset=ds.id)
        bodies[ds.id] = _chunks(ds.id, export.rows)
        total += sum(len(body) for body in bodies[ds.id])
        if total > limits.BUNDLE_MAX_BYTES:
            raise AdminError("too_large", 413, dataset=ds.id)
        entries[ds.id] = _entry(ds, export, bodies[ds.id])
    bundle_id = uuid.uuid4()
    manifest: JsonDict = {
        "format": MANIFEST_FORMAT,
        "environment": "staging",
        "bundleId": str(bundle_id),
        "createdAt": now.isoformat(),
        "schemaRevision": revision,
        "referenceVersion": version,
        "datasets": entries,
    }
    digest = manifest_sha256(manifest)
    expires_at = now + timedelta(seconds=limits.TRANSFER_SECONDS)
    with sm.begin() as session:
        session.add(
            ReleaseTransfer(
                id=bundle_id,
                direction="outgoing",
                manifest=manifest,
                manifest_sha256=digest,
                created_by=admin_id,
                created_at=now,
                expires_at=expires_at,
            )
        )
        session.flush()
        for dataset, chunks in bodies.items():
            session.add_all(
                ReleaseChunk(
                    transfer_id=bundle_id,
                    dataset=dataset,
                    seq=seq,
                    sha256=hashlib.sha256(body).hexdigest(),
                    body=body,
                )
                for seq, body in enumerate(chunks)
            )
    return Bundle(id=bundle_id, manifest=manifest, manifest_sha256=digest, expires_at=expires_at)


def read_chunk(
    session: Session,
    *,
    bundle_id: uuid.UUID,
    dataset: DatasetId,
    seq: int,
    admin_id: uuid.UUID,
    settings: Settings,
) -> bytes:
    """The exact bytes of one stored chunk of the caller's own bundle.

    409 ``edit_in_staging`` outside staging, before any query; 404 ``not_found`` for another
    admin's bundle, an incoming transfer or a chunk it does not hold; 409 ``bundle_expired``.
    """
    _require_staging(settings)
    found = session.execute(
        sa.select(ReleaseTransfer.expires_at <= sa.func.now(), ReleaseChunk.body)
        .join(
            ReleaseChunk,
            sa.and_(
                ReleaseChunk.transfer_id == ReleaseTransfer.id,
                ReleaseChunk.dataset == dataset,
                ReleaseChunk.seq == seq,
            ),
        )
        .where(
            ReleaseTransfer.id == bundle_id,
            ReleaseTransfer.direction == "outgoing",
            ReleaseTransfer.created_by == admin_id,
        )
    ).first()
    if found is None:
        raise AdminError("not_found", 404)
    expired, body = found
    if expired:
        raise AdminError("bundle_expired", 409)
    return bytes(body)


def bundle_link(
    sm: sessionmaker[Session],
    store: CorpusStore,
    *,
    bundle_id: uuid.UUID,
    sha256: str,
    admin_id: uuid.UUID,
    settings: Settings,
) -> str:
    """A 900 s copy link to one corpus file the caller's own bundle names (R21).

    409 ``edit_in_staging`` outside staging, before any query; 404 ``not_found`` for another
    admin's bundle, an incoming transfer or a file the bundle's ``corpus_files`` rows do not
    name; 409 ``bundle_expired``. The link is a credential: never log or store it.
    """
    _require_staging(settings)
    with sm() as session:
        expired = session.scalar(
            sa.select(ReleaseTransfer.expires_at <= sa.func.now()).where(
                ReleaseTransfer.id == bundle_id,
                ReleaseTransfer.direction == "outgoing",
                ReleaseTransfer.created_by == admin_id,
            )
        )
        if expired is None:
            raise AdminError("not_found", 404)
        if expired:
            raise AdminError("bundle_expired", 409)
        bodies = session.scalars(
            sa.select(ReleaseChunk.body).where(
                ReleaseChunk.transfer_id == bundle_id, ReleaseChunk.dataset == "corpus_files"
            )
        ).all()
    named = any(row.get("sha256") == sha256 for body in bodies for row in json.loads(body)["rows"])
    if not named:
        raise AdminError("not_found", 404)
    return store.signed_copy(object_path(sha256))
