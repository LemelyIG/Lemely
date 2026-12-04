"""Receiving a release in production: the manifest, its chunks, and the rows they hold (Task 3).

The browser carries a staging bundle to production as an ``incoming`` transfer. ``open_transfer``
accepts a manifest only if it is exactly the layout staging writes and its hash is the one sent;
``store_chunk`` accepts a chunk only if its length and hash are the ones the manifest names, so
production never stores bytes staging did not freeze. ``load_rows`` trusts none of that and checks
again: every chunk present and re-hashed, parsed strictly, counts and ``rowsSha256`` recomputed,
every row keyed once. Only the admin who opened a transfer may touch it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, NoReturn, TypedDict, TypeGuard, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from lemely.db.models.reference_admin import CorpusUpload, ReferenceChangeset
from lemely.db.models.reference_release import ReleaseChunk, ReleaseFile, ReleaseTransfer
from lemely.reference_admin import limits
from lemely.reference_admin.canonical import canonical_json, content_sha256, key_id
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.gate import release_writable
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.release_bundle import MANIFEST_FORMAT, manifest_sha256
from lemely.reference_admin.types import Issue

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.reference_admin.deadline import Deadline
    from lemely.reference_admin.types import Dataset, DatasetId, JsonDict
    from lemely.runtime.config import Settings

_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_MANIFEST_KEYS: Final = frozenset(
    {
        "format",
        "environment",
        "bundleId",
        "createdAt",
        "schemaRevision",
        "referenceVersion",
        "datasets",
    }
)
_ENTRY_KEYS: Final = frozenset({"schemaVersion", "count", "rowsSha256", "chunks", "excluded"})
_CHUNK_KEYS: Final = frozenset({"seq", "bytes", "sha256"})
_EXCLUDED_KEYS: Final = frozenset({"locked", "protected", "pendingDrafts"})


#: A manifest once :func:`open_transfer` has checked it (the plan's shared ``Manifest``).
class ManifestChunk(TypedDict):
    seq: int
    bytes: int
    sha256: str


class ManifestDataset(TypedDict):
    schemaVersion: int
    count: int
    rowsSha256: str
    chunks: list[ManifestChunk]
    excluded: dict[str, int]


class Manifest(TypedDict):
    format: int
    environment: str
    bundleId: str
    createdAt: str
    schemaRevision: str
    referenceVersion: int
    datasets: dict[str, ManifestDataset]


@dataclass(frozen=True)
class TransferFile:
    sha256: str
    bytes: int | None
    status: str
    error: str | None


@dataclass(frozen=True)
class TransferView:
    """``GET /transfers/{id}``; ``missing_chunks`` items are ``{"dataset", "seq"}``."""

    id: uuid.UUID
    status: str
    missing_chunks: list[JsonDict]
    files: list[TransferFile]
    changeset_id: uuid.UUID | None
    release_no: int | None
    expires_at: datetime


def _require_production(settings: Settings) -> None:
    if not release_writable(settings, os.environ.get("K_SERVICE")):
        raise AdminError("release_in_production", 409)


def _refuse(field: str, message: str) -> NoReturn:
    raise invalid([Issue(row=None, field=field, message=message)])


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _keys(value: object, expected: frozenset[str], field: str) -> Mapping[str, object]:
    if not isinstance(value, dict) or set(value) != expected:
        _refuse(field, f"Expected exactly the fields {sorted(expected)}.")
    return cast("Mapping[str, object]", value)


def _dataset(name: str) -> Dataset:
    ds = REGISTRY.get(cast("DatasetId", name))
    if ds is None:
        raise AdminError("dataset_unavailable", 404, dataset=name)
    return ds


# ---------------------------------------------------------------------------
# The manifest.
# ---------------------------------------------------------------------------


def _check_header(manifest: Mapping[str, object]) -> None:
    if not _is_int(manifest["format"]) or manifest["format"] != MANIFEST_FORMAT:
        _refuse("format", f"Only manifest format {MANIFEST_FORMAT} is understood.")
    if manifest["environment"] != "staging":
        _refuse("environment", "A release comes from staging.")
    try:
        uuid.UUID(str(manifest["bundleId"]))
    except ValueError:
        _refuse("bundleId", "Not a bundle id.")
    if not isinstance(manifest["bundleId"], str):
        _refuse("bundleId", "Not a bundle id.")
    for field in ("createdAt", "schemaRevision"):
        text = manifest[field]
        if not isinstance(text, str):
            _refuse(field, "Expected text.")
        if "\x00" in text:  # jsonb holds no NUL
            _refuse(field, "Use plain text.")
    if not _is_int(manifest["referenceVersion"]):
        _refuse("referenceVersion", "Expected a whole number.")


def _check_chunks(name: str, chunks: object) -> int:
    """The chunk list of one dataset; returns its total bytes."""
    if not isinstance(chunks, list) or not chunks:
        _refuse(f"{name}.chunks", "A dataset has at least one chunk.")
    if len(chunks) > limits.BUNDLE_MAX_CHUNKS:
        raise AdminError("too_large", 413, dataset=name)
    total = 0
    for seq, chunk in enumerate(chunks):
        entry = _keys(chunk, _CHUNK_KEYS, f"{name}.chunks.{seq}")
        if not _is_int(entry["seq"]) or entry["seq"] != seq:
            _refuse(f"{name}.chunks.{seq}.seq", "Chunks are numbered in order from 0.")
        size = entry["bytes"]
        if not _is_int(size) or not 0 < size <= limits.CHUNK_MAX_BYTES:
            _refuse(f"{name}.chunks.{seq}.bytes", "Chunk size out of range.")
        if not isinstance(entry["sha256"], str) or not _HEX64.fullmatch(entry["sha256"]):
            _refuse(f"{name}.chunks.{seq}.sha256", "Expected a lowercase SHA-256.")
        total += size
    return total


def _check_entry(name: str, value: object) -> tuple[int, int]:
    """One dataset's entry; returns its row count and bytes."""
    entry = _keys(value, _ENTRY_KEYS, name)
    ds = _dataset(name)
    if not _is_int(entry["schemaVersion"]):
        _refuse(f"{name}.schemaVersion", "Expected a whole number.")
    if entry["schemaVersion"] != ds.schema_version:
        raise AdminError(
            "schema_version",
            409,
            dataset=name,
            bundle=entry["schemaVersion"],
            here=ds.schema_version,
        )
    count = entry["count"]
    if not _is_int(count) or count < 0:
        _refuse(f"{name}.count", "Expected a whole number.")
    if count == 0:
        raise AdminError("empty_dataset", 422, dataset=name)
    if not isinstance(entry["rowsSha256"], str) or not _HEX64.fullmatch(entry["rowsSha256"]):
        _refuse(f"{name}.rowsSha256", "Expected a lowercase SHA-256.")
    excluded = _keys(entry["excluded"], _EXCLUDED_KEYS, f"{name}.excluded")
    if not all(_is_int(n) and n >= 0 for n in excluded.values()):
        _refuse(f"{name}.excluded", "Expected whole numbers.")
    return count, _check_chunks(name, entry["chunks"])


