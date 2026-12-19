"""The Pearson Edexcel GCE AS and A level Mathematics and Further Mathematics catalogues.

Four subjects from the 2017 specifications: AS Mathematics (8MA0), A level Mathematics
(9MA0), AS Further Mathematics (8FM0) and A level Further Mathematics (9FM0). The papers,
their times and marks, and the content statements were read off the specifications and the
printed question-paper covers on qualifications.pearson.com, not recalled.

Topic codes stay numeric so they sort in syllabus order. Where a specification numbers more
than one component from 1, later components are offset by tens:
- Mathematics: Pure keeps the specification's numbers; Statistics topic n and Mechanics
  topic n (printed 1-5 and 6-9 in Paper 3) become 10 + n, so statement 2.3 is 12.3.
- Further Mathematics: Core Pure keeps its numbers; each option has its own block of ten,
  FP1 1x, FP2 2x, FS1 3x, FS2 4x, FM1 5x, FM2 6x, D1 7x, D2 8x, and an option's section
  title ends with the option, "Groups (FP2)".
Option papers keep their printed reference as the paper number: 8FM0/21 to 8FM0/28 are
21-28, and 9FM0/3A to 9FM0/4D are 31-34 and 41-44.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.topics import classify, is_writable
from lemely.io.det.profiles import get_profile
from lemely.reference_admin.imports import preview_import
from tests.reference_admin_db import engine, sm  # noqa: F401 -- pytest fixtures, imported by name
from tests.test_reference_catalogue_ial_maths import (
    _UNSEEN_NOTATION,
    BANNED_TERMS,
    GENERIC_STRONG,
    _taxonomy,
)

CATALOGUE = Path(__file__).resolve().parents[1] / "reference" / "catalogue"
SPEC_HOST = "https://qualifications.pearson.com/"

# Code: (name, qualification level, syllabus version).
SUBJECTS: dict[str, tuple[str, str, str]] = {
    "8MA0": ("AS Mathematics", "as_level", "2017 Issue 3"),
    "9MA0": ("A Level Mathematics", "a_level", "2017 Issue 4"),
    "8FM0": ("AS Further Mathematics", "as_level", "2017 Issue 5"),
    "9FM0": ("A Level Further Mathematics", "a_level", "2017 Issue 4"),
}

# Code: [(paper number, name, minutes, marks)]. The AS Further Mathematics Paper 2 is one
# sitting of 1 hour 40 minutes and 80 marks made of two options; each option is its own
# printed paper of 40 marks ("The total mark for this part of the examination is 40"), so
# each takes half the sitting, 50 minutes.
PAPERS: dict[str, list[tuple[int, str, int, int]]] = {
    "8MA0": [
        (1, "Paper 1: Pure Mathematics (8MA0/01)", 120, 100),
        (2, "Paper 2: Statistics and Mechanics (8MA0/02)", 75, 60),
    ],
    "9MA0": [
        (1, "Paper 1: Pure Mathematics 1 (9MA0/01)", 120, 100),
        (2, "Paper 2: Pure Mathematics 2 (9MA0/02)", 120, 100),
        (3, "Paper 3: Statistics and Mechanics (9MA0/03)", 120, 100),
    ],
    "8FM0": [
        (1, "Paper 1: Core Pure Mathematics (8FM0/01)", 100, 80),
        (21, "Paper 2 option: Further Pure Mathematics 1 (8FM0/21)", 50, 40),
        (22, "Paper 2 option: Further Pure Mathematics 2 (8FM0/22)", 50, 40),
        (23, "Paper 2 option: Further Statistics 1 (8FM0/23)", 50, 40),
        (24, "Paper 2 option: Further Statistics 2 (8FM0/24)", 50, 40),
        (25, "Paper 2 option: Further Mechanics 1 (8FM0/25)", 50, 40),
        (26, "Paper 2 option: Further Mechanics 2 (8FM0/26)", 50, 40),
        (27, "Paper 2 option: Decision Mathematics 1 (8FM0/27)", 50, 40),
        (28, "Paper 2 option: Decision Mathematics 2 (8FM0/28)", 50, 40),
    ],
    "9FM0": [
        (1, "Paper 1: Core Pure Mathematics 1 (9FM0/01)", 90, 75),
        (2, "Paper 2: Core Pure Mathematics 2 (9FM0/02)", 90, 75),
        (31, "Paper 3A: Further Pure Mathematics 1 (9FM0/3A)", 90, 75),
        (32, "Paper 3B: Further Statistics 1 (9FM0/3B)", 90, 75),
        (33, "Paper 3C: Further Mechanics 1 (9FM0/3C)", 90, 75),
        (34, "Paper 3D: Decision Mathematics 1 (9FM0/3D)", 90, 75),
        (41, "Paper 4A: Further Pure Mathematics 2 (9FM0/4A)", 90, 75),
        (42, "Paper 4B: Further Statistics 2 (9FM0/4B)", 90, 75),
        (43, "Paper 4C: Further Mechanics 2 (9FM0/4C)", 90, 75),
        (44, "Paper 4D: Decision Mathematics 2 (9FM0/4D)", 90, 75),
    ],
}

# Code: subtopics (content statements) per section, as printed.
SECTIONS: dict[str, dict[str, int]] = {
    "8MA0": {
        "1": 1,
        "2": 8,
        "3": 2,
        "4": 1,
        "5": 4,
        "6": 7,
        "7": 3,
        "8": 3,
        "9": 5,
        "11": 1,
        "12": 4,
        "13": 1,
        "14": 1,
        "15": 2,
        "16": 1,
        "17": 4,
        "18": 4,
    },
    "9MA0": {
        "1": 1,
        "2": 11,
        "3": 4,
        "4": 6,
        "5": 9,
        "6": 7,
        "7": 6,
        "8": 8,
        "9": 5,
        "10": 5,
        "11": 1,
        "12": 4,
        "13": 3,
        "14": 3,
        "15": 3,
        "16": 1,
        "17": 5,
        "18": 6,
        "19": 1,
    },
    "8FM0": {
        "1": 1,
        "2": 7,
        "3": 8,
        "4": 3,
        "5": 1,
        "6": 5,
        "11": 3,
        "12": 5,
        "13": 3,
        "14": 1,
        "15": 1,
        "21": 4,
        "22": 3,
        "23": 1,
        "24": 4,
        "25": 3,
        "31": 1,
        "32": 4,
        "33": 1,
        "41": 2,
        "42": 4,
        "43": 3,
        "51": 1,
        "52": 1,
        "53": 2,
        "61": 1,
        "62": 2,
        "63": 1,
        "71": 3,
        "72": 2,
        "73": 1,
        "74": 4,
        "75": 2,
        "81": 1,
        "82": 3,
        "83": 3,
        "84": 2,
    },
    "9FM0": {
        "1": 1,
        "2": 11,
        "3": 8,
        "4": 6,
        "5": 6,
        "6": 5,
        "7": 3,
        "8": 5,
        "9": 9,
        "11": 3,
        "12": 5,
        "13": 2,
        "14": 4,
        "15": 3,
        "16": 2,
        "17": 1,
        "21": 5,
        "22": 2,
        "23": 3,
        "24": 2,
        "25": 7,
        "26": 3,
        "31": 1,
        "32": 3,
        "33": 3,
        "34": 2,
        "35": 1,
        "36": 1,
        "37": 3,
        "38": 1,
        "41": 2,
        "42": 4,
        "43": 3,
        "44": 1,
        "45": 5,
        "46": 2,
        "47": 3,
        "51": 2,
        "52": 1,
        "53": 2,
        "54": 2,
        "55": 2,
        "61": 2,
        "62": 2,
        "63": 3,
        "64": 2,
        "65": 1,
        "71": 4,
        "72": 2,
        "73": 2,
        "74": 6,
        "75": 4,
        "81": 3,
        "82": 2,
        "83": 5,
        "84": 1,
        "85": 5,
        "86": 2,
        "87": 2,
    },
}


def _rows(code: str) -> list[dict[str, Any]]:
    rows = json.loads((CATALOGUE / f"{code}.json").read_text(encoding="utf-8"))
    assert isinstance(rows, list)
    return rows


def _of(code: str, kind: str) -> list[dict[str, Any]]:
    return [r for r in _rows(code) if r["kind"] == kind]


@pytest.mark.parametrize("code", SUBJECTS)
def test_subject_row(code: str) -> None:
    name, level, version = SUBJECTS[code]
    (subject,) = _of(code, "subject")
    assert subject["code"] == code
    assert subject["name"] == name
    assert subject["board"] == "edexcel"
    assert subject["active"] is False  # an admin switches a subject on, never an import
    assert subject["qualificationLevel"] == level
    assert subject["syllabusVersion"] == version
    assert subject["sourceUrl"].startswith(SPEC_HOST)


@pytest.mark.parametrize("code", SUBJECTS)
def test_subject_name_matches_the_profile(code: str) -> None:
    assert get_profile(code).name == SUBJECTS[code][0]


@pytest.mark.parametrize("code", SUBJECTS)
def test_papers(code: str) -> None:
    papers = _of(code, "paper")
    assert [
        (p["paperNumber"], p["name"], p["durationMinutes"], p["totalMarks"]) for p in papers
    ] == PAPERS[code]
    for p in papers:
        assert p["board"] == "edexcel"
        assert p["subjectCode"] == code
        assert p["practical"] is False
        assert p["tier"] is None
        assert p["sourceDocument"]
        assert p["sourceUrl"].startswith(SPEC_HOST)
        assert p["syllabusVersion"] == SUBJECTS[code][2]


def test_every_gce_mathematics_subject_has_a_file() -> None:
    gce = {p.stem for p in CATALOGUE.glob("[89]*.json") if p.stem[1:] in {"MA0", "FM0"}}
    assert gce == set(SUBJECTS)


@pytest.mark.parametrize("code", SUBJECTS)
def test_topic_tree_is_closed_and_complete(code: str) -> None:
    counts = SECTIONS[code]
    topics = _of(code, "topic")
    codes = [t["code"] for t in topics]
    assert not [c for c, n in Counter(codes).items() if n > 1]
    assert [c for c in codes if "." not in c] == list(counts)
    for t in topics:
        assert t["board"] == "edexcel"
        assert t["subjectCode"] == code
        assert t["name"].strip()
        assert all(part.isdigit() for part in t["code"].split(".")), t["code"]
        if "." in t["code"]:
            assert t["parentCode"] == t["code"].split(".")[0]
        else:
            assert t["parentCode"] is None
    for parent, count in counts.items():
        children = [c for c in codes if c.startswith(parent + ".")]
        assert children == [f"{parent}.{n}" for n in range(1, count + 1)], (code, parent)


@pytest.mark.parametrize("code", ["8FM0", "9FM0"])
def test_option_sections_name_their_option(code: str) -> None:
    options = {
        "1": "FP1",
        "2": "FP2",
        "3": "FS1",
        "4": "FS2",
        "5": "FM1",
        "6": "FM2",
        "7": "D1",
        "8": "D2",
    }
    for t in _of(code, "topic"):
        if t["parentCode"] is None and len(t["code"]) == 2:
            assert t["name"].endswith(f"({options[t['code'][0]]})"), t


@pytest.mark.parametrize("code", SUBJECTS)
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
            assert term.isascii(), (where, term)
            assert term not in BANNED_TERMS, (where, term)
            assert len(term) >= 3, (where, term)
            assert not _UNSEEN_NOTATION.search(term), (where, term)
        assert not set(t["strong"]) & GENERIC_STRONG, where
        assert not set(t["strong"]) & set(t["keywords"]), where
        assert len(set(t["strong"])) == len(t["strong"]), where


@pytest.mark.parametrize("code", SUBJECTS)
def test_no_strong_term_sits_inside_another_leafs_strong_term(code: str) -> None:
    """Both hit on the longer phrase and tie, so the question abstains."""
    leaves = [t for t in _of(code, "topic") if t["parentCode"] is not None]
    for a in leaves:
        for b in leaves:
            if a is b:
                continue
            for term in a["strong"]:
                for other in b["strong"]:
                    assert term not in other, (code, a["code"], term, b["code"], other)


# Question stems as the classifier receives them, each with the topic or subtopic it must
# get, or None where the stem must not be written at all. None is the safe answer to a thin
# stem; a confident wrong topic is the failure these guard against.
STEMS: list[tuple[str, str, str | None]] = [
    ("9MA0", "Prove by contradiction that there is no greatest even integer.", None),
    ("9MA0", "Express 3x + 5 / ((x \u2212 1)(x + 2)) in partial fractions.", "2"),
    (
        "9MA0",
        "The circle C has centre (3, \u22122) and radius 5. Find an equation of the tangent to C "
        "at the point (6, 2).",
        "3",
    ),
    (
        "9MA0",
        "Find the first four terms, in ascending powers of x, of the binomial expansion of (1 + "
        "2x)^(1/2).",
        "4",
    ),
    (
        "9MA0",
        "An arithmetic series has first term 7 and common difference 3. Find the sum of the first "
        "20 terms.",
        "4",
    ),
    (
        "9MA0",
        "Show that cos 2x \u2261 1 \u2212 2sin²x and hence solve, for 0 \u2264 x < 360°, the "
        "equation cos 2x = sin x.",
        None,
    ),
    (
        "9MA0",
        "Express 3 sin x + 4 cos x in the form R sin(x + \u03b1), where R > 0 and 0 < \u03b1 < "
        "90°.",
        "5",
    ),
    (
        "9MA0",
        "The mass of a radioactive substance is modelled by m = 50e^(\u22120.02t). Find the time "
        "at which the mass is 25 grams.",
        None,
    ),
    ("9MA0", "Use the substitution u = 1 + x² to find \u222b x(1 + x²)³ dx.", "8"),
    (
        "9MA0",
        "Show that the equation x³ \u2212 2x \u2212 5 = 0 has a root in the interval [2, 3]. "
        "Using x\u2080 = 2, apply the Newton\u2013Raphson procedure once.",
        None,
    ),
    ("9MA0", "Use the trapezium rule with five strips to estimate the area of R.", "9"),
    (
        "9MA0",
        "A random sample of 10 days is taken from the large data set. Explain why this is a "
        "stratified sample.",
        None,
    ),
    ("9MA0", "The random variable X ~ B(30, 0.2). Find P(X \u2264 4).", "14"),
    (
        "9MA0",
        "Using a 5% level of significance, test whether there is evidence that the product moment "
        "correlation coefficient is greater than zero.",
        None,
    ),
    (
        "9MA0",
        "A car moves along a straight road with constant acceleration. It passes A with speed 5 m "
        "s\u207b\u00b9 and B 10 s later with speed 25 m s\u207b\u00b9. Sketch a speed\u2013time "
        "graph.",
        "17",
    ),
    (
        "9MA0",
        "A particle of mass 2 kg is held at rest on a rough plane inclined at 30° to the "
        "horizontal. The coefficient of friction is 0.4.",
        "18",
    ),
    (
        "9MA0",
        "A uniform rod AB of length 4 m rests horizontally on two supports. Taking moments about "
        "A, find the reaction at C.",
        "19",
    ),
    (
        "8MA0",
        "Express 2x² \u2212 12x + 5 in the form a(x + b)² + c by completing the square.",
        None,
    ),
    ("8MA0", "Find the equation of the line through (2, 3) perpendicular to 2x + y = 7.", "3"),
    (
        "8MA0",
        "Find the value of the discriminant of x² + kx + 9 and the values of k for which there "
        "are equal roots.",
        "2",
    ),
    ("8MA0", "The vectors a = 2i + 3j and b = i \u2212 4j. Find the magnitude of a + b.", None),
    (
        "8MA0",
        "The histogram shows the times taken by 120 students. Estimate the number who took more "
        "than 12 minutes.",
        None,
    ),
    (
        "9FM0",
        "Given that z = 2 + 3i is a root of the equation z³ + az² + bz + 26 = 0, find a and b. "
        "Show all the roots on an Argand diagram.",
        None,
    ),
    (
        "9FM0",
        "Prove by induction that, for all positive integers n, 3²\u207f \u2212 1 is divisible by "
        "8.",
        "1",
    ),
    (
        "9FM0",
        "The matrix M represents an enlargement followed by a rotation. Find the determinant of M.",
        None,
    ),
    ("9FM0", "Find, in terms of n, \u03a3 r(r + 1) from r = 1 to n.", None),
    (
        "9FM0",
        "Find the volume of revolution formed when the region R is rotated through 2\u03c0 "
        "radians about the x-axis.",
        "5",
    ),
    (
        "9FM0",
        "Sketch the curve with polar equation r = 2 + cos \u03b8 and find the area enclosed by "
        "the curve.",
        "7",
    ),
    ("9FM0", "Express artanh x in terms of natural logarithms.", None),
    (
        "9FM0",
        "Find the general solution of d²y/dx² + 6 dy/dx + 9y = 0 using the auxiliary equation.",
        "9",
    ),
    ("9FM0", "Use the t-formulae t = tan(x/2) to solve 3 sin x + 4 cos x = 2.", "11"),
    (
        "9FM0",
        "The ellipse E has equation x²/25 + y²/9 = 1. Find the coordinates of the foci and the "
        "equations of the directrices.",
        "14",
    ),
    ("9FM0", "Use l'Hospital's rule to find the limit as x \u2192 0.", "12"),
    (
        "9FM0",
        "Show that the set {1, 3, 5, 7} under multiplication modulo 8 forms a group. Find the "
        "order of each element.",
        None,
    ),
    ("9FM0", "Find the eigenvalues and eigenvectors of the matrix A.", "23"),
    (
        "9FM0",
        "Use the Euclidean algorithm to find the highest common factor of 1071 and 462.",
        "25",
    ),
    (
        "9FM0",
        "Use a \u03c7² test at the 5% level to test whether the data fit a Poisson distribution. "
        "State the degrees of freedom.",
        None,
    ),
    ("9FM0", "Find the probability generating function of X.", "37"),
    ("9FM0", "Calculate the Spearman's rank correlation coefficient for these data.", "43"),
    ("9FM0", "Using a t-test at the 5% level, test whether the mean has increased.", None),
    (
        "9FM0",
        "An elastic string of natural length 0.5 m and modulus of elasticity 20 N has one end "
        "attached to a fixed point.",
        "53",
    ),
    (
        "9FM0",
        "A particle moves in a horizontal circle with constant angular speed 3 rad s\u207b\u00b9.",
        "61",
    ),
    (
        "9FM0",
        "Use Prim's algorithm, starting from A, to find a minimum spanning tree for the network.",
        "72",
    ),
    (
        "9FM0",
        "Use the north-west corner method to obtain an initial solution to the transportation "
        "problem.",
        "81",
    ),
    ("9FM0", "Use the Hungarian algorithm to allocate the workers to the tasks.", None),
    (
        "9FM0",
        "Find the play-safe strategy for each player and determine whether the game has a stable "
        "solution.",
        "85",
    ),
    ("8FM0", "Use the simplex algorithm to solve the linear programming problem.", None),
    ("8FM0", "Draw the activity network and find the critical path.", "74"),
    (
        "8FM0",
        "Two smooth spheres collide directly. The coefficient of restitution between them is 0.5.",
        "53",
    ),
    ("8FM0", "Find a Cartesian equation of the plane \u03a0 containing the lines.", "6"),
]


# Wordings from the first review that once wrote a wrong topic: phrases shared by several
# options' sections (the null hypothesis and critical region of any test, "linear
# programming problem" in D1 and D2, "not be appropriate", "exact value of x", a wall
# struck directly or obliquely), and from the re-check (an impulse given as a vector, a
# differential equation solved by taking logarithms, an integral given as a single log).
STEMS += [
    (
        "9FM0",
        "Using a 1% level of significance, test whether the mean time has decreased. State your "
        "null hypothesis and alternative hypothesis and find the critical region for the test "
        "statistic Z.",
        None,
    ),
    (
        "9FM0",
        "The table shows the cost, in pounds, of assigning each of four workers to four tasks. "
        "Formulate the problem of minimising the total cost as a linear programming problem. You "
        "must define your decision variables and make your objective function and constraints "
        "clear.",
        None,
    ),
    (
        "9FM0",
        "The table shows the cost, in pounds, of transporting one unit of stock from each of three "
        "supply points A, B and C to each of three demand points. Formulate the problem as a "
        "linear programming problem. You must define your decision variables and make your "
        "objective function and constraints clear.",
        "81",
    ),
    (
        "9FM0",
        "Formulate the game as a linear programming problem for player A. Write the constraints as "
        "inequalities and define your variables clearly.",
        "85",
    ),
    (
        "9MA0",
        "Give a reason why it would not be appropriate to use the regression line to estimate the "
        "rainfall when the temperature is 30 °C.",
        None,
    ),
    (
        "9MA0",
        "Explain why the model would not be appropriate for large values of t.",
        None,
    ),
    (
        "9MA0",
        "Solve the equation \u221a3x + 2 = 5x \u2212 \u221a3, giving the exact value of x in the "
        "form a + b\u221a3, where a and b are rational.",
        None,
    ),
    (
        "9FM0",
        "A small ball moving on a smooth horizontal floor strikes a smooth vertical wall at right "
        "angles. The ball rebounds with speed 2 m s\u207b\u00b9.",
        None,
    ),
    (
        "9FM0",
        "A particle P of mass 0.4 kg is moving with velocity (4i + 3j) m s\u207b\u00b9 when it "
        "collides with a fixed smooth vertical wall. The coefficient of restitution between P and "
        "the wall is 0.5. Find the kinetic energy lost in the impact.",
        None,
    ),
    (
        "9FM0",
        "A particle P of mass 0.5 kg is moving with velocity (3i + 2j) m s\u207b\u00b9 when it "
        "receives an impulse of (2i \u2212 5j) N s. Find the velocity of P immediately after "
        "receiving the impulse.",
        "51",
    ),
    (
        "9MA0",
        "Solve the differential equation dy/dx = 2y, giving y in terms of x. By taking "
        "logarithms, find x when y = 50.",
        None,
    ),
    (
        "9MA0",
        "Find the exact value of \u222b\u2082\u2076 1/(x(x + 2)) dx, giving your answer as a "
        "single logarithm.",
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
        assert match.code == expected or match.code.startswith(f"{expected}."), match


def test_preview_import_has_no_blocking_issues(sm: sessionmaker[Session]) -> None:  # noqa: F811
    for code in SUBJECTS:
        with sm() as session:
            preview = preview_import(
                session,
                dataset="catalogue",
                format="json",
                content=(CATALOGUE / f"{code}.json").read_text(encoding="utf-8"),
            )
        assert [i for i in preview.issues if i.level == "error"] == [], code
        assert preview.counts == {"added": len(_rows(code)), "changed": 0, "unchanged": 0}, code
