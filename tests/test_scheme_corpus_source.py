"""One corpus file's checks, shared by the ingest script and the mark-schemes automation."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest

from lemely.reference_admin import limits
from lemely.reference_admin.sources.scheme_corpus import Manifest, load_manifest, read_scheme
from tests.test_ingest_scheme_corpus import SOURCE, corpus

if TYPE_CHECKING:
    from pathlib import Path


def _with_entry(tmp_path: Path, name: str, data: bytes) -> Manifest:
    manifest = load_manifest(corpus(tmp_path, {"inside.json": SOURCE.read_bytes()}))
    files = {**manifest.files, name: hashlib.sha256(data).hexdigest()}
    return Manifest(manifest.path, manifest.sha256, manifest.parser_sha, files)


def test_a_real_file_outside_the_corpus_is_refused(tmp_path: Path) -> None:
    data = SOURCE.read_bytes()
    (tmp_path / "outside.json").write_bytes(data)
    manifest = _with_entry(tmp_path, "../outside.json", data)
    with pytest.raises(ValueError, match=r"basename|outside"):
        read_scheme(manifest, "../outside.json")


def test_a_symlink_out_of_the_corpus_is_refused(tmp_path: Path) -> None:
    data = SOURCE.read_bytes()
    (tmp_path / "outside.json").write_bytes(data)
    manifest = _with_entry(tmp_path, "link.json", data)
    (tmp_path / "mark-schemes/link.json").symlink_to(tmp_path / "outside.json")
    with pytest.raises(ValueError, match="outside corpus directory"):
        read_scheme(manifest, "link.json")


def test_a_name_that_is_not_a_basename_is_refused(tmp_path: Path) -> None:
    # Resolves inside the corpus, so only the basename rule refuses it.
    manifest = _with_entry(tmp_path, "./inside.json", SOURCE.read_bytes())
    with pytest.raises(ValueError, match="basename"):
        read_scheme(manifest, "./inside.json")


def test_a_file_over_the_json_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = load_manifest(corpus(tmp_path, {"big.json": SOURCE.read_bytes()}))
    monkeypatch.setattr(limits, "FETCH_JSON_MAX_BYTES", len(SOURCE.read_bytes()) - 1)
    with pytest.raises(ValueError, match="size limit"):
        read_scheme(manifest, "big.json")
