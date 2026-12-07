import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from scripts.ingest_scheme_corpus import ingest

SOURCE = Path(__file__).resolve().parents[1] / "corpus/mark-schemes/0580_m19_ms_12.json"


def corpus(tmp_path: Path, files: dict[str, bytes]) -> Path:
    schemes = tmp_path / "mark-schemes"
    schemes.mkdir()
    hashes: dict[str, str] = {}
    for name, content in files.items():
        (schemes / name).write_bytes(content)
        hashes[name] = hashlib.sha256(content).hexdigest()
    (tmp_path / "manifest.json").write_text(
        json.dumps({"parser_sha": "abc123", "file_sha256": hashes})
    )
    return tmp_path / "manifest.json"


class Repository:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def store_corpus(self, scheme, *, provenance):
        self.calls.append((scheme, provenance))
        return self.result


def test_empty_manifest_fails_without_writes(tmp_path):
    manifest = corpus(tmp_path, {})
    repo = Repository(uuid4())
    for dry_run in (True, False):
        with pytest.raises(ValueError, match=r"file_sha256.*empty"):
            ingest(manifest, repo, dry_run=dry_run)
    assert not repo.calls


def test_dry_run_validates_without_writing(tmp_path):
    manifest = corpus(tmp_path, {"valid.json": SOURCE.read_bytes(), "invalid.json": b"{}"})
    repo = Repository(uuid4())
    report = ingest(manifest, repo, dry_run=True)
    assert (report.planned, report.invalid, report.skipped, report.stored) == (1, 1, 0, 0)
    assert not repo.calls


def test_store_and_unknown_subject_reported(tmp_path):
    manifest = corpus(tmp_path, {"valid.json": SOURCE.read_bytes()})
    repo = Repository(uuid4())
    report = ingest(manifest, repo, dry_run=False)
    assert report.stored == 1
    assert repo.calls[0][1] == "corpus:abc123"
    repo = Repository(None)
    assert ingest(manifest, repo, dry_run=False).skipped == 1


def test_manifest_digest_mismatch_and_missing_file_are_invalid(tmp_path):
    manifest = corpus(
        tmp_path, {"changed.json": SOURCE.read_bytes(), "missing.json": SOURCE.read_bytes()}
    )
    (tmp_path / "mark-schemes/changed.json").write_bytes(b"{}")
    (tmp_path / "mark-schemes/missing.json").unlink()
    repo = Repository(uuid4())
    report = ingest(manifest, repo, dry_run=False)
    assert report.invalid == 2
    assert not repo.calls


def test_invalid_late_entry_prevents_all_writes(tmp_path):
    manifest = corpus(tmp_path, {"a-valid.json": SOURCE.read_bytes(), "z-invalid.json": b"{}"})
    repo = Repository(uuid4())
    report = ingest(manifest, repo, dry_run=False)
    assert report.invalid == 1
    assert report.stored == 0
    assert not repo.calls


def test_skipped_causes_cli_failure(tmp_path, monkeypatch, capsys):
    from lemely.db import scheme_corpus_repo, session
    from scripts import ingest_scheme_corpus

    manifest = corpus(tmp_path, {"valid.json": SOURCE.read_bytes()})
    monkeypatch.setattr(session, "get_sessionmaker", lambda: None)
    monkeypatch.setattr(scheme_corpus_repo, "SchemeCorpusRepository", lambda _: Repository(None))
    monkeypatch.setattr("sys.argv", ["ingest", "--manifest", str(manifest)])
    assert ingest_scheme_corpus.main() == 1
    assert "skipped=1" in capsys.readouterr().out


def test_rejects_paths_outside_corpus(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"parser_sha": "abc", "file_sha256": {"../outside.json": "0" * 64}})
    )
    report = ingest(manifest, Repository(uuid4()), dry_run=True)
    assert report.invalid == 1
