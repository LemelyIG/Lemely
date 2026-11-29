"""``round_half_up``: whole numbers the way JS ``Math.round`` makes them (lane L7)."""

from __future__ import annotations

import pytest

from lemely.core.rounding import exact_percent, percent_of, round_half_up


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
