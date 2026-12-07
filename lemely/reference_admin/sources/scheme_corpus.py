"""The bundled mark-scheme corpus: its manifest, one file's checks and the draft it becomes.

Shared by ``scripts/ingest_scheme_corpus.py`` and the mark-schemes automation (A12), so both
refuse the same files: a name that is not a basename, a path outside ``mark-schemes/``, bytes
that do not match the manifest's SHA-256, more than 10 MiB, or JSON that is not a ``MarkScheme``.
Reading the corpus never touches the network or the database.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import PurePath
from typing import TYPE_CHECKING

from lemely.core.loose_schemas import MarkScheme
from lemely.db.scheme_corpus_repo import _console_key, _identity_from
from lemely.reference_admin import limits
from lemely.reference_admin.automations.types import Candidate
from lemely.reference_admin.types import Change

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from lemely.reference_admin.types import DatasetId

DATASET: DatasetId = "mark_schemes"
SCHEME_DIR = "mark-schemes"


@dataclass(frozen=True)
class Manifest:
    """A parsed ``corpus/manifest.json``. ``sha256`` is the digest of its exact bytes."""

    path: Path
    sha256: str
    parser_sha: str
    files: Mapping[str, object]  # filename -> expected SHA-256 (checked per file)

    @property
    def scheme_dir(self) -> Path:
        return (self.path.parent / SCHEME_DIR).resolve()

    @property
    def names(self) -> list[str]:
        """Filenames in the order every reader walks them."""
        return sorted(self.files)

    @property
    def provenance(self) -> str:
        return f"corpus:{self.parser_sha}"


def _read_capped(path: Path) -> bytes:
    with path.open("rb") as handle:
        data = handle.read(limits.FETCH_JSON_MAX_BYTES + 1)
    if len(data) > limits.FETCH_JSON_MAX_BYTES:
        msg = "file exceeds the JSON size limit"
        raise ValueError(msg)
    return data


def load_manifest(path: Path) -> Manifest:
    """Read and check the manifest's shape; raises ``OSError`` or ``ValueError``."""
    data = _read_capped(path)
    body = json.loads(data)
    if not isinstance(body, dict) or not isinstance(body.get("file_sha256"), dict):
        msg = "manifest must contain a file_sha256 mapping"
        raise ValueError(msg)
    if not body["file_sha256"]:
        msg = "manifest file_sha256 mapping is empty"
        raise ValueError(msg)
    parser_sha = body.get("parser_sha")
    if not isinstance(parser_sha, str) or not parser_sha.strip():
        msg = "manifest must contain parser_sha"
        raise ValueError(msg)
    return Manifest(path, hashlib.sha256(data).hexdigest(), parser_sha, body["file_sha256"])


def read_scheme(manifest: Manifest, filename: str) -> MarkScheme:
    """One corpus file, checked; raises ``OSError``, ``ValueError`` or ``ValidationError``."""
    if PurePath(filename).name != filename:
        msg = "filename must be a basename"
        raise ValueError(msg)
    scheme_dir = manifest.scheme_dir
    path = (scheme_dir / filename).resolve()
    if path.parent != scheme_dir:
        msg = "file resolves outside corpus directory"
        raise ValueError(msg)
    data = _read_capped(path)
    digest = manifest.files.get(filename)
    if not isinstance(digest, str) or hashlib.sha256(data).hexdigest() != digest:
        msg = "SHA-256 mismatch"
        raise ValueError(msg)
    return MarkScheme.model_validate_json(data)


def scheme_change(scheme: MarkScheme) -> Change:
    """The registry upsert of ``scheme``: the console's key, mark, scheme, no source document."""
    identity = _identity_from(scheme.metadata)
    if identity is None:  # every SessionMonth label maps; kept total like the repository
        msg = "unknown session month"
        raise ValueError(msg)
    key = _console_key(identity)
    payload = {
        **key,
        "maximumMark": scheme.metadata.maximum_mark,
        "scheme": scheme.model_dump(mode="json"),
        "sourceDocument": None,
    }
    return Change(DATASET, key, "upsert", payload)


def scheme_candidate(manifest: Manifest, filename: str, scheme: MarkScheme) -> Candidate:
    return Candidate(scheme_change(scheme), f"{manifest.provenance}/{filename}")
