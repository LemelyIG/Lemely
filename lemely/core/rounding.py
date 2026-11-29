"""Whole-number rounding that agrees with the web screens."""

from __future__ import annotations

import math


def round_half_up(value: float) -> int:
    """Round half up, as JS ``Math.round`` does (62.5 -> 63, -2.5 -> -2).

    Python's ``round`` is banker's (62.5 -> 62), so a percent shown by the server
    and the same percent rounded in the browser would disagree on every ``.5``.
    """
    return math.floor(value + 0.5)


def exact_percent(awarded: int, maximum: int) -> float:
    """``awarded / maximum`` as a percent to 2 dp, the precision the stored attempt percentage has.

    Grades are read from this, never from the displayed whole number: 13/40 is 32.5, not 33.
    """
    return round(awarded / maximum * 100.0, 2) if maximum else 0.0


def percent_of(awarded: int, maximum: int) -> int:
    """The whole percent a screen shows for ``awarded`` of ``maximum`` (half up, from 2 dp)."""
    return round_half_up(exact_percent(awarded, maximum))


def marks_for_percent(percent: float, maximum: int) -> int:
    """The smallest whole mark whose :func:`exact_percent` reaches ``percent``.

    Boundaries are stored as 2 dp percents (31/70 is 44.29), so a plain
    ``ceil(percent * maximum / 100)`` can name a mark too high: start there, then step down while
    the mark below still clears it.
    """
    marks = math.ceil(percent * maximum / 100.0)
    while marks > 0 and exact_percent(marks - 1, maximum) >= percent:
        marks -= 1
    while marks < maximum and exact_percent(marks, maximum) < percent:
        marks += 1
    return marks
