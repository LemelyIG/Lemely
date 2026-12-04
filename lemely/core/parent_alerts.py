"""When a parent is told there is something to look at (lane L11).

Pure: no clock, no database. The trigger lives here, in two named constants and one
function, so it can be tuned in one place.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from lemely.core.history import is_grade_bearing

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lemely.core.history import PaperRecord

#: How far below the recent mean the latest paper must sit, in percentage points.
LOOK_AT_DROP_POINTS: Final = 15.0

#: How many earlier same-subject grade-bearing papers the mean is taken over.
LOOK_AT_HISTORY_PAPERS: Final = 3


def look_at_reason(previous: Sequence[PaperRecord], latest: PaperRecord) -> bool:
    """Whether ``latest`` is a notable drop.

    True when ``latest`` is at least ``LOOK_AT_DROP_POINTS`` percentage points below the
    mean of ``previous``, and ``previous`` holds exactly ``LOOK_AT_HISTORY_PAPERS`` grade-bearing
    papers of the same subject. No missed-paper alerts: there is no due-date signal yet.
    """
    same = [
        p
        for p in previous
        if p.metadata.subject_code == latest.metadata.subject_code and is_grade_bearing(p)
    ]
    if len(same) != LOOK_AT_HISTORY_PAPERS or not is_grade_bearing(latest):
        return False
    mean = sum(p.percentage for p in same) / len(same)
    return mean - latest.percentage >= LOOK_AT_DROP_POINTS


__all__ = ["LOOK_AT_DROP_POINTS", "LOOK_AT_HISTORY_PAPERS", "look_at_reason"]
