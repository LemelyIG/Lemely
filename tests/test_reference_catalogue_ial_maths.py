"""The Pearson Edexcel International Advanced Level Mathematics unit catalogue import files.

IAL Mathematics, Further Mathematics and Pure Mathematics are one unitised specification
(Issue 3, April 2019) of 14 units. Each unit is its own entry and its own paper reference
(``WMA11/01``), with its own grade boundaries, so each unit is a catalogue subject of its own:
one paper of 1 hour 30 minutes and 75 marks, and the unit's content tree as printed.

The unit codes and section counts below were read off the specification on
qualifications.pearson.com (Appendix 1: Codes, and each unit's content), not recalled.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin.imports import preview_import
from tests.reference_admin_db import engine, sm  # noqa: F401 -- pytest fixtures, imported by name

CATALOGUE = Path(__file__).resolve().parents[1] / "reference" / "catalogue"
SPEC_HOST = "https://qualifications.pearson.com/"

# Unit code: (unit label, title, qualification level, subtopics per section).
# The level is the unit's own: the units that make up an International AS (P1, P2, FP1, M1,
# S1, D1) read as AS-Level, and the rest as A-Level. The legacy specification labelled the
# same split IAS and IA2.
UNITS: dict[str, tuple[str, str, str, dict[str, int]]] = {
    "WMA11": ("P1", "Pure Mathematics 1", "as_level", {"1": 12, "2": 2, "3": 3, "4": 3, "5": 2}),
    "WMA12": (
        "P2",
        "Pure Mathematics 2",
        "as_level",
        {"1": 3, "2": 1, "3": 1, "4": 5, "5": 3, "6": 2, "7": 1, "8": 3},
    ),
    "WMA13": (
        "P3",
        "Pure Mathematics 3",
        "a_level",
        {"1": 4, "2": 3, "3": 3, "4": 4, "5": 2, "6": 2},
    ),
    "WMA14": (
        "P4",
        "Pure Mathematics 4",
        "a_level",
        {"1": 1, "2": 1, "3": 1, "4": 1, "5": 2, "6": 5, "7": 7},
    ),
    "WFM01": (
        "FP1",
        "Further Pure Mathematics 1",
        "as_level",
        {"1": 6, "2": 3, "3": 1, "4": 4, "5": 5, "6": 4, "7": 1, "8": 1},
    ),
    # The specification numbers both polar statements 7.1; the second is 7.2 here.
    "WFM02": (
        "FP2",
        "Further Pure Mathematics 2",
        "a_level",
        {"1": 1, "2": 1, "3": 4, "4": 3, "5": 2, "6": 4, "7": 2},
    ),
    "WFM03": (
        "FP3",
        "Further Pure Mathematics 3",
        "a_level",
        {"1": 2, "2": 4, "3": 2, "4": 6, "5": 3, "6": 8},
    ),
    "WME01": ("M1", "Mechanics 1", "as_level", {"1": 1, "2": 2, "3": 1, "4": 4, "5": 3, "6": 1}),
    "WME02": ("M2", "Mechanics 2", "a_level", {"1": 4, "2": 3, "3": 1, "4": 3, "5": 2}),
    "WME03": ("M3", "Mechanics 3", "a_level", {"1": 1, "2": 2, "3": 3, "4": 4, "5": 2}),
    # The specification numbers the Normal distribution statement 5.1 under section 6; 6.1 here.
    "WST01": ("S1", "Statistics 1", "as_level", {"1": 1, "2": 4, "3": 4, "4": 3, "5": 4, "6": 1}),
    "WST02": ("S2", "Statistics 2", "a_level", {"1": 3, "2": 5, "3": 2, "4": 6}),
    "WST03": ("S3", "Statistics 3", "a_level", {"1": 1, "2": 2, "3": 8, "4": 2, "5": 2}),
    "WDM11": ("D1", "Decision Mathematics 1", "as_level", {"1": 2, "2": 2, "3": 4, "4": 4, "5": 3}),
}

#: Terms that match inside ordinary words ("ratio" in "operation", "det" in "determine",
#: "ab" in "about"), so they would score a topic for questions that never mention it.
BANNED_TERMS = {"ratio", "sin", "cos", "tan", "gram", "grams", "am", "set", "det", "ab", "k", "z"}


def _rows(code: str) -> list[dict[str, Any]]:
    rows = json.loads((CATALOGUE / f"{code}.json").read_text(encoding="utf-8"))
    assert isinstance(rows, list)
    return rows


def _of(code: str, kind: str) -> list[dict[str, Any]]:
    return [r for r in _rows(code) if r["kind"] == kind]


@pytest.mark.parametrize("code", UNITS)
def test_subject_row(code: str) -> None:
    label, title, level, _ = UNITS[code]
    (subject,) = _of(code, "subject")
    assert subject["code"] == code
    assert subject["name"] == f"IAL {title} ({label})"
    assert subject["board"] == "edexcel"
    assert subject["active"] is False  # an admin switches a subject on, never an import
    assert subject["qualificationLevel"] == level
    assert subject["syllabusVersion"] == "2018 Issue 3"
    assert subject["sourceUrl"].startswith(SPEC_HOST)


@pytest.mark.parametrize("code", UNITS)
def test_one_paper_of_ninety_minutes_and_seventy_five_marks(code: str) -> None:
    label, title, _, _ = UNITS[code]
    (paper,) = _of(code, "paper")
    assert paper["board"] == "edexcel"
    assert paper["subjectCode"] == code
    assert paper["paperNumber"] == 1  # printed as /01
    assert paper["name"] == f"{label}: {title} ({code}/01)"
    assert paper["durationMinutes"] == 90
    assert paper["totalMarks"] == 75
    assert paper["practical"] is False
    assert paper["tier"] is None  # IAL units are not tiered
    assert paper["sourceDocument"]
    assert paper["sourceUrl"].startswith(SPEC_HOST)
    assert paper["syllabusVersion"] == "2018 Issue 3"


def test_every_unit_of_the_specification_has_a_file_and_no_other_ial_file_exists() -> None:
    ial = {p.stem for p in CATALOGUE.glob("W*.json")}
    assert ial == set(UNITS)


@pytest.mark.parametrize("code", UNITS)
def test_topic_tree_is_closed_and_complete(code: str) -> None:
    counts = UNITS[code][3]
    topics = _of(code, "topic")
    codes = [t["code"] for t in topics]
    assert not [c for c, n in Counter(codes).items() if n > 1]
    assert [c for c in codes if "." not in c] == list(counts)
    for t in topics:
        assert t["board"] == "edexcel"
        assert t["subjectCode"] == code
        assert t["name"].strip()
        if "." in t["code"]:
            assert t["parentCode"] == t["code"].split(".")[0]
        else:
            assert t["parentCode"] is None
    for parent, count in counts.items():
        children = [c for c in codes if c.startswith(parent + ".")]
        assert children == [f"{parent}.{n}" for n in range(1, count + 1)], (code, parent)


@pytest.mark.parametrize("code", UNITS)
def test_leaves_have_matching_vocabulary_and_parents_have_none(code: str) -> None:
    topics = _of(code, "topic")
    parents = {t["parentCode"] for t in topics if t["parentCode"] is not None}
    for t in topics:
        where = (code, t["code"])
        if t["code"] in parents:
            assert t["strong"] == [] and t["keywords"] == [], where
            continue
        assert 3 <= len(t["keywords"]) <= 8, where
        assert 1 <= len(t["strong"]) <= 4, where
        for term in [*t["strong"], *t["keywords"]]:
            assert term == term.strip().lower() and "-" not in term, (where, term)
            assert term.isascii(), (where, term)  # matched against flattened ASCII text
            assert term not in BANNED_TERMS, (where, term)
            assert len(term) >= 3, (where, term)
        assert not set(t["strong"]) & set(t["keywords"]), where
        assert len(set(t["strong"])) == len(t["strong"]), where


@pytest.mark.parametrize("code", UNITS)
def test_no_strong_term_sits_inside_another_parents_strong_term(code: str) -> None:
    """Both hit on the longer phrase, tie at three each and the question abstains."""
    leaves = [t for t in _of(code, "topic") if t["parentCode"] is not None]
    for a in leaves:
        for b in leaves:
            if a["parentCode"] == b["parentCode"]:
                continue
            for term in a["strong"]:
                for other in b["strong"]:
                    assert term not in other, (code, a["code"], term, b["code"], other)


def test_preview_import_has_no_blocking_issues(sm: sessionmaker[Session]) -> None:  # noqa: F811
    for code in UNITS:
        with sm() as session:
            preview = preview_import(
                session,
                dataset="catalogue",
                format="json",
                content=(CATALOGUE / f"{code}.json").read_text(encoding="utf-8"),
            )
        assert [i for i in preview.issues if i.level == "error"] == [], code
        assert preview.counts == {"added": len(_rows(code)), "changed": 0, "unchanged": 0}, code
