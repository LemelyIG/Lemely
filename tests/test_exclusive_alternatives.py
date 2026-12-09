"""Exclusive either/or groups ("B2 for X or B1 for Y", "M2 or M1", 0625 "A3 / C2 / C1").

Red-first: on develop every ``wrong_answer`` case below scores the full mark (the group
adds its awarded members up to its cap); with the patch it scores the best single row.
Cases are the shapes recheck6-C1/C2/A2 found in 0580_s26_ms_21 22, 0580_s26_ms_13 11a,
0580_m23_ms_42 7c, 0580_s21_ms_32 9d and the published det 0625_s25_ms_32 2a.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from lemely.core.loose_schemas import AnswerPoint, Question
from lemely.core.point_groups import group_capped_points_total, group_points
from lemely.db.self_review_repo import _PointPass, _settle_groups
from lemely.io.correction_ai import _check_coherence, _group_capped_total, _scheme_groups
from lemely.io.prompts.correction_ai import build_marker_user_prompt


def _leaf(marks: int, *rows: tuple[str, int, str, bool, bool]) -> Question:
    """rows: (id, marks, type, is_alternative, exclusive)."""
    return Question.model_validate(
        {
            "id": "q",
            "marks": marks,
            "type": "calculation",
            "answer_points": [
                {
                    "id": pid,
                    "point": pid,
                    "marks": m,
                    "math_mark_type": t,
                    "is_alternative": alt,
                    "exclusive": ex,
                }
                for pid, m, t, alt, ex in rows
            ],
        }
    )


# 0580_s26_ms_21 22: answer B3; or B2 two correct; or B1 one correct; or M1 FDs.
S26_21_22 = [
    ("p1", 3, "B", False, False),
    ("p2", 2, "B", True, True),
    ("p3", 1, "B", True, True),
    ("p4", 1, "M", True, True),
]
# 0625_s25_ms_32 2a (published det): A3 answer; C2 substitution; C1 formula.
P0625_2A = [("p1", 3, "A", False, False), ("p2", 2, "C", True, True), ("p3", 1, "C", True, True)]
# 0580_m23_ms_42 7c: answer B3; or M2; or M1; SC1.
M23_42_7C = [
    ("p1", 3, "B", False, False),
    ("p2", 2, "M", True, True),
    ("p3", 1, "M", True, True),
    ("p4", 1, "SC", True, True),
]
# 0580_s21_ms_32 9d first group: B3 28 nfww (two routes); or B2 28.6-28.7 (two);
# or M1 their (c) = 84.
S21_32_9D = [
    ("p1", 3, "B", False, False),
    ("p2", 3, "B", True, False),
    ("p3", 2, "B", True, True),
    ("p4", 2, "B", True, True),
    ("p5", 1, "M", True, True),
]


@pytest.mark.parametrize(
    ("rows", "awarded", "flagged", "unflagged"),
    [
        (S26_21_22, {"p2", "p4"}, 2, 3),  # two correct + FDs: PDF 2
        (S26_21_22, {"p2", "p3"}, 2, 3),  # two correct (one correct literally true)
        (S26_21_22, {"p3", "p4"}, 1, 2),  # one correct + FDs: PDF 1
        (S26_21_22, {"p1", "p2", "p3", "p4"}, 3, 3),  # correct answer stays full
        (P0625_2A, {"p2", "p3"}, 2, 3),  # formula + substitution, wrong answer
        (P0625_2A, {"p1"}, 3, 3),
        (M23_42_7C, {"p2", "p3"}, 2, 3),  # forgot the x2
        (M23_42_7C, {"p3", "p4"}, 1, 2),
        (S21_32_9D, {"p3", "p5"}, 2, 3),  # 28.67 from 3n-2=84
        (S21_32_9D, {"p3", "p4"}, 2, 3),  # B2 + B2FT stack
        (S21_32_9D, {"p2"}, 3, 3),  # second B3 route still full
    ],
)
def test_exclusive_group_pays_its_best_row(rows, awarded, flagged, unflagged):
    q = _leaf(3, *rows)
    assert _group_capped_total(q, awarded)[0] == flagged
    plain = _leaf(3, *[(i, m, t, a, False) for i, m, t, a, _ in rows])
    assert _group_capped_total(plain, awarded)[0] == unflagged  # develop behaviour, unchanged


def test_additive_compensation_rows_keep_sum_semantics():
    """0625 'A3 / C1 / C1' (no exclusive flag): the C rows still add, max 2 without the answer."""
    q = _leaf(
        3, ("p1", 3, "A", False, False), ("p2", 1, "C", True, False), ("p3", 1, "C", True, False)
    )
    assert _group_capped_total(q, {"p2", "p3"})[0] == 2
    assert group_points(q.answer_points, total=3, select_count=None)[0][0] == "alt:1"


def test_exclusive_group_key_and_cap():
    q = _leaf(3, *S26_21_22)
    assert {g for g in group_points(q.answer_points, total=3, select_count=None)} == {("best:1", 3)}


def test_flag_never_raises_a_mark():
    """best <= capped sum for every awarded subset: a parser that sets it cannot over-credit."""
    import itertools

    for rows in (S26_21_22, P0625_2A, M23_42_7C, S21_32_9D):
        q = _leaf(3, *rows)
        plain = _leaf(3, *[(i, m, t, a, False) for i, m, t, a, _ in rows])
        ids = [p.id for p in q.answer_points]
        for r in range(len(ids) + 1):
            for sub in itertools.combinations(ids, r):
                assert (
                    _group_capped_total(q, set(sub))[0] <= _group_capped_total(plain, set(sub))[0]
                )


def test_dump_unchanged_when_not_exclusive():
    p = AnswerPoint(id="p1", point="x", marks=1)
    assert "exclusive" not in p.model_dump()
    assert (
        AnswerPoint(id="p1", point="x", marks=1, exclusive=True).model_dump()["exclusive"] is True
    )
    assert "exclusive" not in AnswerPoint.model_json_schema()["properties"]


def test_coherence_flags_a_summed_claim_on_an_exclusive_group():
    q = _leaf(3, *S26_21_22)
    _, groups = _scheme_groups(q)
    reason = _check_coherence(q, ["p2", "p4"], 3, groups=groups)
    assert reason is not None and "between 2 and 2" in reason
    assert _check_coherence(q, ["p2", "p4"], 2, groups=groups) is None


def test_self_review_cannot_stack_exclusive_rows():
    """Student self-marks the B1 row on top of an awarded B2: no mark moves."""

    def row(pid, tariff, awarded):
        return SimpleNamespace(
            point_id=pid, tariff=tariff, awarded=awarded, group_key="best:1", group_max_marks=3
        )

    passes = [
        _PointPass(point=row("p1", 3, False), earned=False, granted=False, judge_reason=None),
        _PointPass(point=row("p2", 2, True), earned=True, granted=False, judge_reason=None),
        _PointPass(point=row("p3", 1, False), earned=True, granted=True, judge_reason=None),
    ]
    assert _settle_groups(passes) == 0
    assert passes[2].absorbed_by_group
    # Same rows as a plain alt group (develop): the grant lifts the group to 3.
    for p in passes:
        p.point.group_key = "alt:1"
        p.mark_changed = p.absorbed_by_group = False
    assert _settle_groups(passes) == 1


def test_self_review_mixed_direction_grants_on_a_best_group():
    """A3 up and C1 down on a ladder where C2 and C1 are awarded: the group goes 2 -> 3.

    The mixed-direction walk folds a best group by max, not by sum. The delta is the
    difference of the group credits (G(after) - G(before) = 3 - 2), and the C1 removal is
    absorbed because the best row still covers it. Summed (the alt group), the same rows
    move nothing and the C1 removal looks like a change, so this test goes red if the walk
    or the credit forgets the best fold.
    """

    def row(pid, tariff, awarded, key):
        return SimpleNamespace(
            point_id=pid, tariff=tariff, awarded=awarded, group_key=key, group_max_marks=3
        )

    def passes(key):
        return [
            _PointPass(
                point=row("p1", 3, False, key), earned=True, granted=True, judge_reason=None
            ),
            _PointPass(
                point=row("p2", 2, True, key), earned=True, granted=False, judge_reason=None
            ),
            _PointPass(
                point=row("p3", 1, True, key), earned=False, granted=True, judge_reason=None
            ),
        ]

    best = passes("best:1")
    assert _settle_groups(best) == 1
    assert [(p.mark_changed, p.absorbed_by_group) for p in best] == [
        (True, False),
        (False, False),
        (False, True),
    ]
    alt = passes("alt:1")
    assert _settle_groups(alt) == 0
    assert [(p.mark_changed, p.absorbed_by_group) for p in alt] == [
        (True, False),
        (False, False),
        (True, False),
    ]


def test_marker_prompt_explains_exclusive_rows_only_when_present():
    q = _leaf(3, *S26_21_22)
    assert "EXCLUSIVE ALTERNATIVES" in build_marker_user_prompt(q, "7 6 9", equivalence_gate=True)
    plain = _leaf(3, *[(i, m, t, a, False) for i, m, t, a, _ in S26_21_22])
    assert "EXCLUSIVE ALTERNATIVES" not in build_marker_user_prompt(
        plain, "7 6 9", equivalence_gate=True
    )


def test_group_capped_points_total_best_prefix():
    assert group_capped_points_total([(2, "best:1", 3), (1, "best:1", 3)], total=3) == 2
    assert group_capped_points_total([(2, "alt:1", 3), (1, "alt:1", 3)], total=3) == 3
