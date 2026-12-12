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
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.topics import SyllabusTaxonomy, TopicNode, classify, is_writable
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

#: Phrases common to questions of many sections of one unit. As a strong term each one
#: writes a confident wrong topic: "find the probability that" is in nearly every S1
#: question, "in equilibrium" in every statics and moments question.
GENERIC_STRONG = {
    "algorithm",
    "at random",
    "evaluate",
    "force of magnitude",
    "hence",
    "hence find the exact value of",
    "in equilibrium",
    "in the interval",
    "mean",
    "mean and variance",
    "on the point of",
    "passes through the point",
    "probability that",
    "prove that",
    "random variable x",
    "resting with",
    "show that",
    "simplest form",
    "single fraction",
    "standard deviation",
    "transforms the differential equation",
    "using the substitution",
    "variance",
}

#: Notation the classifier never sees. Question text reaches it with Unicode superscripts
#: and subscripts, which NFKC folds to plain digits and letters ("x²" to "x2", "H₀" to
#: "h0"), Greek letters as Greek and roots as a radical sign. A term spelling them in
#: TeX or ASCII ("x^2", "h_0", "alpha", "sqrt(") cannot match, and primes arrive as U+2032.
_UNSEEN_NOTATION = re.compile(r"[\^_{}']|sqrt|\b(?:alpha|beta|gamma|theta|lambda|mu|sigma|omega)\b")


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
            assert term.isascii(), (where, term)  # Greek and other symbols are left out
            assert term not in BANNED_TERMS, (where, term)
            assert len(term) >= 3, (where, term)
            assert not _UNSEEN_NOTATION.search(term), (where, term)
        assert not set(t["strong"]) & GENERIC_STRONG, where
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


@pytest.mark.parametrize("code", UNITS)
def test_no_strong_term_sits_inside_another_leafs_strong_term(code: str) -> None:
    """Siblings too: "large sample" inside "large samples" ties the two on every question."""
    leaves = [t for t in _of(code, "topic") if t["parentCode"] is not None]
    for a in leaves:
        for b in leaves:
            if a is b:
                continue
            for term in a["strong"]:
                for other in b["strong"]:
                    assert term not in other, (code, a["code"], term, b["code"], other)


def _taxonomy(code: str) -> SyllabusTaxonomy:
    topics = _of(code, "topic")
    (subject,) = _of(code, "subject")

    def node(t: dict[str, Any]) -> TopicNode:
        children = [c for c in topics if c["parentCode"] == t["code"]]
        return TopicNode(
            code=t["code"],
            name=t["name"],
            strong=t["strong"],
            keywords=t["keywords"],
            subtopics=[node(c) for c in children],
        )

    return SyllabusTaxonomy(
        board="edexcel",
        subject_code=code,
        subject_name=subject["name"],
        syllabus_version=subject["syllabusVersion"],
        source_url=subject["sourceUrl"],
        topics=[node(t) for t in topics if t["parentCode"] is None],
    )


# Question stems in the form the classifier receives them (Unicode notation, NFKC applied
# by the classifier), each with the topic or subtopic it must get, or None where the stem
# is too thin to label and must not be written with a wrong one.
STEMS: list[tuple[str, str, str | None]] = [
    (
        "WST01",
        "The weights of bags of flour are normally distributed with mean 1.02 kg and standard"
        " deviation 0.01 kg. Find the probability that a bag chosen at random weighs more"
        " than 1.04 kg.",
        "6.1",
    ),
    (
        "WST01",
        "The lengths are normally distributed with mean 30 and standard deviation 2."
        " Find the proportion of lengths greater than 33.",
        "6.1",
    ),
    ("WST01", "The random variable X ~ N(20, 4²). Find P(X > 26).", None),
    (
        "WST01",
        "Use linear interpolation to estimate the median and the interquartile range.",
        "2",
    ),
    (
        "WMA13",
        "Prove that sec²x \u2212 cosec²x ≡ tan²x \u2212 cot²x",
        "2.2",
    ),
    (
        "WMA13",
        "Express 3 cos x + 4 sin x in the form R cos(x \u2212 \u03b1), where R > 0 and"
        " 0 < \u03b1 < 90°.",
        "2.3",
    ),
    (
        "WFM02",
        "Show that the transformation x = eᵘ transforms the differential equation"
        " x² d²y/dx² + 3x dy/dx + y = 0 into d²y/du² + 2 dy/du + y = 0",
        "5.2",
    ),
    (
        "WFM02",
        "Use the substitution v = y/x to show that the differential equation"
        " dy/dx = (x² + y²)/(xy) can be written as v + x dv/dx = 1/v + v",
        "4.3",
    ),
    ("WMA11", "The line l passes through the point (3, \u22121) and has gradient 2.", "2"),
    (
        "WMA14",
        "Using the substitution u = 1 + x, find ∫ x/(1 + x)² dx. Hence find the exact value"
        " of the integral.",
        "6.2",
    ),
    (
        "WDM11",
        "Use the route inspection algorithm to find the length of the shortest inspection route."
        " State the odd nodes.",
        "3.1",
    ),
    (
        "WDM11",
        "Find a lower bound for the number of bins needed. Use the first fit decreasing"
        " algorithm to pack the boxes.",
        "1.2",
    ),
    (
        "WME01",
        "A uniform rod rests in equilibrium on two supports. Taking moments about A, find the"
        " reaction at C. The rod is on the point of tilting.",
        "6.1",
    ),
    (
        "WFM02",
        "A particle moves so that its velocity satisfies the differential equation"
        " dv/dt + 2v = 4. Use an integrating factor to find v.",
        "4.2",
    ),
    (
        "WST03",
        "A large sample of 120 is taken. Using the central limit theorem, find an approximate"
        " probability that the sample mean exceeds 50.",
        "3",
    ),
]


