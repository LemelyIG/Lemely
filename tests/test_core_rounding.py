"""``round_half_up``: whole numbers the way JS ``Math.round`` makes them (lane L7)."""

from __future__ import annotations

import pytest

from lemely.core.rounding import round_half_up


@pytest.mark.parametrize(
    ("value", "expected"),
    [(62.5, 63), (61.5, 62), (0.5, 1), (62.4, 62), (0.0, 0), (99.5, 100), (-2.5, -2), (-2.6, -3)],
)
def test_round_half_up_matches_js_math_round(value: float, expected: int) -> None:
    assert round_half_up(value) == expected
