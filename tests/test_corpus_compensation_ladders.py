"""The committed det 0625 paper 3 schemes pay a printed compensation ladder its best row.

``A3`` (the answer), ``C2`` (the substitution), ``C1`` (the formula) are the levels of one
answer. Added up they reach the answer mark, so a candidate who showed the formula and a wrong
substitution scored full marks without the answer. 70 leaves now carry ``exclusive`` on the C
rows; 7 leaves whose two ``C1`` rows really add (``A4 / C3 / C1 / C1``) carry a ``scoring_rule``.

Every det group with a repeated lower tariff that could reach the answer mark was read against
the printed rows. The 7 that add got a rule (``RULED``); the one that did not (9a_ii) was folded
back into the printed ladder, so no such group is left and ``REVIEWED_GROUPS`` is empty. A det
scheme added later with such a group fails
``test_every_repeated_lower_tariff_group_was_reviewed``, and a decision is recorded per GROUP
(file, leaf, head point id), so a reviewed group never excuses another group on the same leaf.

Scope: the det files only (``_det_files`` leaves out every fin4 addition). The fin4 files hold
the other ladder shapes and are covered by another lane, not by this guard.
"""

from __future__ import annotations

import functools
import importlib.util
import itertools
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from lemely.core.loose_schemas import AnswerPoint, MarkScheme, MathMarkType, Question
from lemely.io.correction_ai import _group_capped_total
from lemely.io.det.routes import exclusive_ladder_rows

_CORPUS = Path(__file__).resolve().parents[1] / "corpus"
_SCHEMES = _CORPUS / "mark-schemes"
_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_exclusive_flags.py"

#: The det schemes that carried a ladder when the flag landed.
EDITED_FILES = (
    "0625_m23_ms_32",
    "0625_m25_ms_32",
    "0625_m26_ms_32",
    "0625_s22_ms_33",
    "0625_s25_ms_32",
    "0625_s25_ms_33",
    "0625_s26_ms_31",
    "0625_w22_ms_33",
    "0625_w23_ms_32",
    "0625_w23_ms_33",
    "0625_w24_ms_31",
)

#: Answer, a larger C row, and two C1 rows for separate steps (a formula, a conversion or a
#: sub-result). The C1 rows add to what the C row stands for: best(A, C, sum(C1, C1)).
#: Printed rows: 0625_s25_ms_32 / _33 3(a) A4, C3 "1.5 x 0.44 = W x 0.21", C1 "0.66 seen",
#: C1 "anticlockwise = clockwise"; 0625_w23_ms_33 3(b) A4, C3 "2700 / 0.92", C1 "V = m / rho",
#: C1 "2.7 kg to 2700 g"; 0625_m25_ms_32 2(b) A4, C3 "8 x 12", C1 "density x volume", C1 "volume
#: 12 cm3"; 0625_w24_ms_31 4(b) A4, C3 "15 x 300", C1 "E = P t", C1 "5.0 minutes = 300 s";
#: 0625_m23_ms_32 9(a)(i) A4, (C2) "1500 / 220", (C1) "I = P / V", (C1) "1.5 kW = 1500 W";
#: 0625_w23_ms_32 9(b) A3, (C2) "26 x 18", (C1) "cost = kWh x price", (C1) "3797 - 3771 or 26".
RULED = frozenset(
    {
        ("0625_s25_ms_32", "3a"),
        ("0625_s25_ms_33", "3a"),
        ("0625_w23_ms_33", "3b"),
        ("0625_m25_ms_32", "2b"),
        ("0625_w24_ms_31", "4b"),
        ("0625_m23_ms_32", "9a_i"),
        ("0625_w23_ms_32", "9b"),
    }
)

#: Groups whose repeated lower rows could reach the answer mark and were judged to add, keyed
#: (file, leaf id, head point id). None today: every such group was ruled or folded into the
#: printed ladder, and the guard below fails on any other.
REVIEWED_GROUPS: frozenset[tuple[str, str, str]] = frozenset()

_EXPECTED_RULE = {
    "version": 1,
    "root": {
        "kind": "best",
        "children": [
            {"kind": "point", "point_id": "p1"},
            {"kind": "point", "point_id": "p2"},
            {
                "kind": "sum",
                "children": [
                    {"kind": "point", "point_id": "p3"},
                    {"kind": "point", "point_id": "p4"},
                ],
                "cap": None,
            },
        ],
    },
}