def _check_manifest(manifest: object, digest: str) -> Manifest:
    if not isinstance(manifest, dict):
        _refuse("manifest", "Expected an object.")
    try:
        actual = manifest_sha256(cast("JsonDict", manifest))
    except (TypeError, ValueError):
        _refuse("manifest", "The manifest is not plain JSON.")
    if actual != digest:
        _refuse("manifestSha256", "The manifest does not have this hash.")
    checked = _keys(manifest, _MANIFEST_KEYS, "manifest")
    _check_header(checked)
    datasets = checked["datasets"]
    if not isinstance(datasets, dict) or not datasets:
        _refuse("datasets", "A release carries at least one dataset.")
    rows = size = chunks = 0
    for name, entry in datasets.items():
        count, total = _check_entry(name, entry)
        rows += count
        size += total
        chunks += len(cast("ManifestDataset", entry)["chunks"])
    if (
        rows > limits.BUNDLE_MAX_ROWS
        or size > limits.BUNDLE_MAX_BYTES
        or chunks > limits.BUNDLE_MAX_CHUNKS
    ):
        raise AdminError("too_large", 413)
    return cast("Manifest", manifest)


# ---------------------------------------------------------------------------
# Transfers.
# ---------------------------------------------------------------------------


def _own(
    session: Session, transfer_id: uuid.UUID, admin_id: uuid.UUID, *, lock: bool
) -> tuple[ReleaseTransfer, bool]:
    """The caller's incoming transfer and whether it has expired; 404 for anything else."""
    query = sa.select(
        ReleaseTransfer, (ReleaseTransfer.expires_at <= sa.func.now()).label("expired")
    ).where(
        ReleaseTransfer.id == transfer_id,
        ReleaseTransfer.direction == "incoming",
        ReleaseTransfer.created_by == admin_id,
    )
    found = session.execute(query.with_for_update(of=ReleaseTransfer) if lock else query).first()
    if found is None:
        raise AdminError("not_found", 404)
    return found[0], bool(found[1])


