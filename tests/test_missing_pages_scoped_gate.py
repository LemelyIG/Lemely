"""The gates on the supplied scope of a proven-missing paper (v17 §3.2, §3.4 reds).

A scheme of 40 scored leaves with the last ten proven missing, unless a test says
otherwise. Reads are the lists a reader hands over (labels and writing, in order), so
every number here comes from the real ``bind_stream`` and the real checks.
"""

from __future__ import annotations

import pytest

from lemely.core.binding import SeenLabel, SeenWriting, StreamItem
from lemely.core.binding_gate import GateThresholds, check_label_coverage, skipped_parts
from lemely.core.label_sequence import bind_stream
from lemely.core.loose_schemas import MarkScheme, Question
from lemely.core.missing_pages import CompletenessBasis, ProvenMissing
from lemely.core.schemas import ExtractedAnswers
from lemely.io.binding.scoped import RawRead, ScopedGate, gate_supplied_scope

DEFAULTS = GateThresholds()
PAGES = 8


def _scheme(count: int = 40, *, mcq: bool = False) -> MarkScheme:
    body = {"type": "mcq", "mcq_answer": "A"} if mcq else {"type": "recall"}
    return MarkScheme.model_construct(
        questions=[
            Question.model_validate({"id": str(n), "marks": 1, **body}) for n in range(1, count + 1)
        ]
    )


def _list(
    scheme: MarkScheme, lo: int, hi: int, basis=CompletenessBasis.KNOWN_MISSING_ZERO
) -> ProvenMissing:
    return ProvenMissing.from_committed(basis, [str(n) for n in range(lo, hi + 1)], scheme)


def _stream(labels: list[int], kind: str = "printed") -> list[StreamItem]:
    items: list[StreamItem] = []
    for n in labels:
        items.append(SeenLabel(page=1, text=str(n), kind=kind))  # type: ignore[arg-type]
        items.append(SeenWriting(page=1, answer=f"a{n}"))
    return items


def _reads(*label_sets: list[int], kind: str = "printed") -> list[RawRead]:
    return [RawRead(items=tuple(_stream(labels, kind))) for labels in label_sets]


def _gate(
    reads: list[RawRead], scheme: MarkScheme, missing: ProvenMissing, **kw: object
) -> ScopedGate:
    return gate_supplied_scope(reads, scheme, missing, page_count=PAGES, **kw)  # type: ignore[arg-type]


def _g5(gate: ScopedGate):
    return next(c for c in gate.checks if c.id == "G5")


def test_a_clean_supplied_scope_passes_with_nothing_flagged() -> None:
    scheme = _scheme()
    clean = list(range(1, 31))
    gate = _gate(_reads(clean, clean), scheme, _list(scheme, 31, 40))
    assert gate.verdict == "pass"
    assert gate.hold_code is None
    assert gate.flagged_ids == frozenset()


def test_the_cut_leaf_is_bracketed_not_flagged_and_listed_leaves_are_not_flagged() -> None:
    scheme = _scheme()
    clean = list(range(1, 31))
    gate = _gate(_reads(clean, clean), scheme, _list(scheme, 31, 40))
    # Q30 is bound and marked from the photo; neither Q29 nor Q30, nor a listed leaf, is flagged.
    assert gate.flagged_ids.isdisjoint({"29", "30", *map(str, range(31, 41))})
    assert "30" in gate.answered_ids


def test_a_cut_in_the_middle_brackets_the_leaf_before_it() -> None:
    scheme = _scheme()
    read = [*range(1, 15), *range(23, 41)]
    gate = _gate(_reads(read, read), scheme, _list(scheme, 15, 22))
    assert gate.verdict == "pass"
    assert gate.flagged_ids == frozenset()
    assert {"13", "14"} <= gate.answered_ids


def test_a_label_missed_at_the_edge_is_still_caught() -> None:
    scheme = _scheme()
    read = [n for n in range(1, 31) if n != 30]
    gate = _gate(_reads(read, read), scheme, _list(scheme, 31, 40))
    # Q30 is unaligned and Q29 is unbound beside it: both counted and flagged, and G5 also
    # names the answer before the gap (Q28) as it does at the pin. Q30 is not treated as listed.
    assert {"29", "30"} <= gate.flagged_ids
    assert _g5(gate).detail.startswith("2 questions had no label to line up with: 29, 30")


@pytest.mark.parametrize(
    "basis", [CompletenessBasis.KNOWN_MISSING, CompletenessBasis.KNOWN_MISSING_ZERO]
)
def test_one_failed_read_cannot_be_rescued_by_the_other(basis: CompletenessBasis) -> None:
    scheme = _scheme()
    clean = list(range(1, 31))
    misread = [n for n in clean if n not in (10, 20)]
    for first, second in ((clean, misread), (misread, clean)):
        gate = _gate(_reads(first, second), scheme, _list(scheme, 31, 40, basis))
        assert gate.verdict == "hold"


@pytest.mark.parametrize(
    "basis", [CompletenessBasis.KNOWN_MISSING, CompletenessBasis.KNOWN_MISSING_ZERO]
)
def test_a_single_read_cannot_pass_proven_absence(basis: CompletenessBasis) -> None:
    scheme = _scheme()
    gate = _gate(_reads(list(range(1, 31))), scheme, _list(scheme, 31, 40, basis))
    assert gate.verdict == "hold"


