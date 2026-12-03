"""The pruned scheme and the contradiction check (v17 §3.2, §3.4).

``prune_scheme`` is the scheme the gates see once a proven-missing list is committed:
the listed leaves are not in it, so they are in neither G5's count nor its denominator.
``contradicts_missing`` is the check that runs on the *full-scheme* binding, before the
gates on the rebind: on the rebind a listed question's label has no question to match,
so it would only add one unplaced label, which G5 allows up to two of.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lemely.core.missing_pages.types import ProvenMissing, scored_leaves

if TYPE_CHECKING:
    from collections.abc import Collection

    from lemely.core.label_sequence import BoundStream
    from lemely.core.loose_schemas import MarkScheme, Question


def scored_ids(mark_scheme: MarkScheme) -> list[str]:
    """The ids of the scored leaves, in paper order."""
    return [q.id for q in scored_leaves(mark_scheme)]


def prune_scheme(mark_scheme: MarkScheme, missing: ProvenMissing) -> MarkScheme:
    """The scheme without the committed list. The original is not changed.

    A parent is dropped when every one of its parts is listed: left with no part it
    would turn into a marked leaf of its own.
    """
    ProvenMissing.from_committed(missing.basis, missing.question_ids, mark_scheme)
    listed = set(missing.question_ids)

    def _keep(questions: list[Question]) -> list[Question]:
        kept: list[Question] = []
        for question in questions:
            if not question.parts:
                if question.id not in listed:
                    kept.append(question)
                continue
            parts = _keep(question.parts)
            if parts:
                kept.append(question.model_copy(update={"parts": parts}))
        return kept

    return mark_scheme.model_copy(update={"questions": _keep(mark_scheme.questions)})


def contradicts_missing(
    full_binding: BoundStream,
    missing: ProvenMissing,
    *,
    pinned_pages: Collection[int] = (),
    excluded_pages: Collection[int] = (),
) -> bool:
    """Whether the evidence contradicts the proof that the listed questions are missing.

    True when a read, bound against the full scheme, aligns a label to a listed leaf (an
    aligned leaf is one the read found a label for, written or blank), or when an
    image's page proof pins to an excluded page. The caller holds the run with
    ``missing_contradicted`` and nothing is left out of gating.
    """
    listed = set(missing.question_ids)
    if any(leaf.question_id in listed for leaf in full_binding.leaves):
        return True
    # A placed label can be unaligned when its writing is unbracketed or uncertain.
    # These reasons explicitly mean that the leaf's own label has a place.
    placed_reasons = {
        "not_bracketed",
        "next_label_unreadable",
        "neighbour_left_blank",
        "writing_uncertain",
        "unplaced_label_follows",
    }
    if any(
        qid in listed and reason in placed_reasons
        for qid, reason in full_binding.unaligned_reasons.items()
    ):
        return True
    return bool(set(pinned_pages) & set(excluded_pages))