def _manifest_chunks(manifest: Manifest) -> list[tuple[str, int, ManifestChunk]]:
    return [
        (dataset, chunk["seq"], chunk)
        for dataset in sorted(manifest["datasets"])
        for chunk in manifest["datasets"][dataset]["chunks"]
    ]


def _missing(session: Session, transfer: ReleaseTransfer) -> list[JsonDict]:
    held = set(
        session.execute(
            sa.select(ReleaseChunk.dataset, ReleaseChunk.seq).where(
                ReleaseChunk.transfer_id == transfer.id
            )
        ).tuples()
    )
    return [
        {"dataset": dataset, "seq": seq, "sha256": chunk["sha256"]}
        for dataset, seq, chunk in _manifest_chunks(cast("Manifest", transfer.manifest))
        if (dataset, seq) not in held
    ]


def _view(session: Session, transfer: ReleaseTransfer) -> TransferView:
    files = [
        TransferFile(sha256=sha, bytes=size, status=status, error=error)
        for sha, size, status, error in session.execute(
            sa.select(
                ReleaseFile.sha256,
                # A needed file has no upload yet: the plan kept the bundle row's size.
                sa.func.coalesce(ReleaseFile.bytes, CorpusUpload.bytes),
                ReleaseFile.status,
                ReleaseFile.error,
            )
            .outerjoin(CorpusUpload, CorpusUpload.id == ReleaseFile.upload_id)
            .where(ReleaseFile.transfer_id == transfer.id)
            .order_by(ReleaseFile.sha256)
        ).tuples()
    ]
    release_no = None
    if transfer.changeset_id is not None:
        release_no = session.execute(
            sa.select(ReferenceChangeset.release_no).where(
                ReferenceChangeset.id == transfer.changeset_id
            )
        ).scalar_one()
    return TransferView(
        id=transfer.id,
        status=transfer.status,
        missing_chunks=_missing(session, transfer) if transfer.status == "open" else [],
        files=files,
        changeset_id=transfer.changeset_id,
        release_no=release_no,
        expires_at=transfer.expires_at,
    )


def open_transfer(
    sm: sessionmaker[Session],
    *,
    manifest: object,
    manifest_sha256: str,
    admin_id: uuid.UUID,
    settings: Settings,
) -> TransferView:
    """Accept a staging manifest as a new ``incoming`` transfer for ``admin_id``.

    409 ``release_in_production`` outside production, before any query. The manifest must hash
    to ``manifest_sha256`` and be exactly staging's layout (422 ``invalid``); every dataset must be
    releasable here (404 ``dataset_unavailable``), at this schema version (409 ``schema_version``)
    and non-empty (422 ``empty_dataset``); totals stay inside the bundle limits (413). The same
    admin sending the same manifest again gets their open, unexpired transfer back.
    """
    _require_production(settings)
    checked = _check_manifest(manifest, manifest_sha256)
    with sm.begin() as session:
        session.execute(
            sa.delete(ReleaseTransfer).where(
                ReleaseTransfer.expires_at <= sa.func.now(), ReleaseTransfer.status != "committed"
            )
        )
        # A repeated POST (its answer lost) finds the caller's open transfer for this manifest
        # instead of starting a second one; the lock keeps two racing POSTs to one row.
        session.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"release_transfer:{admin_id}:{manifest_sha256}"},
        )
        existing = session.execute(
            sa.select(ReleaseTransfer).where(
                ReleaseTransfer.direction == "incoming",
                ReleaseTransfer.created_by == admin_id,
                ReleaseTransfer.manifest_sha256 == manifest_sha256,
                ReleaseTransfer.status == "open",  # expired ones were deleted above
            )
        ).scalar_one_or_none()
        if existing is not None:
            return _view(session, existing)
        now = session.execute(sa.select(sa.func.now())).scalar_one()
        transfer = ReleaseTransfer(
            direction="incoming",
            manifest=dict(checked),
            manifest_sha256=manifest_sha256,
            created_by=admin_id,
            created_at=now,
            expires_at=now + timedelta(seconds=limits.TRANSFER_SECONDS),
        )
        session.add(transfer)
        session.flush()
        session.refresh(transfer)
        return _view(session, transfer)


