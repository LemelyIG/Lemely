"""Mark-total reconciliation: compare leaf-mark sum to metadata.maximum_mark.

When the deterministic parser produces a result whose leaf-mark total does not
match the paper's stated maximum mark, that is a strong signal that something
went wrong (wrong column detected, phantom questions, marks defaulted, etc.).

The reconciler raises ``ParseError`` so the ``ChainedMarkSchemeParser`` can
route the paper to Gemini instead of writing a silently-wrong JSON output.

Both triggers are configurable through ``DetParserSettings``:
- ``escalate_on_mark_mismatch`` (default True) + ``mark_reconcile_tolerance`` (default 0)
- ``escalate_on_defaulted_marks`` (default True)

Passing ``escalate_on_mark_mismatch=False`` turns the reconciler into a
warning-only reporter (useful during development / debugging).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from lemely.core.paper_selection import PaperSelection, available_marks, rubric_selection
from lemely.runtime.errors import ParseError

if TYPE_CHECKING:
    from lemely.core.loose_schemas import MarkSchemeMetadata, Question

log = structlog.get_logger(__name__)


_SUM_EXEMPT_TYPES = frozenset({"levels_based", "indicative_content", "mcq"})


def _primary_sum_breaches(questions: list[Question]) -> list[str]:
    """Ids of leaf questions whose FILTERED primary point sum exceeds their tariff.

    ``Question.validate_mark_point_sum`` already states this invariant, and
    states it correctly — excluding ``is_alternative`` and ``is_optional``
    points, which are supposed to exceed the tariff because only some are
    credited. **But it never runs on det output.** It is a
    ``model_validator(mode="after")``, so it fires on ``model_validate``, and
    ``rows.py`` assigns ``marks`` and ``answer_points`` *after* construction;
    pydantic's ``revalidate_instances`` defaults to ``never``, so wrapping the
    mutated Question in a ``MarkScheme`` does not re-check it either.

    Measured: **4 questions across the 479 source schemes** reach output in
    breach, unflagged.

    Mirrors the validator's own exemptions rather than inventing new ones.
    """
    breaches: list[str] = []
    for q in questions:
        if q.parts:
            breaches.extend(_primary_sum_breaches(q.parts))
            continue
        if getattr(q.type, "value", q.type) in _SUM_EXEMPT_TYPES:
            continue
        if q.scoring_rule is not None:
            continue  # the validator leaves a ruled leaf to its rule
        points = q.answer_points or []
        if not points or (q.marks or 0) <= 0:
            continue
        primary = sum(
            p.marks or 0
            for p in points
            if not p.is_alternative and not getattr(p, "is_optional", False)
        )
        if primary > q.marks:
            breaches.append(q.id)
    return breaches


def _leaf_ids(questions: list[Question]) -> list[str]:
    """Every leaf question's id, in document order, WITH duplicates kept."""
    out: list[str] = []
    for q in questions:
        if q.parts:
            out.extend(_leaf_ids(q.parts))
        else:
            out.append(q.id)
    return out


def _leaves_with_minted_marks(questions: list[Question]) -> list[str]:
    """Ids of leaf questions holding a point whose mark was minted, not read."""
    out: list[str] = []
    for q in questions:
        if q.parts:
            out.extend(_leaves_with_minted_marks(q.parts))
        elif any(p.marks_defaulted for p in q.answer_points or []):
            out.append(q.id)
    return out


def _leaf_marks(questions: list[Question]) -> int:
    """Recursively sum marks for all leaf questions (those with no sub-parts)."""
    total = 0
    for q in questions:
        if q.parts:
            total += _leaf_marks(q.parts)
        else:
            total += q.marks
    return total


def paper_selection(
    questions: list[Question], metadata: MarkSchemeMetadata
) -> PaperSelection | None:
    """The optional section of this paper, when the parsed questions fit its rubric.

    The rubric is the paper's (``core.paper_selection.rubric_selection``): the mark
    scheme does not print it. Any other shape returns ``None`` and the plain total
    check applies.
    """
    return rubric_selection(
        metadata.subject_code,
        metadata.paper_number,
        metadata.maximum_mark,
        [(question.id, _leaf_marks([question])) for question in questions],
    )


