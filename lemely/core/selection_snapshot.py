"""Paper totals when a candidate may leave questions out (5070 Paper 2 until 2022).

:mod:`lemely.core.paper_selection` does the whole-question arithmetic. This module
adds what marking and review need on top of it: the rubric together with the marked
leaves of every question (:class:`PaperSelectionSnapshot`, kept on the attempt so a
teacher review can re-select after a mark changes), and the rule for building one from
a mark scheme (:func:`snapshot_for_scheme`).

A candidate who answers every optional question is counted on the best ones. A
question the marker could not score (``dropped``, ``missing``) keeps the zero it was
stored with and is already flagged for review, so it never stops the paper being
totalled: the teacher's mark replaces the zero and the best questions are chosen again.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lemely.core.paper_selection import (
    PaperSelection,
    available_marks,
    rubric_selection,
    score_paper,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from lemely.core.loose_schemas import MarkScheme

log = logging.getLogger(__name__)

#: COPY (owner approval pending): the review reason on the optional questions of a paper
#: whose rows do not fit its rubric, so the paper total is left to a teacher.
UNFIT_REVIEW_REASON = "Paper total needs a teacher: optional questions"


def with_unfit_review_reason(reason: str | None) -> str:
    """``reason`` with :data:`UNFIT_REVIEW_REASON` added once."""
    if not reason:
        return UNFIT_REVIEW_REASON
    return reason if UNFIT_REVIEW_REASON in reason else f"{reason}; {UNFIT_REVIEW_REASON}"


@dataclass(frozen=True)
class SelectionScore:
    """A paper's total under its rubric, and the leaves that do not count towards it."""

    awarded: int
    available: int
    excluded_leaves: frozenset[str]


@dataclass(frozen=True)
class PaperSelectionSnapshot:
    """The rubric and the marked leaves of each top-level question, retained per attempt.

    ``question_parts`` maps a top-level question to ``{leaf id: marks}``. Leaf scores
    are rolled up into whole questions before the optional ones are chosen.
    """

    selection: PaperSelection
    question_parts: dict[str, dict[str, int]]

    def optional_leaves(self) -> frozenset[str]:
        """Leaf ids under the optional questions.

        What a teacher must look at when the rows do not fit and the paper cannot be
        totalled under the rubric.
        """
        optional = {
            qid for section in self.selection.optional_sections for qid in section.question_ids
        }
        return frozenset(
            leaf for top, parts in self.question_parts.items() if top in optional for leaf in parts
        )

    def score(self, rows: Iterable[tuple[str, int, int]]) -> SelectionScore | None:
        """Total ``(leaf id, maximum, awarded)`` rows under the rubric.

        ``None`` when the rows are not exactly this paper's marked leaves with their
        scheme maxima and scores inside them: the caller then keeps the plain total
        rather than failing the paper, and flags the optional questions for a teacher
        (:meth:`optional_leaves`, :func:`with_unfit_review_reason`).
        """
        expected = {
            leaf: (top, maximum)
            for top, parts in self.question_parts.items()
            for leaf, maximum in parts.items()
        }
        if len(expected) != sum(map(len, self.question_parts.values())):
            return None
        scores = dict.fromkeys(self.question_parts, 0)
        seen: set[str] = set()
        for leaf, maximum, awarded in rows:
            entry = expected.get(leaf)
            if (
                entry is None
                or leaf in seen
                or maximum != entry[1]
                or type(awarded) is not int
                or not 0 <= awarded <= maximum
            ):
                return None
            seen.add(leaf)
            scores[entry[0]] += awarded
        if len(seen) != len(expected):
            return None
        maxima = {top: sum(parts.values()) for top, parts in self.question_parts.items()}
        try:
            result = score_paper(self.selection, maxima, scores)
        except ValueError:
            return None
        optional = {
            qid for section in self.selection.optional_sections for qid in section.question_ids
        }
        dropped = optional.difference(result.counted_question_ids)
        return SelectionScore(
            awarded=result.awarded,
            available=result.available,
            excluded_leaves=frozenset(
                leaf for leaf, (top, _) in expected.items() if top in dropped
            ),
        )


def _marked_leaves(scheme: MarkScheme) -> dict[str, dict[str, int]] | None:
    """Top-level question to ``{leaf id: marks}`` for the leaves the marker scores.

    A leaf has marks and no parts, as in the marker. ``None`` if an ID repeats, since
    marks then could not be told apart.
    """
    parts: dict[str, dict[str, int]] = {}
    seen: set[str] = set()
    for top in scheme.questions:
        if top.id in parts:
            return None
        leaves = parts[top.id] = {}
        pending = [top]
        while pending:
            node = pending.pop()
            if node.parts:
                pending.extend(node.parts)
            elif node.marks > 0:
                if node.id in seen:
                    return None
                seen.add(node.id)
                leaves[node.id] = node.marks
    return parts


def snapshot_for_scheme(scheme: MarkScheme) -> PaperSelectionSnapshot | None:
    """The scheme's rubric as a snapshot, or ``None`` when every question counts.

    Uses ``scheme.paper_selection`` when the scheme carries one, else the rubric for
    this paper (:func:`~lemely.core.paper_selection.rubric_selection`). The rubric is
    used only when it reproduces the paper's printed maximum; any other shape keeps
    the plain total.
    """
    parts = _marked_leaves(scheme)
    if parts is None:
        return None
    totals = {top: sum(leaves.values()) for top, leaves in parts.items()}
    meta = scheme.metadata
    selection = scheme.paper_selection or rubric_selection(
        meta.subject_code, meta.paper_number, meta.maximum_mark, list(totals.items())
    )
    if selection is None:
        return None
    try:
        available = available_marks(selection, totals)
    except ValueError:
        log.warning("paper selection names questions the scheme does not have")
        return None
    if available != meta.maximum_mark:
        log.warning(
            "paper selection disagrees with the paper maximum",
            extra={"available": available, "maximum": meta.maximum_mark},
        )
        return None
    return PaperSelectionSnapshot(selection, parts)
