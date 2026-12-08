"""Types of "mark without the missing pages" (v17 §0.1, §3.4, §3.5).

Pure: no disk, no network, no database. Callers must build ``ProvenMissing`` only
from an authorized, committed proof; these types cannot verify storage provenance.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from lemely.core.schemas import StrictModel

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from lemely.core.loose_schemas import MarkScheme, Question

# The result line (owner decision 118, 2026-12-08), the same for a list known before marking and
# one found during it. The web copy file ``web/src/lib/missingPagesCopy.ts`` carries it too, and
# ``tests/test_missing_pages_copy.py`` keeps the two equal.
MISSING_AS_ZERO_TEXT = "Missing page: scored 0."


class CompletenessBasis(StrEnum):
    """What the page proof established. ``unknown`` never gains a list."""

    UNKNOWN = "unknown"
    KNOWN_MISSING = "known_missing"
    KNOWN_MISSING_ZERO = "known_missing_zero"


class MissingListInvalid(ValueError):
    """A committed list that cannot be trusted: the run holds with ``missing_list_invalid``."""

    code = "missing_list_invalid"


def scored_leaves(mark_scheme: MarkScheme) -> list[Question]:
    """The leaves that carry marks, in paper order: the gates' own notion of a leaf."""
    return [q for q in mark_scheme.all_questions_flat() if not q.parts and q.marks > 0]


@dataclass(frozen=True)
class ProvenMissing:
    """The proven-missing questions, as committed with a ``known_*`` basis.

    The caller must check the committed generation and evidence authority before
    creating this value. Use ``from_committed`` to validate ids against the scheme.
    The type alone cannot establish provenance.
    """

    basis: CompletenessBasis
    question_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        """Reject a basis or list that cannot represent proven absence."""
        if self.basis not in (
            CompletenessBasis.KNOWN_MISSING,
            CompletenessBasis.KNOWN_MISSING_ZERO,
        ):
            raise MissingListInvalid("an unknown basis has no proven-missing list")
        if not self.question_ids or len(set(self.question_ids)) != len(self.question_ids):
            raise MissingListInvalid("the list must contain distinct questions")

    @classmethod
    def from_committed(
        cls,
        basis: CompletenessBasis,
        question_ids: Sequence[str],
        mark_scheme: MarkScheme,
        *,
        answer_pages: Mapping[str, int] | None = None,
        supplied_pages: Collection[int] | None = None,
    ) -> ProvenMissing:
        """Validate a committed list against the scheme and, when given, the page map.

        ``answer_pages`` maps a leaf to the page of its answer space and
        ``supplied_pages`` are the pages the person supplied: a leaf whose answer page
        was supplied can never be proven missing (§3.4 item 2).
        """
        if basis is CompletenessBasis.UNKNOWN:
            raise MissingListInvalid("an unknown basis has no proven-missing list")
        ids = tuple(question_ids)
        if not ids:
            raise MissingListInvalid("a known-missing basis needs at least one question")
        if len(set(ids)) != len(ids):
            raise MissingListInvalid("a question is listed twice")
        leaves = scored_leaves(mark_scheme)
        order = {q.id: position for position, q in enumerate(leaves)}
        if len(order) != len(leaves):
            raise MissingListInvalid("the scheme has duplicate scored question IDs")
        unknown = [qid for qid in ids if qid not in order]
        if unknown:
            raise MissingListInvalid(f"not a scored question of the scheme: {', '.join(unknown)}")
        positions = [order[qid] for qid in ids]
        if positions != sorted(positions):
            raise MissingListInvalid("the list is not in paper order")
        if answer_pages is not None and supplied_pages is not None:
            if any(qid not in answer_pages for qid in ids):
                raise MissingListInvalid("a listed question has no answer page")
            supplied = set(supplied_pages)
            on_supplied = [qid for qid in ids if answer_pages.get(qid) in supplied]
            if on_supplied:
                raise MissingListInvalid(f"answer on a supplied page: {', '.join(on_supplied)}")
        return cls(basis=basis, question_ids=ids)


class MissingQuestion(StrictModel):  # type: ignore[explicit-any]
    """A proven-missing question, named in the result at zero."""

    question_id: str
    maximum_marks: int
    awarded_marks: int = 0


class PartialReport(StrictModel):  # type: ignore[explicit-any]
    """The typed report of a missing-pages result: whole-paper marks, no grade.

    ``extra="forbid"`` on write and read, so a grade, boundary, forecast, trend, class
    aggregate or official attempt id cannot be added (§0.1, §3.5 item 3).
    """

    basis: CompletenessBasis
    awarded_marks: int
    total_marks: int
    percentage: int
    missing: tuple[MissingQuestion, ...] = ()
    missing_note: str | None = None
    flagged_ids: tuple[str, ...] = ()
