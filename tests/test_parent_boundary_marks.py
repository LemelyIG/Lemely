"""The parent screens name boundary marks the same way the result screen does (lane L11).

Boundaries are stored as 2 dp percents, so ``ceil(percent * maximum / 100)`` can name a mark one
too high: 53.85% of 130 is 70.005, yet 70/130 is already 53.85%. ``marks_for_percent`` is the one
helper that gets this right, so the goal line and the distance to the next grade must use it.
No database needed.
"""

from __future__ import annotations

import pytest

from lemely.core.history import PaperRecord
from lemely.core.rounding import exact_percent
from lemely.core.schemas import ExamMetadata
from lemely.web.routers import parent as parent_router
from lemely.web.routers.parent import _goal_line, _grade_boundary_distance

MAXIMUM = 130
#: 70/130 is exactly 53.85 % to 2 dp, so 70 marks reach this boundary and 69 do not.
BOUNDARY_PERCENT = 53.85


class _Store:
    def resolve(self, _metadata: object) -> tuple[dict[str, float], str]:
        return {"A": BOUNDARY_PERCENT}, "exact"


def _record(*, grade: str, awarded: int) -> PaperRecord:
    meta = ExamMetadata(
        subject_code="0625",
        paper_number=2,
        paper_variant=2,
        session_month="May/June",
        session_year=2024,
    )
    return PaperRecord(
        student_id="s",
        metadata=meta,
        awarded_marks=awarded,
        maximum_marks=MAXIMUM,
        percentage=exact_percent(awarded, MAXIMUM),
        grade=grade,
        weak_areas=[],
        recorded_at="2026-11-30T10:00:00+00:00",
        attempt_id="a1",
    )


@pytest.fixture(autouse=True)
def _boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parent_router, "GradeBoundaryStore", _Store)


def test_the_boundary_fixture_is_a_case_where_ceil_names_one_mark_too_many() -> None:
    """Non-vacuity: the naive arithmetic really does answer 71 here, the right answer is 70."""
    import math

    assert math.ceil(BOUNDARY_PERCENT / 100.0 * MAXIMUM) == 71
    assert exact_percent(70, MAXIMUM) == BOUNDARY_PERCENT


def test_the_goal_line_is_the_smallest_mark_that_reaches_the_boundary() -> None:
    assert _goal_line(_record(grade="B", awarded=60), "A") == 70


def test_the_distance_to_the_next_grade_counts_from_the_same_mark() -> None:
    distance = _grade_boundary_distance(_record(grade="B", awarded=60))
    assert distance is not None
    assert (distance.nextGrade, distance.marksNeeded) == ("A", 10)


def test_a_paper_already_on_the_boundary_is_not_told_it_needs_one_more_mark() -> None:
    distance = _grade_boundary_distance(_record(grade="B", awarded=70))
    assert distance is not None
    assert (distance.marksNeeded, distance.summary) == (0, "Already at the A boundary")
