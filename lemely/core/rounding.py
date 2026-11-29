"""Whole-number rounding that agrees with the web screens."""

from __future__ import annotations

import math


def round_half_up(value: float) -> int:
    """Round half up, as JS ``Math.round`` does (62.5 -> 63, -2.5 -> -2).

    Python's ``round`` is banker's (62.5 -> 62), so a percent shown by the server
    and the same percent rounded in the browser would disagree on every ``.5``.
    """
    return math.floor(value + 0.5)