def _leaves(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for question in questions:
        if question.get("parts"):
            out += _leaves(question["parts"])
        else:
            out.append(question)
    return out


def _det_files() -> list[str]:
    """Every scheme the deterministic parser produced: all but the fin4 additions."""
    manifest = json.loads((_CORPUS / "manifest.json").read_text(encoding="utf-8"))
    fin4 = {
        name
        for addition in manifest["additions"]
        if addition["method"] != "det"
        for name in addition["files"]
    }
    return sorted(path.stem for path in _SCHEMES.glob("*.json") if path.name not in fin4)


@functools.cache
def _read(name: str) -> dict[str, Any]:
    return json.loads((_SCHEMES / f"{name}.json").read_text(encoding="utf-8"))


def _groups(points: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Each point and the ``is_alternative`` rows after it, the way the engine reads a group."""
    groups: list[list[dict[str, Any]]] = []
    for point in points:
        if point.get("is_alternative") and groups:
            groups[-1].append(point)
        else:
            groups.append([point])
    return groups


def _det_leaves() -> list[tuple[str, dict[str, Any]]]:
    return [(name, leaf) for name in _det_files() for leaf in _leaves(_read(name)["questions"])]


def test_every_det_ladder_pays_its_best_row() -> None:
    unflagged = []
    for name, leaf in _det_leaves():
        if (name, leaf["id"]) in RULED:
            continue
        points = leaf.get("answer_points") or []
        if sum(1 for p in points if p.get("is_alternative")) < 2:
            continue
        rows = [AnswerPoint.model_validate(p) for p in points]
        unflagged += [
            f"{name} {leaf['id']} {rows[i].id}"
            for i in exclusive_ladder_rows(rows)
            if not rows[i].exclusive
        ]

    assert unflagged == []


def _unreviewed_groups(
    leaves: list[tuple[str, dict[str, Any]]], reviewed: frozenset[tuple[str, str, str]]
) -> list[str]:
    """Each group whose repeated lower rows could reach the answer mark, unless it is reviewed.

    A decision covers one group: ``(file, leaf id, head point id)``, not the whole leaf.
    """
    unreviewed = []
    for name, leaf in leaves:
        for group in _groups(leaf.get("answer_points") or []):
            head, lower = group[0], [p["marks"] for p in group[1:]]
            repeats = len(lower) != len(set(lower))
            reaches = repeats and sum(lower) >= head["marks"] > 1
            if reaches and (name, leaf["id"], head["id"]) not in reviewed:
                unreviewed.append(f"{name} {leaf['id']} {head['id']}")
    return unreviewed


def test_every_repeated_lower_tariff_group_was_reviewed() -> None:
    """A det group whose repeated lower rows could reach the answer mark needs a decision."""
    assert _unreviewed_groups(_det_leaves(), REVIEWED_GROUPS) == []


def _two_group_leaf() -> dict[str, Any]:
    """A leaf with two groups of A2 over C1 + C1, as a scheme with a repeated lower tariff."""

    def point(pid: str, marks: int, *, alt: bool) -> dict[str, Any]:
        return {"id": pid, "marks": marks, "is_alternative": alt}

    return {
        "id": "1a",
        "answer_points": [
            point("p1", 2, alt=False),
            point("p2", 1, alt=True),
            point("p3", 1, alt=True),
            point("p4", 2, alt=False),
            point("p5", 1, alt=True),
            point("p6", 1, alt=True),
        ],
    }


def test_a_reviewed_group_does_not_excuse_a_second_group_on_the_same_leaf() -> None:
    leaves = [("0625_x_ms_32", _two_group_leaf())]
    first = frozenset({("0625_x_ms_32", "1a", "p1")})
    both = first | {("0625_x_ms_32", "1a", "p4")}

    assert _unreviewed_groups(leaves, frozenset()) == ["0625_x_ms_32 1a p1", "0625_x_ms_32 1a p4"]
    assert _unreviewed_groups(leaves, first) == ["0625_x_ms_32 1a p4"]
    assert _unreviewed_groups(leaves, both) == []


def _question(name: str, qid: str) -> Question:
    scheme = MarkScheme.model_validate(_read(name))
    leaf = scheme.get_question_by_id(qid)
    assert leaf is not None
    return leaf


@pytest.mark.parametrize(("name", "qid"), sorted(RULED))
def test_a_ruled_leaf_scores_the_answer_then_its_c_row_then_its_c1_steps(
    name: str, qid: str
) -> None:
    leaf = _question(name, qid)
    top_c = leaf.answer_points[1].marks

    assert leaf.scoring_rule is not None
    assert leaf.scoring_rule.model_dump(mode="json") == _EXPECTED_RULE
    assert [p.is_alternative for p in leaf.answer_points] == [False] * 4
    assert _group_capped_total(leaf, {"p1"})[0] == leaf.marks
    assert _group_capped_total(leaf, {"p2"})[0] == top_c
    # The two C1 rows add; the C row supersedes them; none of it reaches the answer mark.
    assert _group_capped_total(leaf, {"p3", "p4"})[0] == 2
    assert _group_capped_total(leaf, {"p2", "p3", "p4"})[0] == top_c
    assert _group_capped_total(leaf, {"p3"})[0] == 1


def _baseline(leaf: Question) -> Question:
    """The leaf as it was before: its C rows either/or members that add, no flag, no rule."""
    ruled = leaf.scoring_rule is not None
    points = [
        p.model_copy(
            update={
                "exclusive": False,
                "is_alternative": p.is_alternative
                or (ruled and p.math_mark_type == MathMarkType.C),
            }
        )
        for p in leaf.answer_points
    ]
    return leaf.model_copy(update={"answer_points": points, "scoring_rule": None})


def _edited_leaves() -> list[tuple[str, Question]]:
    out = []
    for name in EDITED_FILES:
        scheme = MarkScheme.model_validate(_read(name))
        for leaf in scheme.all_questions_flat():
            flagged = any(p.exclusive for p in leaf.answer_points)
            if not leaf.parts and (flagged or leaf.scoring_rule is not None):
                out.append((name, leaf))
    return out


def test_the_edit_touches_the_leaves_it_names() -> None:
    edited = _edited_leaves()

    assert len(edited) == 77
    assert sum(1 for _, leaf in edited if leaf.scoring_rule is not None) == len(RULED)
    assert {(n, q.id) for n, q in edited if q.scoring_rule is not None} == RULED


def test_no_awarded_set_gains_and_every_set_holding_the_answer_is_unchanged() -> None:
    lowered_leaves = 0
    for name, leaf in _edited_leaves():
        before = _baseline(leaf)
        ids = [p.id for p in leaf.answer_points]
        lowered = 0
        for size in range(len(ids) + 1):
            for subset in itertools.combinations(ids, size):
                now = _group_capped_total(leaf, set(subset))[0]
                then = _group_capped_total(before, set(subset))[0]
                assert now <= then, (name, leaf.id, subset)
                if "p1" in subset:
                    assert now == then, (name, leaf.id, subset)
                lowered += now < then
        lowered_leaves += lowered > 0
        assert lowered, f"{name} {leaf.id}: the edit changes no mark"

    assert lowered_leaves == 77


def test_9a_ii_prints_one_c1_row_so_the_leaf_is_one_ladder() -> None:
    """The print has A3, (C2) and ONE (C1) row whose second line is the "OR" wording."""
    leaf = _question("0625_m23_ms_32", "9a_ii")

    assert [(p.math_mark_type, p.marks) for p in leaf.answer_points] == [
        (MathMarkType.A, 3),
        (MathMarkType.C, 2),
        (MathMarkType.C, 1),
    ]
    assert leaf.answer_points[2].point.endswith(
        "power \u00d7 time \u00d7 cost of 1 kW h OR number of kW h \u00d7 cost of 1 kW h"
    )
    assert [p.exclusive for p in leaf.answer_points] == [False, True, True]
    assert leaf.scoring_rule is None
    # best row: the substitution row and its formula row do not add to the answer mark.
    assert _group_capped_total(leaf, {"p1"})[0] == 3
    assert _group_capped_total(leaf, {"p2", "p3"})[0] == 2
    assert _group_capped_total(leaf, {"p3"})[0] == 1


def test_a_flagged_ladder_no_longer_reaches_full_marks_without_the_answer() -> None:
    leaf = _question("0625_s25_ms_32", "2a")  # A3 / C2 / C1

    assert _group_capped_total(_baseline(leaf), {"p2", "p3"})[0] == 3
    assert _group_capped_total(leaf, {"p2", "p3"})[0] == 2


def test_the_data_check_finds_no_group_left_to_review(tmp_path: Path) -> None:
    for name in EDITED_FILES:
        shutil.copy(_SCHEMES / f"{name}.json", tmp_path / f"{name}.json")
    spec = importlib.util.spec_from_file_location("check_exclusive_flags_corpus", _SCRIPT)
    assert spec is not None and spec.loader is not None
    check = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = check
    spec.loader.exec_module(check)

    counts, mixed, no_effect = check.check(tmp_path)

    assert no_effect == []
    assert mixed == []
    assert counts["flagged_leaves"] == 70