def check(
    questions: list[Question],
    metadata: MarkSchemeMetadata,
    escalate_on_mark_mismatch: bool = True,
    mark_reconcile_tolerance: int = 0,
    escalate_on_defaulted_marks: bool = True,
    escalate_on_duplicate_leaf_ids: bool = False,
    escalate_on_primary_sum_breach: bool = False,
    source: str = "",
) -> None:
    """Self-check the parsed questions against the paper's stated maximum mark.

    Args:
        questions: Top-level question list from the state machine.
        metadata: Parsed metadata (provides ``maximum_mark``).
        escalate_on_mark_mismatch: Whether to raise ``ParseError`` on a mark
            total mismatch that exceeds the tolerance.
        mark_reconcile_tolerance: Allowed absolute deviation between the parsed
            leaf-mark total and ``metadata.maximum_mark``.  Defaults to 0 (strict).
        escalate_on_defaulted_marks: Whether to raise ``ParseError`` when any
            leaf question has marks derived from the 1-mark default (i.e. the
            marks cell was unparseable).

            Armed. A minted mark is a guess: it is right for B1/M1/A1 and
            wrong for B2/B3, and where it is wrong the total can still
            reconcile when another leaf errs the other way. #38 left this
            unarmed when 44% of det-parsed papers carried a minted point;
            with per-table layouts that is 14 of 748 reconciling schemes
            (0580 3, 0610 2, 0625 8, 5070 1), so rejecting them is affordable.
        escalate_on_duplicate_leaf_ids: Whether to raise ``ParseError`` when two
            leaf questions in the same paper share an id.

            This function's default stays False for direct callers; the parser
            passes ``DetParserSettings.escalate_on_duplicate_leaf_ids``, which
            is True. Leaf identity is ``(paper_id, question_id)`` (DA6), so
            duplicates COLLAPSE two different questions into one leaf: one
            part is marked against the other's tariff.

            It is also **orthogonal to the mark total**: measured over 477
            parsed source schemes, **14 of the 333 that reconcile with their
            printed maximum exactly still carry duplicates**, so
            ``escalate_on_mark_mismatch`` cannot see it.
        escalate_on_primary_sum_breach: Whether to raise ``ParseError`` when a
            leaf question's FILTERED primary point sum exceeds its tariff
            (#39 bullet 1).

            **Defaults to False — reported, not blocking.** The invariant is
            already written, and written correctly, on
            :meth:`Question.validate_mark_point_sum`; what it lacks is
            enforcement on det output (see :func:`_primary_sum_breaches`).
            Arming routes the paper to the Gemini fallback, which #166/DA35
            measured failing on roughly half the schemes det cannot parse —
            the same cost-and-coverage call as
            ``escalate_on_duplicate_leaf_ids`` above.

            **The UNDER-sum direction #39 bullet 2 asks for is deliberately
            absent.** Measured over **13,690** det questions carrying answer
            points, it would fire **zero** times: ``rows.py`` derives ``q.marks``
            from the filtered primary sum, so under-summing is impossible by
            construction on this path. A gate that cannot fire is not a gate.
            The direction only has meaning on the **Gemini** path, which is
            exactly the missing paper-level aggregate of #39 bullet 3.
        source: Human-readable label for log messages (e.g. the PDF filename).
    """
    breaches = _primary_sum_breaches(questions)
    if breaches:
        sum_ctx = {
            "source": source or metadata.source_document or "?",
            "questions": breaches,
        }
        sum_msg = (
            f"Primary mark-point sum exceeds the tariff in {sum_ctx['source']}: "
            f"{', '.join(breaches)}"
        )
        if escalate_on_primary_sum_breach:
            log.warning("primary_point_sum_exceeds_marks_escalating", **sum_ctx)
            raise ParseError(sum_msg)
        log.warning("primary_point_sum_exceeds_marks", **sum_ctx)

    ids = _leaf_ids(questions)
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        dup_ctx = {
            "source": source or metadata.source_document or "?",
            "duplicate_ids": duplicates,
            "leaves": len(ids),
            "leaves_lost_to_collapse": len(ids) - len(set(ids)),
        }
        dup_msg = (
            f"Duplicate leaf question ids in {dup_ctx['source']}: "
            f"{', '.join(duplicates)} — {dup_ctx['leaves_lost_to_collapse']} of "
            f"{len(ids)} leaves collapse under (paper_id, question_id) identity"
        )
        if escalate_on_duplicate_leaf_ids:
            log.warning("duplicate_leaf_ids_escalating", **dup_ctx)
            raise ParseError(dup_msg)
        log.warning("duplicate_leaf_ids", **dup_ctx)

    minted = _leaves_with_minted_marks(questions)
    if minted:
        minted_ctx = {"source": source or metadata.source_document or "?", "questions": minted}
        if escalate_on_defaulted_marks:
            log.warning("minted_marks_escalating", **minted_ctx)
            raise ParseError(
                f"Marks minted, not read, in {minted_ctx['source']}: {', '.join(minted)} — "
                "the marks cell was absent or unparseable and 1 was assumed"
            )
        log.warning("minted_marks", **minted_ctx)

    maximum_mark = metadata.maximum_mark
    selection = paper_selection(questions, metadata)
    if selection is None:
        computed = _leaf_marks(questions)
    else:
        computed = available_marks(
            selection, {question.id: _leaf_marks([question]) for question in questions}
        )
    discrepancy = abs(computed - maximum_mark)

    log_ctx = {
        "source": source or metadata.source_document or "?",
        "computed_total": computed,
        "maximum_mark": maximum_mark,
        "discrepancy": discrepancy,
        "tolerance": mark_reconcile_tolerance,
    }

    if discrepancy == 0:
        log.debug("mark_total_ok", **log_ctx)
        return

    if discrepancy <= mark_reconcile_tolerance:
        log.info("mark_total_within_tolerance", **log_ctx)
        return

    # Discrepancy exceeds tolerance
    msg = (
        f"Mark total mismatch for {log_ctx['source']}: "
        f"parsed {computed}, expected {maximum_mark} "
        f"(discrepancy {discrepancy} > tolerance {mark_reconcile_tolerance})"
    )

    if escalate_on_mark_mismatch:
        log.warning("mark_total_mismatch_escalating", **log_ctx)
        raise ParseError(msg)
    else:
        log.warning("mark_total_mismatch_warning", **log_ctx)
