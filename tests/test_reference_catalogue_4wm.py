"""The 4WM (Pearson Edexcel International GCSE Mathematics A, modular) catalogue import file.

It must pass the admin console's own preview, and its shape must match the specification:
two units (each sat at Foundation or Higher), and the 4MA1 content tree, because the modular
specification takes its content from 4MA1 and keeps its numbering (6 topics, 39 subtopics).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin.imports import preview_import
from tests.reference_admin_db import engine, sm  # noqa: F401 -- pytest fixtures, imported by name

CATALOGUE = Path(__file__).resolve().parents[1] / "reference" / "catalogue"
FILE = CATALOGUE / "4WM.json"
LINEAR_FILE = CATALOGUE / "4MA1.json"

SPEC_HOST = "https://qualifications.pearson.com/"

# The numbered subtopics of the content, by topic. 2.5, 3.2, 3.4 and 5.1 are Higher only,
# but a topic row has no tier, so they sit in the one tree.
SUBTOPIC_COUNTS = {"1": 11, "2": 8, "3": 4, "4": 11, "5": 2, "6": 3}


def _load(path: Path) -> list[dict[str, Any]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(rows, list)
    return rows


def _rows() -> list[dict[str, Any]]:
    return _load(FILE)


def _of(kind: str) -> list[dict[str, Any]]:
    return [r for r in _rows() if r["kind"] == kind]


def test_subject_row() -> None:
    (subject,) = _of("subject")
    assert subject["code"] == "4WM"
    assert subject["name"] == "Mathematics A (modular)"
    assert subject["board"] == "edexcel"
    assert subject["active"] is False  # an admin switches a subject on, never an import
    assert subject["qualificationLevel"] == "igcse"
    assert subject["syllabusVersion"]
    assert subject["sourceUrl"].startswith(SPEC_HOST)


def test_two_units_each_two_hours_and_one_hundred_marks() -> None:
    papers = _of("paper")
    by_number = {p["paperNumber"]: p for p in papers}
    assert sorted(by_number) == [1, 2]
    for paper in papers:
        assert paper["board"] == "edexcel"
        assert paper["subjectCode"] == "4WM"
        assert paper["durationMinutes"] == 120
        assert paper["totalMarks"] == 100
        assert paper["practical"] is False
        # The tier column only holds core and extended; Foundation and Higher are told apart
        # by paper variant, so one row serves both tiers of the unit.
        assert paper["tier"] is None
        assert paper["sourceDocument"]
        assert paper["sourceUrl"].startswith(SPEC_HOST)
        assert paper["syllabusVersion"]
    assert by_number[1]["name"] == "Unit 1 (Foundation or Higher)"
    assert by_number[2]["name"] == "Unit 2 (Foundation or Higher)"


def test_topic_tree_is_closed_and_complete() -> None:
    topics = _of("topic")
    codes = [t["code"] for t in topics]
    assert not [c for c, n in Counter(codes).items() if n > 1]
    assert {c for c in codes if "." not in c} == set(SUBTOPIC_COUNTS)
    code_set = set(codes)
    parents = {t["parentCode"] for t in topics if t["parentCode"] is not None}
    assert parents <= code_set
    for t in topics:
        assert t["board"] == "edexcel"
        assert t["subjectCode"] == "4WM"
        assert t["name"].strip()
        if "." in t["code"]:
            assert t["parentCode"] == t["code"].split(".")[0]
        else:
            assert t["parentCode"] is None
    for parent, count in SUBTOPIC_COUNTS.items():
        children = sorted(
            (c for c in codes if c.startswith(parent + ".")), key=lambda c: int(c.split(".")[1])
        )
        assert children == [f"{parent}.{n}" for n in range(1, count + 1)], parent


def test_topic_rows_match_the_linear_4ma1_rows() -> None:
    """The modular content is selected from 4MA1, so its topic rows are 4MA1's, re-keyed."""
    linear = [r for r in _load(LINEAR_FILE) if r["kind"] == "topic"]
    modular = _of("topic")
    assert modular == [{**r, "subjectCode": "4WM"} for r in linear]


def test_leaves_have_matching_vocabulary_and_parents_have_none() -> None:
    topics = _of("topic")
    parents = {t["parentCode"] for t in topics if t["parentCode"] is not None}
    for t in topics:
        if t["code"] in parents:
            assert t["strong"] == [] and t["keywords"] == [], t["code"]
            continue
        assert 3 <= len(t["keywords"]) <= 8, t["code"]
        assert 2 <= len(t["strong"]) <= 4, t["code"]
        for term in [*t["strong"], *t["keywords"]]:
            assert term == term.strip().lower() and "-" not in term, (t["code"], term)
        assert not set(t["strong"]) & set(t["keywords"]), t["code"]


def test_no_term_hides_inside_a_common_word() -> None:
    """A bare ``ratio``, ``sin`` or ``gram`` matches "operation", "single" and "diagram"."""
    banned = {"ratio", "sin", "cos", "tan", "gram", "grams", "am", "set"}
    for t in _of("topic"):
        for term in [*t["strong"], *t["keywords"]]:
            assert term not in banned, (t["code"], term)


# Strong terms that read as generic once the subject is whole. A strong hit is worth three, so each
# of these either sits inside a longer strong phrase of another parent or turns up in questions of
# every topic, and either way the question straddles two parents and goes untagged.
GENERIC_STRONG_TERMS = {
    "density",  # inside 6.1's "frequency density"
    "give a reason",  # Pearson adds it to statistics, probability and algebra questions
    "give reasons",
    "ratio of",  # inside 4.11's "ratio of the areas" and "ratio of the volumes"
    "factor of",  # inside "scale factor of 2" and "highest common factor of"
}


def test_no_strong_term_is_a_generic_fragment() -> None:
    for t in _of("topic"):
        for term in t["strong"]:
            assert term not in GENERIC_STRONG_TERMS, (t["code"], term)


def test_no_strong_term_sits_inside_another_parents_strong_term() -> None:
    """Both hit on the longer phrase, tie at three each and the question abstains."""
    leaves = [t for t in _of("topic") if t["parentCode"] is not None]
    for a in leaves:
        for b in leaves:
            if a["parentCode"] == b["parentCode"]:
                continue
            for term in a["strong"]:
                for other in b["strong"]:
                    assert term not in other, (a["code"], term, b["code"], other)


def test_preview_import_has_no_blocking_issues(sm: sessionmaker[Session]) -> None:  # noqa: F811
    with sm() as session:
        preview = preview_import(
            session, dataset="catalogue", format="json", content=FILE.read_text(encoding="utf-8")
        )
    assert [i for i in preview.issues if i.level == "error"] == []
    assert preview.counts == {"added": len(_rows()), "changed": 0, "unchanged": 0}
