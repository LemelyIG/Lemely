"""Shared grade-boundary computations for the student and parent portals (D2).

Two entry points, both backed by :class:`~lemely.io.grade_boundaries
.GradeBoundaryStore` and nothing else:

* :func:`boundary_rail` — every grade the store resolves for a paper, as
  marks-needed thresholds, for the boundary bar shown on ``PaperResult`` and
  parent ``SubjectDetail``.
* :func:`next_grade_distance` — distance from one recorded paper to the next
  grade up, moved verbatim from ``lemely.web.routers.parent`` so the parent
  router and (via :func:`boundary_rail`'s sibling behaviour) any other
  caller resolve boundaries through one seam, not two.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from lemely.core.history import GRADE_ORDER
from lemely.db.models.enums import BoundarySource
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.web.schemas_parent import GradeBoundaryDistanceDTO

if TYPE_CHECKING:
    from lemely.core.history import PaperRecord
    from lemely.core.schemas import ExamMetadata


@dataclass(frozen=True, slots=True)
class GradeBoundary:
    """One grade's marks threshold on a paper's boundary rail."""

    grade: str
    min_mark: int


@dataclass(frozen=True, slots=True)
class BoundaryRail:
    """Every grade a paper's boundaries resolve to, descending (``A*`` first).

    ``estimated`` mirrors :class:`~lemely.io.grade_boundaries.GradeBoundaryStore`'s
    fallback chain: ``False`` only when the resolution used a real, published
    boundary set for this exact paper variant (``BoundarySource.exact``);
    ``True`` for either fallback rung, which is why the field is a single
    boolean rather than the three-way source tag — the UI only ever needs to
    know "trust this rail outright" vs. "this is an estimate".
    """

    boundaries: list[GradeBoundary] = field(default_factory=list)
    estimated: bool = False


def boundary_rail(
    metadata: ExamMetadata,
    maximum_marks: int,
    *,
    store: GradeBoundaryStore | None = None,
) -> BoundaryRail:
    """Resolve every :data:`~lemely.core.history.GRADE_ORDER` grade the store has for this paper.

    ``min_mark`` is ``ceil(pct / 100 * maximum_marks)`` per grade. A grade
    missing from the resolved boundary map is omitted, so the rail can be
    shorter than the full ladder; an empty resolved map (no data at all)
    returns an empty ``boundaries`` list rather than raising — the caller's
    ``BoundaryBar`` already has its own "not available" state for that.
    """
    resolved_store = store if store is not None else GradeBoundaryStore()
    boundaries, source = resolved_store.resolve(metadata)
    rail = [
        GradeBoundary(grade=grade, min_mark=math.ceil((boundaries[grade] / 100.0) * maximum_marks))
        for grade in GRADE_ORDER
        if grade in boundaries
    ]
    estimated = BoundarySource(source) is not BoundarySource.exact
    return BoundaryRail(boundaries=rail, estimated=estimated)


def next_grade_distance(record: PaperRecord) -> GradeBoundaryDistanceDTO | None:
    """Distance from ``record`` to the next grade up (P-03's "3 marks from an A").

    Generalizes ``student.py``'s ``_result_header_fields`` (which only ever
    resolves the A boundary) to "the grade immediately above whichever grade
    the child is currently on". ``None`` when the child is already on the
    best grade (``A*`` — there is no grade above it) or the boundary table
    carries no threshold for the next grade up; ``marksNeeded`` is clamped to
    zero rather than going negative.
    """
    if record.grade not in GRADE_ORDER:
        return None
    idx = GRADE_ORDER.index(record.grade)
    if idx == 0:
        return None
    next_grade = GRADE_ORDER[idx - 1]
    boundaries, _ = GradeBoundaryStore().resolve(record.metadata)
    threshold_pct = boundaries.get(next_grade)
    if threshold_pct is None or record.maximum_marks <= 0:
        return None
    threshold_marks = math.ceil((threshold_pct / 100.0) * record.maximum_marks)
    marks_needed = max(threshold_marks - record.awarded_marks, 0)
    summary = (
        f"{marks_needed} marks from a {next_grade}"
        if marks_needed > 0
        else f"Already at the {next_grade} boundary"
    )
    return GradeBoundaryDistanceDTO(nextGrade=next_grade, marksNeeded=marks_needed, summary=summary)


__all__ = ["BoundaryRail", "GradeBoundary", "boundary_rail", "next_grade_distance"]
