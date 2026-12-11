"""Lookup of expected question-paper page counts."""

from __future__ import annotations

import json
from pathlib import Path

import lemely.io.question_paper_pages as qpp

_DATA = Path(qpp.__file__).resolve().parent.parent / "data" / "question_paper_pages.json"


def _first_row() -> dict:
    return json.loads(_DATA.read_text())["papers"][0]


def test_hit_returns_total_pages() -> None:
    r = _first_row()
    got = qpp.expected_pages(
        r["subject_code"], r["paper_number"], r["variant"], r["session"], r["year"]
    )
    assert got == r["total_pages"]
    assert isinstance(got, int)


def test_miss_returns_none() -> None:
    assert qpp.expected_pages("0580", 2, 2, "May/June", 1999) is None
    assert qpp.expected_pages("9999", 1, 1, "May/June", 2023) is None
    assert qpp.expected_pages("0580", 2, 2, "Specimen", 2023) is None


def test_paper_pages_exposes_blank_count() -> None:
    r = _first_row()
    got = qpp.paper_pages(
        r["subject_code"], r["paper_number"], r["variant"], r["session"], r["year"]
    )
    assert got is not None
    assert got.blank_pages == r["blank_pages"]
    assert 0 <= got.blank_pages < got.total_pages


def test_data_file_is_plausible_and_unique() -> None:
    rows = json.loads(_DATA.read_text())["papers"]
    keys = [
        (r["subject_code"], r["paper_number"], r["variant"], r["session"], r["year"]) for r in rows
    ]
    assert len(keys) == len(set(keys))
    assert all(4 <= r["total_pages"] <= 40 for r in rows)


def test_committed_json_files_are_valid_json() -> None:
    root = _DATA.parent.parent.parent
    manifest = json.loads((root / "corpus" / "question-papers" / "manifest.json").read_text())
    # Every page-count row is one question paper in the manifest, with the same page counts. A
    # question paper may be added before its mark scheme, so the manifest need not hold an "ms"
    # entry for every row.
    letters = {"Feb/Mar": "m", "May/June": "s", "Oct/Nov": "w"}
    qp = {e["filename"]: e for e in manifest["papers"] if e["kind"] == "qp"}
    rows = json.loads(_DATA.read_text())["papers"]
    assert len(qp) == len(rows)
    for r in rows:
        name = (
            f"{r['subject_code']}_{letters[r['session']]}{r['year'] % 100:02d}"
            f"_qp_{r['paper_number']}{r['variant']}.pdf"
        )
        entry = qp[name]
        assert (entry["pages"], entry["blank_pages"]) == (r["total_pages"], r["blank_pages"])