def get_transfer(
    session: Session, *, transfer_id: uuid.UUID, admin_id: uuid.UUID, settings: Settings
) -> TransferView:
    """The caller's own incoming transfer: what is still missing, its files, its release."""
    _require_production(settings)
    transfer, _ = _own(session, transfer_id, admin_id, lock=False)
    return _view(session, transfer)


def store_chunk(
    sm: sessionmaker[Session],
    *,
    transfer_id: uuid.UUID,
    dataset: DatasetId,
    seq: int,
    sha256: str,
    body: bytes,
    admin_id: uuid.UUID,
    settings: Settings,
) -> None:
    """Store one chunk exactly as the manifest names it; an identical repeat is a no-op.

    409 ``release_in_production`` then 413 for a body past the chunk limit, both before any
    query; 404 ``not_found`` for another admin's transfer or a chunk the manifest does not name;
    409 ``transfer_closed`` or ``bundle_expired``; 422 ``chunk_mismatch`` when the body's length or
    hash is not the manifest's, or differs from the chunk already stored at that seq.
    """
    _require_production(settings)
    if len(body) > limits.CHUNK_MAX_BYTES:
        raise AdminError("too_large", 413)
    digest = hashlib.sha256(body).hexdigest()
    with sm.begin() as session:
        transfer, expired = _own(session, transfer_id, admin_id, lock=True)
        if transfer.status != "open":
            raise AdminError("transfer_closed", 409)
        if expired:
            raise AdminError("bundle_expired", 409)
        manifest = cast("Manifest", transfer.manifest)
        named = {(d, s): c for d, s, c in _manifest_chunks(manifest)}.get((dataset, seq))
        if named is None:
            raise AdminError("not_found", 404)
        if not (sha256 == digest == named["sha256"] and len(body) == named["bytes"]):
            raise AdminError("chunk_mismatch", 422, dataset=dataset, seq=seq)
        session.execute(
            insert(ReleaseChunk)
            .values(transfer_id=transfer.id, dataset=dataset, seq=seq, sha256=digest, body=body)
            .on_conflict_do_nothing()
        )
        stored = session.execute(
            sa.select(ReleaseChunk.sha256).where(
                ReleaseChunk.transfer_id == transfer.id,
                ReleaseChunk.dataset == dataset,
                ReleaseChunk.seq == seq,
            )
        ).scalar_one()
        if stored != digest:
            raise AdminError("chunk_mismatch", 422, dataset=dataset, seq=seq)


def abandon(
    sm: sessionmaker[Session], *, transfer_id: uuid.UUID, admin_id: uuid.UUID, settings: Settings
) -> None:
    """Close the caller's open transfer and drop its chunks; repeating it is a no-op.

    409 ``transfer_closed`` for a committed transfer.
    """
    _require_production(settings)
    with sm.begin() as session:
        transfer, _ = _own(session, transfer_id, admin_id, lock=True)
        if transfer.status == "committed":
            raise AdminError("transfer_closed", 409)
        transfer.status = "abandoned"
        session.execute(sa.delete(ReleaseChunk).where(ReleaseChunk.transfer_id == transfer.id))


# ---------------------------------------------------------------------------
# Loading.
# ---------------------------------------------------------------------------


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            msg = f"duplicate key {key!r}"
            raise ValueError(msg)
        out[key] = value
    return out


def _no_constant(name: str) -> NoReturn:
    msg = f"{name} is not JSON"
    raise ValueError(msg)


