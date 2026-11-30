"""``round_half_up``: whole numbers the way JS ``Math.round`` makes them (lane L7)."""

from __future__ import annotations

import pytest

from lemely.core.rounding import exact_percent, marks_for_percent, percent_of, round_half_up


@pytest.mark.parametrize(
    ("value", "expected"),
    [(62.5, 63), (61.5, 62), (0.5, 1), (62.4, 62), (0.0, 0), (99.5, 100), (-2.5, -2), (-2.6, -3)],
)
def test_round_half_up_matches_js_math_round(value: float, expected: int) -> None:
    assert round_half_up(value) == expected


@pytest.mark.parametrize(("awarded", "maximum"), [(23, 40), (46, 80), (69, 120)])
def test_percent_of_agrees_with_the_stored_two_decimal_percentage(
    awarded: int, maximum: int
) -> None:
    """23/40 is 57.5 as stored: one screen must not show 57 where another shows 58."""
    assert exact_percent(awarded, maximum) == 57.5
    assert percent_of(awarded, maximum) == 58


def test_percent_of_handles_no_marks() -> None:
    assert exact_percent(0, 0) == 0.0
    assert percent_of(0, 0) == 0


@pytest.mark.parametrize(
    ("boundary", "maximum", "expected"),
    [(56.0, 100, 56), (44.29, 70, 31), (6.67, 60, 4), (0.0, 40, 0), (100.0, 40, 40)],
)
def test_marks_for_percent_is_the_smallest_mark_that_clears_a_stored_boundary(
    boundary: float, maximum: int, expected: int
) -> None:
    """56/100 (ceil said 57); 31/70 is 44.29 (ceil said 32); 4/60 is 6.67 (ceil said 5)."""
    got = marks_for_percent(boundary, maximum)
    assert got == expected
    assert exact_percent(got, maximum) >= boundary
    assert got == 0 or exact_percent(got - 1, maximum) < boundary
