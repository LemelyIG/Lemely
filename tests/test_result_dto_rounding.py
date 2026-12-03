"""``build_result_dto`` rounds a percentage half up, as the web screens do.

One builder serves ``GET /student/result/{id}`` and the parent's read-only
``GET /parent/children/{child}/papers/{id}``, so both inherit this arithmetic. The cases sit on
``.5`` (where Python's ``round`` is banker's: 62.5 -> 62) and on a boundary stored as a 2 dp
percent.
"""

from __future__ import annotations

import pytest

from lemely.core.history import PaperRecord
from lemely.core.schemas import ExamMetadata
from lemely.web import result_dto


class _Store:
    """A resolved A boundary of 56.00%, matched on the exact variant."""

    def resolve(self, _metadata: ExamMetadata) -> tuple[dict[str, float], str]:
        return {"A": 56.0}, "exact"


def _record(awarded: int, maximum: int, percentage: float) -> PaperRecord:
    return PaperRecord(
        student_id="s1",
        metadata=ExamMetadata(
            subject_code="0625",
            paper_number=2,
            paper_variant=2,
            session_month="May/June",
            session_year=2020,
        ),
        awarded_marks=awarded,
        maximum_marks=maximum,
        percentage=percentage,
        grade="B",
        weak_areas=[],
        recorded_at="2020-06-01T10:00:00+00:00",
    )


@pytest.mark.parametrize(
    ("awarded", "maximum", "percentage", "shown"),
    [(25, 40, 62.5, 63), (1, 8, 12.5, 13), (33, 40, 82.5, 83), (14, 40, 35.0, 35)],
)
def test_pct_and_rail_position_round_half_up(
    monkeypatch: pytest.MonkeyPatch, awarded: int, maximum: int, percentage: float, shown: int
) -> None:
    """The headline percent and the rail position are the same whole number, half up."""
    monkeypatch.setattr(result_dto, "GradeBoundaryStore", _Store)
    dto = result_dto.build_result_dto(_record(awarded, maximum, percentage))
    assert dto.pct == shown
    assert dto.railLeft == shown


def test_rail_foot_names_the_smallest_mark_that_reaches_the_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """56% of 40 is 22.4, so 23 is the first whole mark that clears it (22/40 is 55%)."""
    monkeypatch.setattr(result_dto, "GradeBoundaryStore", _Store)
    dto = result_dto.build_result_dto(_record(25, 40, 62.5))
    assert dto.railFoot == "A boundary sat at 23/40"