def _parse_chunk(dataset: str, seq: int, body: bytes) -> list[JsonDict]:
    """The rows of one chunk that must be exactly ``canonical_json({dataset, seq, rows})``."""
    field = f"{dataset}.{seq}"
    try:
        parsed = json.loads(body, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    # JSONDecodeError and UnicodeDecodeError are ValueErrors; deep nesting recurses.
    except (ValueError, RecursionError) as exc:
        _refuse(field, f"Chunk is not strict JSON: {exc}")
    if (
        not isinstance(parsed, dict)
        or set(parsed) != {"dataset", "seq", "rows"}
        or parsed["dataset"] != dataset
        or parsed["seq"] != seq
        or not isinstance(parsed["rows"], list)
        or not all(isinstance(row, dict) for row in parsed["rows"])
    ):
        _refuse(field, "Chunk is not the chunk its name says.")
    try:
        canonical = canonical_json(parsed)
    except (ValueError, RecursionError):  # a number that parsed to infinity
        _refuse(field, "Chunk is not canonical JSON.")
    if canonical != body:
        _refuse(field, "Chunk is not canonical JSON.")
    return cast("list[JsonDict]", parsed["rows"])


def _check_rows(name: str, entry: ManifestDataset, rows: list[JsonDict], seqs: list[int]) -> None:
    ds = _dataset(name)
    if len(rows) != entry["count"]:
        _refuse(f"{name}.count", f"The chunks hold {len(rows)} rows, not {entry['count']}.")
    digest = hashlib.sha256("".join(content_sha256(row) for row in rows).encode()).hexdigest()
    if digest != entry["rowsSha256"]:
        _refuse(f"{name}.rowsSha256", "The rows do not have this hash.")
    seen: set[str] = set()
    for index, (row, seq) in enumerate(zip(rows, seqs, strict=True)):
        try:
            kid = key_id(ds.key(row))
        except (ValueError, KeyError, TypeError) as exc:
            _refuse(f"{name}.{seq}.{index}", f"Row has no key: {exc}")
        if kid in seen:
            _refuse(f"{name}.{seq}.{index}", "The same row is in the release twice.")
        seen.add(kid)


def load_rows(
    session: Session, transfer_id: uuid.UUID, *, deadline: Deadline | None = None
) -> dict[DatasetId, list[JsonDict]]:
    """Every row of a fully received incoming transfer, checked again from the stored bytes.

    404 ``not_found``; 409 ``transfer_incomplete{missing}``; 422 ``chunk_mismatch{dataset,seq}``
    for a stored chunk whose bytes are not the manifest's; 422 ``invalid`` for a stored manifest
    that no longer has its hash, a chunk that is not strict canonical JSON, counts or
    ``rowsSha256`` that do not recompute, a row without a key, or a key twice; 503
    ``busy_retry`` once ``deadline`` passes.
    """
    transfer = session.execute(
        sa.select(ReleaseTransfer).where(
            ReleaseTransfer.id == transfer_id, ReleaseTransfer.direction == "incoming"
        )
    ).scalar_one_or_none()
    if transfer is None:
        raise AdminError("not_found", 404)
    if manifest_sha256(cast("JsonDict", transfer.manifest)) != transfer.manifest_sha256:
        _refuse("manifestSha256", "The stored manifest no longer has its hash.")
    missing = _missing(session, transfer)
    if missing:
        raise AdminError("transfer_incomplete", 409, missing=missing)
    bodies = {
        (dataset, seq): bytes(body)
        for dataset, seq, body in session.execute(
            sa.select(ReleaseChunk.dataset, ReleaseChunk.seq, ReleaseChunk.body).where(
                ReleaseChunk.transfer_id == transfer.id
            )
        ).tuples()
    }
    manifest = cast("Manifest", transfer.manifest)
    loaded: dict[DatasetId, list[JsonDict]] = {}
    for name in sorted(manifest["datasets"]):
        entry = manifest["datasets"][name]
        rows: list[JsonDict] = []
        seqs: list[int] = []
        for chunk in entry["chunks"]:
            if deadline is not None:
                deadline.check()
            seq = chunk["seq"]
            body = bodies[(name, seq)]
            if hashlib.sha256(body).hexdigest() != chunk["sha256"]:
                raise AdminError("chunk_mismatch", 422, dataset=name, seq=seq)
            parsed = _parse_chunk(name, seq, body)
            rows.extend(parsed)
            seqs.extend([seq] * len(parsed))
        _check_rows(name, entry, rows, seqs)
        loaded[cast("DatasetId", name)] = rows
    return loaded