# Phrases shared by several sections, from the second review: each stem once wrote a
# confident wrong topic. None here means the stem is not written at all, which is right
# where the evidence is thin.
STEMS += [
    (
        "WFM02",
        "Find the general solution of the differential equation d²y/dx² + 4 dy/dx + 13y = 26x.",
        None,
    ),
    (
        "WFM02",
        "Find the particular solution of the differential equation dy/dx \u2212 y tan x = 2 sec x"
        " for which y = 3 at x = 0, using an integrating factor.",
        "4.2",
    ),
    (
        "WST02",
        "The random variable X ~ B(n, p). Given that E(X) = 6 and Var(X) = 4.2, find the"
        " value of n and the value of p.",
        None,
    ),
    (
        "WST02",
        "The number of faulty bolts in a batch of 200 has distribution B(200, 0.4). Using a"
        " suitable approximation, find the probability that more than 90 are faulty.",
        None,
    ),
    (
        "WDM11",
        "Calculate a lower bound for the number of workers needed to complete the project in"
        " the minimum time.",
        "4.4",
    ),
    (
        "WFM03",
        "Find the exact value of ∫ cosh²x dx between 0 and ln 3, giving your answer in terms of e.",
        None,
    ),
    (
        "WMA14",
        "A curve C has parametric equations x = 2t \u2212 1, y = t³ + 2. Using parametric"
        " differentiation, find an equation of the tangent to C at the point where t = 1.",
        "5.1",
    ),
    (
        "WME01",
        "Two forces (2i \u2212 3j) N and (pi + qj) N act on a particle. The resultant force R is"
        " parallel to i + 2j. Find the angle between R and j, as a bearing.",
        None,
    ),
    (
        "WMA13",
        "Given y = tan 3x, show that dy/dx = 3 sec²3x. Hence, using the product rule,"
        " differentiate x tan 3x.",
        "4",
    ),
    (
        "WMA13",
        "A curve has equation y = x² ln x. Using the product rule, find the exact coordinates"
        " of the stationary point.",
        None,
    ),
    (
        "WMA11",
        "In triangle ABC, using the cosine rule, find the exact length of BC, giving your"
        " answer as a surd in its simplest form.",
        "3.1",
    ),
    (
        "WME02",
        "A particle is projected from a point O on horizontal ground with speed 20 m s\u207b¹ at"
        " an angle \u03b1 above the horizontal and moves freely under gravity. Find the greatest"
        " height above the ground reached by the particle.",
        None,
    ),
    (
        "WST03",
        "A random sample of 25 is taken. Test whether the mean is greater than 50, given the"
        " known standard deviation.",
        "3.5",
    ),
    (
        "WMA11",
        "Sketch, for 0 \u2264 x \u2264 360°, the graph of y = sin(x + 30°). Write down the exact"
        " coordinates of the points where the graph meets the coordinate axes.",
        "3.3",
    ),
    (
        "WMA14",
        "With respect to a fixed origin O, the lines l\u2081 and l\u2082 are given by the"
        " equations r = (i + 2j) + \u03bb(3i \u2212 k) and r = (2j + k) + \u03bc(i + j).",
        "7",
    ),
    (
        "WMA14",
        "With respect to a fixed origin O, the line l\u2081 has equation r = (2i + j) + \u03bbk."
        " The line l\u2082 passes through A(1, 0, 2) and B(3, 4, 0). Find a vector equation"
        " for l\u2082.",
        "7.6",
    ),
    (
        "WMA13",
        "The curve C has equation y = ln(4x \u2212 3). The point P on C has x-coordinate 1."
        " Find an equation of the normal to C at P.",
        None,
    ),
    (
        "WME02",
        "A particle P is projected vertically upwards from a point A with speed 14 m s\u207b¹."
        " Use the work-energy principle to find the greatest height above A reached by P.",
        None,
    ),
    (
        "WST02",
        "State two conditions under which a Poisson distribution is a suitable approximation"
        " to a binomial distribution.",
        "1",
    ),
    (
        "WFM02",
        "Find the general solution of the differential equation dy/dx + 2y = e\u02e3. Find the"
        " particular solution for which y = 1 when x = 1.",
        None,
    ),
    (
        "WFM02",
        "Find the particular solution of the differential equation x dy/dx + 2y = 4x² for"
        " which y = 3 when x = 1.",
        None,
    ),
]


@pytest.mark.parametrize(("code", "stem", "expected"), STEMS)
def test_question_stems_get_their_topic_or_none(code: str, stem: str, expected: str | None) -> None:
    match = classify(stem, _taxonomy(code))
    if expected is None:
        assert not is_writable(match), match
    else:
        assert match is not None and is_writable(match), match
        # A topic code accepts any of its subtopics; a subtopic code must be that subtopic.
        assert match.code == expected or match.code.startswith(f"{expected}."), match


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
