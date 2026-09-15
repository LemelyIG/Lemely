"""Tests for `lemely.web.services.boundaries` (D2, shared student/parent boundary service).

`boundary_rail` is exercised with a fake store (no Postgres dependency —
`GradeBoundaryStore.resolve`'s only contract is duck-typed here); the two
``next_grade_distance`` cases that never reach the store (unrecognised grade,
already-best grade) are covered too. The rest of ``next_grade_distance`` is
covered against a real store by ``tests/test_web_parent.py`` (it is the same
function ``_grade_boundary_distance`` there re-exports).
"""

from __future__ import annotations

from lemely.core.history import PaperRecord
from lemely.core.schemas import ExamMetadata, WeakArea
from lemely.web.services.boundaries import GradeBoundary, boundary_rail, next_grade_distance


class _FakeStore:
    """Duck-typed stand-in for `GradeBoundaryStore` — same `resolve` contract."""

    def __init__(self, boundaries: dict[str, float], source: str) -> None:
        self._boundaries = boundaries
        self._source = source

    def resolve(self, metadata: ExamMetadata) -> tuple[dict[str, float], str]:
        return self._boundaries, self._source


def _meta(**kw: object) -> ExamMetadata:
    defaults: dict[str, object] = {
        "subject_code": "0625",
        "paper_number": 1,
        "paper_variant": 2,
        "session_month": "May/June",
        "session_year": 2020,
    }
    defaults.update(kw)
    return ExamMetadata(**defaults)  # type: ignore[arg-type]


def _paper_record(*, grade: str, awarded: int, maximum: int) -> PaperRecord:
    return PaperRecord(
        student_id="student-1",
        metadata=_meta(),
        awarded_marks=awarded,
        maximum_marks=maximum,
        percentage=(awarded / maximum) * 100 if maximum else 0.0,
        grade=grade,
        weak_areas=[
            WeakArea(
                topic="Waves", lost_marks=2, maximum_marks=10, accuracy=0.8, question_ids=["1a"]
            )
        ],
        recorded_at="2024-01-01T00:00:00+00:00",
    )


class TestBoundaryRail:
    def test_exact_source_is_not_estimated(self) -> None:
        store = _FakeStore({"A*": 90.0, "A": 80.0}, "exact")
        rail = boundary_rail(_meta(), 100, store=store)  # type: ignore[arg-type]
        assert rail.estimated is False

    def test_subject_default_source_is_estimated(self) -> None:
        store = _FakeStore({"A*": 90.0, "A": 80.0}, "subject_default")
        rail = boundary_rail(_meta(), 100, store=store)  # type: ignore[arg-type]
        assert rail.estimated is True

    def test_global_default_source_is_estimated(self) -> None:
        store = _FakeStore({"A*": 90.0, "A": 80.0}, "global_default")
        rail = boundary_rail(_meta(), 100, store=store)  # type: ignore[arg-type]
        assert rail.estimated is True

    def test_ceil_rounding(self) -> None:
        # 33.34% of 90 marks = 30.006 -> ceils to 31, never rounds down to 30.
        store = _FakeStore({"C": 33.34}, "exact")
        rail = boundary_rail(_meta(), 90, store=store)  # type: ignore[arg-type]
        assert rail.boundaries == [GradeBoundary(grade="C", min_mark=31)]

    def test_boundaries_descend_in_grade_order(self) -> None:
        store = _FakeStore({"C": 40.0, "A*": 90.0, "B": 60.0}, "exact")
        rail = boundary_rail(_meta(), 100, store=store)  # type: ignore[arg-type]
        assert [b.grade for b in rail.boundaries] == ["A*", "B", "C"]

    def test_missing_grades_are_omitted(self) -> None:
        store = _FakeStore({"A": 80.0}, "exact")
        rail = boundary_rail(_meta(), 100, store=store)  # type: ignore[arg-type]
        assert [b.grade for b in rail.boundaries] == ["A"]

    def test_empty_store_returns_empty_rail(self) -> None:
        store = _FakeStore({}, "global_default")
        rail = boundary_rail(_meta(), 100, store=store)  # type: ignore[arg-type]
        assert rail.boundaries == []
        assert rail.estimated is True


class TestNextGradeDistance:
    def test_unrecognised_grade_returns_none(self) -> None:
        record = _paper_record(grade="Z", awarded=10, maximum=100)
        assert next_grade_distance(record) is None

    def test_already_best_grade_returns_none(self) -> None:
        record = _paper_record(grade="A*", awarded=95, maximum=100)
        assert next_grade_distance(record) is None
