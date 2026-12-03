"""The gates on the supplied scope of a paper with proven-missing questions (v17 §3.2, §3.4).

The reads are the raw lists a reader handed over, bound again here against the scheme
with the committed list removed (``prune_scheme``); no model is called. The same gates
the pin runs (G1, G2, G5, G6, G7, G9) then see the supplied leaves only, with two
differences that are the point of this module:

* the listed questions are not in the rebound scheme, so they are in neither G5's count
  nor its denominator, and a question next to the cut is bracketed by the label after it
  rather than flagged;
* skipped-part exemptions are off: G5 is given no ``skipped`` value, so no unaligned
  supplied leaf is excused as a part the student skipped. Two reads ending at the same
  place cannot tell a question not attempted from final pages missing from the scan.

A late proof (``known_missing_zero``) first runs the contradiction check on the
full-scheme binding of each read, and holds a stub read there. A known-early list was
read against the pruned scheme to begin with, so only the page check applies before the
gates. Nothing here is a mark: scoring is ``score_partial``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from lemely.core.binding_gate import GateThresholds, _is_mcq, check_second_read
from lemely.core.label_sequence import bind_stream
from lemely.core.missing_pages import CompletenessBasis, scored_leaves
from lemely.core.missing_pages.rebind import contradicts_missing, prune_scheme
from lemely.io.binding.label_binder import to_bound_read
from lemely.io.binding.orchestrate import (
    _MIN_READ_LABEL_COVERAGE,
    _as_extracted,
    _label_checks,
    _label_coverage,
    _paper_failed,
    _question_scope_ids,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from lemely.core.binding import BindingCheck, StreamItem
    from lemely.core.loose_schemas import MarkScheme
    from lemely.core.missing_pages import ProvenMissing

HoldCode = Literal["missing_contradicted", "stub_read"]


@dataclass(frozen=True)
class RawRead:
    """One read as the reader gave it: the list of labels and writing, and what was dropped."""

    items: tuple[StreamItem, ...]
    drops: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ScopedGate:
    """The verdict on the supplied scope.

    ``hold_code`` is set only for the two holds this module decides before the gates; a
    gate failure holds with its checks. ``flagged_ids`` are the leaves a question-scope
    check names on the read that goes on. ``answered_ids`` are the leaves that read bound
    writing to.
    """

    verdict: Literal["pass", "hold"]
    hold_code: HoldCode | None
    checks: tuple[BindingCheck, ...]
    flagged_ids: frozenset[str]
    answered_ids: frozenset[str]
    chosen: int | None


def _hold(code: HoldCode | None, checks: Sequence[BindingCheck] = ()) -> ScopedGate:
    return ScopedGate("hold", code, tuple(checks), frozenset(), frozenset(), None)


def gate_supplied_scope(
    reads: Sequence[RawRead],
    mark_scheme: MarkScheme,
    missing: ProvenMissing,
    *,
    page_count: int,
    pinned_pages: Collection[int] = (),
    excluded_pages: Collection[int] = (),
    thresholds: GateThresholds | None = None,
) -> ScopedGate:
    """Gate the supplied scope against the scheme without ``missing``.

    Both reads must pass the paper-level checks; one cannot rescue the other.
    ``mark_scheme`` is the full resolved scheme.
    """
    if len(reads) != 2:
        return _hold(None)
    limits = thresholds or GateThresholds()
    late = missing.basis is CompletenessBasis.KNOWN_MISSING_ZERO
    pruned = prune_scheme(mark_scheme, missing)

    # The proof is judged on the full-scheme binding of each read, before the gates.
    if late:
        full = [bind_stream(list(read.items), mark_scheme) for read in reads]
        if any(
            contradicts_missing(
                binding, missing, pinned_pages=pinned_pages, excluded_pages=excluded_pages
            )
            for binding in full
        ):
            return _hold("missing_contradicted")
        stubbed = any(_label_coverage(binding) < _MIN_READ_LABEL_COVERAGE for binding in full)
    else:
        if set(pinned_pages) & set(excluded_pages):
            return _hold("missing_contradicted")
        stubbed = False

    # The exact-option and independent ink gate is not implemented yet. G9 alone
    # excludes MCQ option agreement, so no paper containing MCQ leaves may pass.
    if any(_is_mcq(leaf) for leaf in scored_leaves(pruned)):
        return _hold(None)

    bound = [bind_stream(list(read.items), pruned) for read in reads]
    if not late:
        stubbed = any(_label_coverage(binding) < _MIN_READ_LABEL_COVERAGE for binding in bound)
    if stubbed:
        return _hold("stub_read")
    converted = [
        to_bound_read(binding, page_count=page_count, drops=dict(read.drops))
        for binding, read in zip(bound, reads, strict=True)
    ]
    # ``skipped`` is deliberately not passed: exemptions are off in a proven-absence run.
    checks = [_label_checks(read, pruned, limits) for read in converted]
    compared: list[BindingCheck] = []
    if len(converted) == 2:
        one, two = (_as_extracted(read.answers) for read in converted)
        compared = [
            check_second_read(
                one,
                two,
                pruned,
                limits,
                first_unaligned=converted[0].unaligned_ids,
                second_unaligned=converted[1].unaligned_ids,
            )
        ]
    all_checks = [*checks[0], *checks[1], *compared]
    if _paper_failed(compared) or any(_paper_failed(read_checks) for read_checks in checks):
        return _hold(None, all_checks)
    flagged = _question_scope_ids(all_checks)
    if not late and flagged:
        return _hold(None, all_checks)
    chosen = 0
    return ScopedGate(
        verdict="pass",
        hold_code=None,
        checks=tuple([*checks[chosen], *compared]),
        flagged_ids=flagged,
        answered_ids=frozenset(answer.question_id for answer in converted[chosen].answers),
        chosen=chosen,
    )
