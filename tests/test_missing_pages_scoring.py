"""Whole-paper scoring of proven-missing questions (v17 §3.5, N5) and the committed list.

A scheme of 40 one-mark leaves, Q31-40 proven missing, Q1-30 supplied and earning 24
marks, unless a test says otherwise.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme, Question
from lemely.core.missing_pages import (
    MISSING_AS_ZERO_TEXT,
    CompletenessBasis,
    MissingListInvalid,
    PartialReport,
    ProvenMissing,
    score_partial,
)

LEAVES = [str(n) for n in range(1, 41)]
MISSING = LEAVES[30:]


def _scheme(ids: list[str] = LEAVES, marks: int = 1) -> MarkScheme:
    return MarkScheme.model_construct(
        questions=[
            Question.model_validate({"id": i, "marks": marks, "type": "recall"}) for i in ids
        ]
    )


def _awarded(earning: int = 24, supplied: list[str] = LEAVES[:30]) -> dict[str, int]:
    return {qid: int(index < earning) for index, qid in enumerate(supplied)}


def _committed(basis: CompletenessBasis, ids: list[str] = MISSING) -> ProvenMissing:
    return ProvenMissing.from_committed(basis, ids, _scheme())


def test_known_early_result_is_over_the_whole_paper() -> None:
    report = score_partial(_scheme(), _awarded(), _committed(CompletenessBasis.KNOWN_MISSING))
    assert (report.awarded_marks, report.total_marks, report.percentage) == (24, 40, 60)


def test_late_proof_gives_the_same_marks_total_percentage_and_wording() -> None:
    early = score_partial(_scheme(), _awarded(), _committed(CompletenessBasis.KNOWN_MISSING))
    late = score_partial(_scheme(), _awarded(), _committed(CompletenessBasis.KNOWN_MISSING_ZERO))
    for field in ("awarded_marks", "total_marks", "percentage", "missing", "missing_note"):
        assert getattr(early, field) == getattr(late, field)
    assert early.basis is CompletenessBasis.KNOWN_MISSING
    assert late.basis is CompletenessBasis.KNOWN_MISSING_ZERO


def test_missing_questions_are_named_as_zero() -> None:
    report = score_partial(_scheme(), _awarded(), _committed(CompletenessBasis.KNOWN_MISSING))
    assert [q.question_id for q in report.missing] == MISSING
    assert all(q.awarded_marks == 0 and q.maximum_marks == 1 for q in report.missing)
    assert report.missing_note == MISSING_AS_ZERO_TEXT
    assert MISSING_AS_ZERO_TEXT == "These questions are missing and count as zero."


def test_total_is_the_sum_of_every_scored_leaf_not_the_supplied_scope() -> None:
    scheme = MarkScheme.model_construct(
        questions=[
            Question.model_validate({"id": str(n), "marks": 2 if n % 2 else 1, "type": "recall"})
            for n in range(1, 41)
        ]
    )
    report = score_partial(
        scheme,
        dict.fromkeys(LEAVES[:30], 0),
        ProvenMissing.from_committed(CompletenessBasis.KNOWN_MISSING, MISSING, scheme),
    )
    assert report.total_marks == sum(q.marks for q in scheme.questions)


def test_zeros_come_only_from_the_committed_list() -> None:
    # A supplied leaf with no mark is not zero-filled: only the committed row zero-fills.
    awarded = _awarded()
    awarded.pop("7")
    with pytest.raises(ValueError, match="supplied"):
        score_partial(_scheme(), awarded, _committed(CompletenessBasis.KNOWN_MISSING))
    # A mark for a listed question is a contradiction, never silently kept.
    awarded = {**_awarded(), "35": 1}
    with pytest.raises(ValueError, match="listed"):
        score_partial(_scheme(), awarded, _committed(CompletenessBasis.KNOWN_MISSING))


def test_report_carries_no_grade_and_forbids_extra_fields() -> None:
    banned = ("grade", "boundar", "forecast", "predict", "trend", "aggregate", "attempt")
    names = [name.lower() for name in PartialReport.model_fields]
    assert not [n for n in names if any(word in n for word in banned)]
    report = score_partial(_scheme(), _awarded(), _committed(CompletenessBasis.KNOWN_MISSING))
    with pytest.raises(ValidationError):
        PartialReport.model_validate({**report.model_dump(), "grade": "B"})


def test_direct_construction_cannot_create_unknown_or_duplicate_proof() -> None:
    with pytest.raises(MissingListInvalid):
        ProvenMissing(CompletenessBasis.UNKNOWN, tuple(MISSING))
    with pytest.raises(MissingListInvalid):
        ProvenMissing(CompletenessBasis.KNOWN_MISSING, ("31", "31"))


def test_scoring_rejects_a_list_from_another_scheme() -> None:
    proof = _committed(CompletenessBasis.KNOWN_MISSING)
    different = _scheme([*LEAVES[:30], "other"])
    with pytest.raises(MissingListInvalid):
        score_partial(different, {**_awarded(), "other": 0}, proof)


def test_unknown_basis_has_no_list() -> None:
    with pytest.raises(MissingListInvalid):
        ProvenMissing.from_committed(CompletenessBasis.UNKNOWN, MISSING, _scheme())


@pytest.mark.parametrize(
    "ids",
    [[], ["31", "31"], ["31", "99"], ["32", "31"]],
    ids=["empty", "duplicate", "not-a-leaf", "out-of-paper-order"],
)
def test_committed_list_must_be_distinct_scored_leaves_in_paper_order(ids: list[str]) -> None:
    with pytest.raises(MissingListInvalid):
        ProvenMissing.from_committed(CompletenessBasis.KNOWN_MISSING, ids, _scheme())


def test_duplicate_scored_leaf_ids_are_invalid() -> None:
    scheme = _scheme([*LEAVES, "1"])
    with pytest.raises(MissingListInvalid):
        ProvenMissing.from_committed(CompletenessBasis.KNOWN_MISSING, MISSING, scheme)


def test_incomplete_answer_page_map_is_invalid() -> None:
    pages = {qid: 1 + index // 5 for index, qid in enumerate(LEAVES)}
    del pages["35"]
    with pytest.raises(MissingListInvalid):
        ProvenMissing.from_committed(
            CompletenessBasis.KNOWN_MISSING,
            MISSING,
            _scheme(),
            answer_pages=pages,
            supplied_pages={1, 2, 3, 4, 5, 6},
        )


def test_a_list_naming_a_supplied_page_is_invalid() -> None:
    pages = {qid: 1 + index // 5 for index, qid in enumerate(LEAVES)}  # 5 questions a page
    supplied_pages = {p for qid, p in pages.items() if qid not in MISSING}
    ProvenMissing.from_committed(
        CompletenessBasis.KNOWN_MISSING,
        MISSING,
        _scheme(),
        answer_pages=pages,
        supplied_pages=supplied_pages,
    )
    with pytest.raises(MissingListInvalid, match="supplied page"):
        ProvenMissing.from_committed(
            CompletenessBasis.KNOWN_MISSING,
            ["30", *MISSING],
            _scheme(),
            answer_pages=pages,
            supplied_pages=supplied_pages,
        )
