"""The det parser flags the lower rows of a printed compensation ladder ``exclusive``.

0625 Paper 3 prints a calculation as ``A3`` (the answer), ``C2`` (the substitution) and ``C1``
(the formula). The C rows are levels of the one answer: a candidate who shows both still earns
2, never the 3 the answer mark stands for. The parser already tags them ``is_alternative``,
and an either/or group adds its awarded members up to its cap, so before the flag a
candidate who showed the formula and a wrong substitution scored 3/3 without the answer.

Rows that really add (``A3 / C1 / C1``, ``A4 / C3 / C1 / C1``) are left alone: their lower
rows are separate steps, and a flat best of them would under-credit.
"""

from __future__ import annotations

import pytest

from lemely.core.loose_schemas import AnswerPoint, MathMarkType, Question
from lemely.io.correction_ai import _group_capped_total
from lemely.io.det.columns import ColumnLayout
from lemely.io.det.routes import exclusive_ladder_rows
from lemely.io.det.rows import build_questions

_LAYOUT = ColumnLayout(q_col=0, answer_col_end=2, guidance_col=None, marks_col=2)


def _leaf(*printed: tuple[str, str], emit_scoring_rules: bool = False) -> Question:
    """The one leaf parsed from ``(answer text, marks cell)`` rows under question 1."""
    rows: list[list[str | None]] = [
        ["1" if i == 0 else None, t, m] for i, (t, m) in enumerate(printed)
    ]
    questions = build_questions(
        rows, _LAYOUT, marks_column_known=emit_scoring_rules, emit_scoring_rules=emit_scoring_rules
    )
    assert len(questions) == 1
    return questions[0]


def _point(pid: str, marks: int, kind: str, *, alt: bool) -> AnswerPoint:
    return AnswerPoint(
        id=pid, point=pid, marks=marks, math_mark_type=MathMarkType(kind), is_alternative=alt
    )


def _flags(question: Question) -> list[bool]:
    return [p.exclusive for p in question.answer_points]


def test_an_answer_with_substitution_and_formula_rows_is_a_ladder() -> None:
    leaf = _leaf(("2600 (kg)", "A3"), ("25 000 ÷ 9.8", "C2"), ("weight ÷ g", "C1"))

    assert [p.is_alternative for p in leaf.answer_points] == [False, True, True]
    assert _flags(leaf) == [False, True, True]


def test_a_ladder_scores_its_best_row_never_the_sum_of_two() -> None:
    leaf = _leaf(("2600 (kg)", "A3"), ("25 000 ÷ 9.8", "C2"), ("weight ÷ g", "C1"))

    # Substitution and formula both shown, answer wrong: 2, not 3 (red before the flag).
    assert _group_capped_total(leaf, {"p2", "p3"})[0] == 2
    assert _group_capped_total(leaf, {"p3"})[0] == 1
    assert _group_capped_total(leaf, {"p1"})[0] == 3
    assert _group_capped_total(leaf, {"p1", "p2", "p3"})[0] == 3


def test_a_ladder_beside_an_independent_mark_keeps_that_mark() -> None:
    leaf = _leaf(("96 (g)", "A3"), ("8 x 12", "C2"), ("density x volume", "C1"), ("g", "B1"))

    assert _flags(leaf) == [False, True, True, False]
    assert _group_capped_total(leaf, {"p2", "p3", "p4"})[0] == 3  # C2 + B1


@pytest.mark.parametrize(
    "printed",
    [
        # Separate steps worth C1 each: they add, to less than the answer.
        (("7.5 x 10-4 m", "A3"), ("v = fλ", "C1"), ("1.5 x 103 / 2 x 106", "C1")),
        (
            ("9.1 x 10-3 kg / s", "A4"),
            ("T = 100 - 22", "C1"),
            ("m = E / cT", "C1"),
            ("1.8 x 105", "C1"),
        ),
        # A repeated lower tariff beside a larger C row: a human decides (see the corpus test).
        (
            ("3.1 (N)", "A4"),
            ("1.5 x 0.44 = W x 0.21", "C3"),
            ("1.5 x 0.44", "C1"),
            ("moments", "C1"),
        ),
        # One lower row: best and sum agree, the flag would change nothing.
        (("0.28 N / cm", "A2"), ("k = F / x", "C1")),
    ],
)
def test_rows_that_add_or_cannot_be_told_apart_are_not_flagged(
    printed: tuple[tuple[str, str], ...],
) -> None:
    leaf = _leaf(*printed)

    assert _flags(leaf) == [False] * len(printed)


def test_a_ladder_the_parser_already_gave_a_scoring_rule_carries_no_flags() -> None:
    leaf = _leaf(
        ("2600 (kg)", "A3"),
        ("25 000 ÷ 9.8", "(C2)"),
        ("weight ÷ g", "(C1)"),
        emit_scoring_rules=True,
    )

    assert leaf.scoring_rule is not None
    assert _flags(leaf) == [False, False, False]


def test_only_c_rows_below_an_answer_mark_are_ladder_rows() -> None:
    ladder = [
        _point("p1", 3, "A", alt=False),
        _point("p2", 2, "C", alt=True),
        _point("p3", 1, "C", alt=True),
    ]
    assert exclusive_ladder_rows(ladder) == [1, 2]
    # B marks are independent marks, not compensation levels.
    assert exclusive_ladder_rows([_point("p1", 3, "B", alt=False), *ladder[1:]]) == []
    assert (
        exclusive_ladder_rows(
            [
                _point("p1", 3, "A", alt=False),
                _point("p2", 2, "B", alt=True),
                _point("p3", 1, "B", alt=True),
            ]
        )
        == []
    )


def test_levels_that_cannot_reach_the_answer_without_it_are_left_to_add() -> None:
    # A4 / C2 / C1: the two together are 3, short of the answer, so they may be steps.
    rows = [
        _point("p1", 4, "A", alt=False),
        _point("p2", 2, "C", alt=True),
        _point("p3", 1, "C", alt=True),
    ]
    assert exclusive_ladder_rows(rows) == []


def test_a_second_group_in_the_same_leaf_is_read_on_its_own() -> None:
    rows = [
        _point("p1", 3, "A", alt=False),
        _point("p2", 2, "C", alt=True),
        _point("p3", 1, "C", alt=True),
        _point("p4", 3, "A", alt=False),
        _point("p5", 1, "C", alt=True),
        _point("p6", 1, "C", alt=True),
    ]
    assert exclusive_ladder_rows(rows) == [1, 2]