def test_a_misread_is_not_hidden_by_the_full_denominator() -> None:
    scheme = _scheme()
    # Two labels missed in both reads, each also unbinding the leaf before it: 4 supplied leaves.
    read = [n for n in range(1, 31) if n not in (10, 20)]
    gate = _gate(_reads(read, read), scheme, _list(scheme, 31, 40))
    assert "4 of 30 questions could not be lined up" in _g5(gate).detail
    # 4/30 > 0.10: held. Over the full 40 (4/40 = 0.10) it would pass.
    assert gate.verdict == "hold"


def test_a_supplied_leaf_unaligned_in_both_reads_is_still_flagged() -> None:
    scheme = _scheme()
    read = [n for n in range(1, 31) if n != 10]
    gate = _gate(_reads(read, read), scheme, _list(scheme, 31, 40))
    assert gate.verdict == "pass"
    assert {"9", "10"} <= gate.flagged_ids


def test_a_wrong_paper_script_still_fails_on_its_supplied_leaves() -> None:
    scheme = _scheme()
    other = list(range(101, 131))  # labels that line up with nothing in this scheme
    gate = _gate(_reads(other, other), scheme, _list(scheme, 31, 40))
    assert gate.verdict == "hold"


def test_a_read_that_aligns_a_listed_question_holds_as_contradicted() -> None:
    scheme = _scheme()
    clean = list(range(1, 31))
    stray = [*clean, 35, 36, 37]
    gate = _gate(_reads(clean, stray), scheme, _list(scheme, 31, 40))
    assert (gate.verdict, gate.hold_code) == ("hold", "missing_contradicted")
    assert gate.checks == ()


def test_a_page_pinned_to_an_excluded_page_holds_as_contradicted() -> None:
    scheme = _scheme()
    clean = list(range(1, 31))
    gate = _gate(
        _reads(clean, clean),
        scheme,
        _list(scheme, 31, 40),
        pinned_pages={1, 7},
        excluded_pages={7, 8},
    )
    assert (gate.verdict, gate.hold_code) == ("hold", "missing_contradicted")


def test_a_stub_read_holds_on_the_full_scheme_binding() -> None:
    scheme = _scheme()
    clean = list(range(1, 31))
    stub = list(range(1, 6))  # a reply that closed its list early
    gate = _gate(_reads(clean, stub), scheme, _list(scheme, 31, 40))
    assert (gate.verdict, gate.hold_code) == ("hold", "stub_read")


def test_skipped_part_exemptions_are_off_in_a_proven_absence_run() -> None:
    scheme = _scheme()
    # A hand-labelled sheet; 10-12 have no label in either read, between handwritten labels.
    read = [n for n in range(1, 31) if n not in (10, 11, 12)]
    reads = _reads(read, read, kind="handwritten")
    list_ = _list(scheme, 31, 40)
    gate = _gate(reads, scheme, list_)
    assert gate.verdict == "hold"
    # The same gap at the pin (an unknown run, no list) is excused and goes to review instead.
    full = bind_stream(list(reads[0].items), scheme)
    excused = skipped_parts(full, full, scheme)
    assert excused.skipped
    pin = check_label_coverage(
        ExtractedAnswers(paper_id="", source_scan="", answers=[]),
        scheme,
        full.unaligned_ids,
        len(full.unplaced_labels),
        DEFAULTS,
        skipped=excused,
    )
    assert pin.scope != "paper" or "could not be lined up" not in pin.detail


def test_without_a_list_the_same_photos_hold_on_the_full_scheme_as_at_the_pin() -> None:
    scheme = _scheme()
    full = bind_stream(_stream(list(range(1, 31))), scheme)
    pin = check_label_coverage(
        ExtractedAnswers(paper_id="", source_scan="", answers=[]),
        scheme,
        full.unaligned_ids,
        len(full.unplaced_labels),
        DEFAULTS,
    )
    assert (pin.passed, pin.scope) == (False, "paper")
    assert "11 of 40 questions could not be lined up" in pin.detail


def test_known_early_unresolved_supplied_leaf_holds() -> None:
    scheme = _scheme()
    read = [n for n in range(1, 31) if n != 10]
    gate = _gate(_reads(read, read), scheme, _list(scheme, 31, 40, CompletenessBasis.KNOWN_MISSING))
    assert gate.verdict == "hold"


def test_late_unresolved_supplied_leaf_remains_flagged() -> None:
    scheme = _scheme()
    read = [n for n in range(1, 31) if n != 10]
    gate = _gate(_reads(read, read), scheme, _list(scheme, 31, 40))
    assert gate.verdict == "pass"
    assert {"9", "10"} <= gate.flagged_ids


def test_mcq_without_option_and_ink_evidence_cannot_pass() -> None:
    scheme = _scheme(mcq=True)
    clean = list(range(1, 31))
    gate = _gate(_reads(clean, clean), scheme, _list(scheme, 31, 40))
    assert gate.verdict == "hold"


def test_mcq_full_scheme_contradiction_is_still_detected() -> None:
    scheme = _scheme(mcq=True)
    clean = list(range(1, 31))
    stray = _gate(_reads(clean, [*clean, 35, 36, 37]), scheme, _list(scheme, 31, 40))
    assert stray.hold_code == "missing_contradicted"
