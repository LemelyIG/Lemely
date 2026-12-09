"""``corpus_pdf_provenance`` adds provenance for new PDFs and leaves old entries alone."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pymupdf
import pytest

from scripts import corpus_pdf_provenance as prov
from tests.corpus_fixtures import build_corpus, scheme_bytes

if TYPE_CHECKING:
    from pathlib import Path

SOURCE = {"url": "https://example.invalid/x.pdf", "fetched_at": "2026-12-08T10:00:00+00:00"}


def pdf(path: Path, pages: int) -> None:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    path.write_bytes(doc.tobytes())


def corpus_with_one_new_scheme(tmp_path: Path) -> tuple[Path, Path, dict[str, dict[str, str]]]:
    corpus = build_corpus(tmp_path, [("0580", "m19", 1, 2), ("0580", "m19", 3, 2)])
    (corpus / "mark-schemes" / "0580_m19_ms_22.json").write_bytes(scheme_bytes("0580", "m19", 2, 2))
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    pdf(pdfs / "0580_m19_qp_22.pdf", 12)
    pdf(pdfs / "0580_m19_ms_22.pdf", 3)
    return corpus, pdfs, {"0580_m19_qp_22.pdf": SOURCE, "0580_m19_ms_22.pdf": SOURCE}


def add(corpus: Path, pdfs: Path, sources: dict[str, dict[str, str]]) -> list[str]:
    stems = prov.target_stems(corpus / "mark-schemes", ["0580"], [])
    pages = corpus.parent / "lemely" / "data" / "question_paper_pages.json"
    return prov.add(corpus, pages, stems, [pdfs], sources)


def test_new_entries_are_merged_in_order_and_old_ones_are_untouched(tmp_path: Path) -> None:
    corpus, pdfs, sources = corpus_with_one_new_scheme(tmp_path)
    manifest = corpus / "question-papers" / "manifest.json"
    old = json.loads(manifest.read_text())["papers"]
    pages = tmp_path / "lemely" / "data" / "question_paper_pages.json"
    old_rows = json.loads(pages.read_text())["papers"]
    assert add(corpus, pdfs, sources) == ["0580_m19_qp_22.pdf", "0580_m19_ms_22.pdf"]
    new = json.loads(manifest.read_text())["papers"]
    assert [e for e in new if e in old] == old
    assert [e["filename"] for e in new] == [
        "0580_m19_qp_12.pdf",
        "0580_m19_ms_12.pdf",
        "0580_m19_qp_22.pdf",
        "0580_m19_ms_22.pdf",
        "0580_m19_qp_32.pdf",
        "0580_m19_ms_32.pdf",
    ]
    entry = new[2]
    assert (entry["pages"], entry["blank_pages"], entry["session"], entry["year"]) == (
        12,
        0,
        "Feb/Mar",
        2019,
    )
    assert entry["url"] == SOURCE["url"]
    assert len(entry["sha256"]) == 64
    rows = json.loads(pages.read_text())["papers"]
    assert [r for r in rows if r in old_rows] == old_rows
    assert [r["paper_number"] for r in rows] == [1, 2, 3]
    assert rows[1]["total_pages"] == 12


def test_a_second_run_adds_nothing_and_rewrites_nothing(tmp_path: Path) -> None:
    corpus, pdfs, sources = corpus_with_one_new_scheme(tmp_path)
    add(corpus, pdfs, sources)
    manifest = corpus / "question-papers" / "manifest.json"
    first = manifest.read_bytes()
    assert add(corpus, pdfs, sources) == []
    assert manifest.read_bytes() == first


def test_a_missing_pdf_or_source_stops_everything(tmp_path: Path) -> None:
    corpus, pdfs, sources = corpus_with_one_new_scheme(tmp_path)
    manifest = corpus / "question-papers" / "manifest.json"
    before = manifest.read_bytes()
    (pdfs / "0580_m19_ms_22.pdf").unlink()
    with pytest.raises(ValueError, match=r"0580_m19_ms_22\.pdf: no PDF"):
        add(corpus, pdfs, sources)
    pdf(pdfs / "0580_m19_ms_22.pdf", 3)
    with pytest.raises(ValueError, match="no entry in --sources"):
        add(corpus, pdfs, {"0580_m19_qp_22.pdf": SOURCE})
    assert manifest.read_bytes() == before


def test_a_truncated_pdf_is_refused(tmp_path: Path) -> None:
    corpus, pdfs, sources = corpus_with_one_new_scheme(tmp_path)
    (pdfs / "0580_m19_qp_22.pdf").write_bytes(b"%PDF-1.4 broken")
    with pytest.raises(ValueError, match="truncated"):
        add(corpus, pdfs, sources)


def test_a_paper_with_a_pdf_but_no_scheme_can_be_named(tmp_path: Path) -> None:
    corpus, pdfs, sources = corpus_with_one_new_scheme(tmp_path)
    (corpus / "mark-schemes" / "0580_m19_ms_22.json").unlink()
    pdf(pdfs / "0580_m19_qp_42.pdf", 12)
    sources["0580_m19_qp_42.pdf"] = SOURCE
    stems = prov.target_stems(corpus / "mark-schemes", [], ["0580_m19_qp_42"])
    pages = tmp_path / "lemely" / "data" / "question_paper_pages.json"
    assert prov.add(corpus, pages, stems, [pdfs], sources) == ["0580_m19_qp_42.pdf"]
    names = [
        e["filename"]
        for e in json.loads((corpus / "question-papers" / "manifest.json").read_text())["papers"]
    ]
    assert names[-1] == "0580_m19_qp_42.pdf"


def test_the_committed_manifest_is_in_the_order_the_script_writes() -> None:
    root = prov.REPO_ROOT / "corpus" / "question-papers" / "manifest.json"
    body = json.loads(root.read_text())
    assert prov._dump(body) == root.read_text()
    keys = [prov._entry_key(e["filename"]) for e in body["papers"]]
    assert keys == sorted(keys)
