"""``sync_scheme_manifest`` only adds: it never edits what the manifest already lists."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from lemely.reference_admin.sources.scheme_corpus import load_manifest, read_scheme
from scripts.sync_scheme_manifest import main, sync
from tests.corpus_fixtures import build_corpus, march_2019, scheme_bytes

if TYPE_CHECKING:
    from pathlib import Path

SHA = "f" * 40


def add_new_scheme(corpus: Path, series: str = "s19", paper: int = 1, variant: int = 1) -> str:
    name = f"0580_{series}_ms_{paper}{variant}.json"
    (corpus / "mark-schemes" / name).write_bytes(scheme_bytes("0580", series, paper, variant))
    return name


def run(corpus: Path, method: str = "det") -> None:
    sync(corpus, parser_sha=SHA, method=method, added_on="2026-12-08")


def test_new_files_are_added_and_existing_digests_stay(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    before = json.loads((corpus / "manifest.json").read_text())
    name = add_new_scheme(corpus)
    run(corpus)
    after = json.loads((corpus / "manifest.json").read_text())
    assert all(after["file_sha256"][k] == v for k, v in before["file_sha256"].items())
    assert sorted(after["file_sha256"]) == list(after["file_sha256"])
    assert set(after["file_sha256"]) - set(before["file_sha256"]) == {name}
    assert after["totals"] == before["totals"]
    assert after["parser_sha"] == before["parser_sha"]
    record = after["additions"][0]
    assert record["files"] == [name]
    assert record["parser_sha"] == SHA
    assert record["method"] == "det"
    manifest = load_manifest(corpus / "manifest.json")
    assert read_scheme(manifest, name).metadata.paper_number == 1


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    add_new_scheme(corpus)
    run(corpus)
    first = (corpus / "manifest.json").read_bytes()
    run(corpus)
    assert (corpus / "manifest.json").read_bytes() == first


def test_each_batch_gets_its_own_record(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    add_new_scheme(corpus, "s19", 1, 1)
    run(corpus)
    add_new_scheme(corpus, "s19", 2, 1)
    run(corpus, "fin4-offline")
    records = json.loads((corpus / "manifest.json").read_text())["additions"]
    assert [r["method"] for r in records] == ["det", "fin4-offline"]


def test_an_edited_listed_scheme_is_refused(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    add_new_scheme(corpus)
    target = corpus / "mark-schemes" / "0580_m19_ms_12.json"
    target.write_bytes(target.read_bytes().replace(b"Mathematics", b"Maths", 1))
    before = (corpus / "manifest.json").read_bytes()
    with pytest.raises(ValueError, match=r"0580_m19_ms_12\.json: changed since it was listed"):
        run(corpus)
    assert (corpus / "manifest.json").read_bytes() == before


def test_a_listed_scheme_that_vanished_is_refused(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_12.json").unlink()
    with pytest.raises(ValueError, match="listed but missing"):
        run(corpus)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"{}\n", "not a MarkScheme"),
        (None, "must end with exactly one newline"),
        (b"not json\n", "not a MarkScheme"),
    ],
)
def test_a_bad_new_file_is_refused(tmp_path: Path, content: bytes | None, message: str) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    name = add_new_scheme(corpus)
    path = corpus / "mark-schemes" / name
    path.write_bytes(path.read_bytes().rstrip(b"\n") if content is None else content)
    with pytest.raises(ValueError, match=message):
        run(corpus)


def test_a_new_file_naming_another_paper_is_refused(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_s19_ms_11.json").write_bytes(scheme_bytes("0580", "s19", 2, 1))
    with pytest.raises(ValueError, match="does not match the filename"):
        run(corpus)


def test_a_misnamed_new_file_is_refused(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "notes.json").write_bytes(b"{}\n")
    with pytest.raises(ValueError, match="name is not"):
        run(corpus)


def test_cli_reports_a_refusal_with_exit_2(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_12.json").unlink()
    argv = ["--corpus-dir", str(corpus), "--parser-sha", SHA, "--method", "det"]
    assert main(argv) == 2


def test_postprocess_steps_are_recorded_only_when_given(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    add_new_scheme(corpus, "s19", 1, 1)
    run(corpus)
    add_new_scheme(corpus, "s19", 2, 1)
    sync(
        corpus,
        parser_sha=SHA,
        method="fin4-offline",
        added_on="2026-12-09",
        postprocess=["strip_printed_principles"],
    )
    first, second = json.loads((corpus / "manifest.json").read_text())["additions"]
    assert "postprocess" not in first
    assert second["postprocess"] == ["strip_printed_principles"]
