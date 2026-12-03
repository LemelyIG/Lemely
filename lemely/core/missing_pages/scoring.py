"""Scoring with proven-missing questions at zero over the whole paper (v17 §3.5, N5)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lemely.core.missing_pages.types import (
    MISSING_AS_ZERO_TEXT,
    MissingQuestion,
    PartialReport,
    ProvenMissing,
    scored_leaves,
)
from lemely.core.rounding import percent_of

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from lemely.core.loose_schemas import MarkScheme


def score_partial(
    mark_scheme: MarkScheme,
    awarded: Mapping[str, int],
    missing: ProvenMissing,
    *,
    flagged_ids: Sequence[str] = (),
) -> PartialReport:
    """Marks over the whole paper: the listed questions score zero, nothing leaves the total.

    ``awarded`` holds one mark for every *supplied* scored leaf (a blank one is 0); a
    supplied leaf without an entry is an error rather than a zero, so a question can
    only be zero-filled by the committed list. A mark for a listed question is an error
    too: the contradiction check should have held the run before scoring. The same rule
    serves a list known before marking and one found during it.
    """
    ProvenMissing.from_committed(missing.basis, missing.question_ids, mark_scheme)
    leaves = scored_leaves(mark_scheme)
    listed = set(missing.question_ids)
    supplied = [q for q in leaves if q.id not in listed]
    stray = sorted(listed & set(awarded))
    if stray:
        raise ValueError(f"a mark was given for a listed question: {', '.join(stray)}")
    absent = [q.id for q in supplied if q.id not in awarded]
    if absent:
        raise ValueError(f"a supplied question has no mark: {', '.join(absent)}")
    for q in supplied:
        if not 0 <= awarded[q.id] <= q.marks:
            raise ValueError(f"mark for {q.id} is outside 0 to {q.marks}")
    total = sum(q.marks for q in leaves)
    earned = sum(awarded[q.id] for q in supplied)
    return PartialReport(
        basis=missing.basis,
        awarded_marks=earned,
        total_marks=total,
        percentage=percent_of(earned, total),
        missing=tuple(
            MissingQuestion(question_id=q.id, maximum_marks=q.marks)
            for q in leaves
            if q.id in listed
        ),
        missing_note=MISSING_AS_ZERO_TEXT if listed else None,
        flagged_ids=tuple(flagged_ids),
    )
