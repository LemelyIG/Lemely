"""Paper totals when a candidate may leave questions out (5070 Paper 2 until 2022).

Section B is "answer three of four" and the best three count. These pin the scoring built
on :mod:`lemely.core.paper_selection`: the best three of four when all four are answered,
a question the marker could not score sending the paper to review rather than failing it,
and every rebuild of a result keeping the rubric.
"""

from __future__ import annotations

import ast
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter

from lemely.core.analytics import predict_grade, summarize_weaknesses
from lemely.core.correction import correct_mcq_answers
from lemely.core.loose_schemas import MarkScheme
from lemely.core.paper_selection import OptionalSection, PaperSelection
from lemely.core.schemas import (
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    MarkerSourceValue,
)
from lemely.core.selection_snapshot import (
    UNFIT_REVIEW_REASON,
    PaperSelectionSnapshot,
    snapshot_for_scheme,
)
from lemely.io.integrity import apply_integrity_checks
from lemely.runtime.config import IntegritySettings
from tests.conftest import _scheme

if TYPE_CHECKING:
    from collections.abc import Mapping

SECTION_A = {"1": 8, "2": 8, "3": 8, "4": 7, "5": 7, "6": 7}
SECTION_B = {"7": 10, "8": 10, "9": 10, "10": 10}
PAPER = SECTION_A | SECTION_B
RUBRIC = PaperSelection((OptionalSection(("7", "8", "9", "10"), 3),))


def _snapshot(parts: Mapping[str, Mapping[str, int]] | None = None) -> PaperSelectionSnapshot:
    return PaperSelectionSnapshot(
        RUBRIC, {q: dict(parts.get(q, {q: m})) if parts else {q: m} for q, m in PAPER.items()}
    )


def _metadata() -> ExamMetadata:
    return ExamMetadata(
        subject_code="5070",
        paper_number=2,
        paper_variant=1,
        session_month="May/June",
        session_year=2019,
    )


def _row(
    leaf: str, maximum: int, awarded: int, *, source: MarkerSourceValue = "ai"
) -> CorrectedQuestion:
    unscored = source in {"missing", "dropped", "blank"}
    return CorrectedQuestion(
        question_id=leaf,
        awarded_marks=awarded,
        maximum_marks=maximum,
        confidence=ConfidenceBand.LOW if unscored else ConfidenceBand.HIGH,
        confidence_score=0.0 if unscored else 0.95,
        needs_teacher_review=source in {"missing", "dropped"},
        topic=f"topic-{leaf}",
        marker_source=source,
    )


def _rows(
    scores: Mapping[str, int], sources: Mapping[str, MarkerSourceValue] | None = None
) -> list[CorrectedQuestion]:
    return [
        _row(q, m, scores.get(q, 0), source=(sources or {}).get(q, "ai")) for q, m in PAPER.items()
    ]


def _result(
    scores: Mapping[str, int],
    sources: Mapping[str, MarkerSourceValue] | None = None,
    snapshot: PaperSelectionSnapshot | None = None,
) -> CorrectionResult:
    return CorrectionResult(
        selection_snapshot=snapshot or _snapshot(),
        metadata=_metadata(),
        questions=_rows(scores, sources),
    )


def _excluded(result: CorrectionResult) -> list[str]:
    return [q.question_id for q in result.questions if q.not_counted]


FULL_A = dict(SECTION_A)


# ── best three of four ────────────────────────────────────────────────────────


def test_all_four_answered_counts_the_best_three_questions():
    result = _result(FULL_A | {"7": 4, "8": 10, "9": 7, "10": 9})

    assert (result.awarded_marks, result.maximum_marks) == (45 + 26, 75)
    assert _excluded(result) == ["7"]


def test_the_weakest_question_may_be_any_of_the_four():
    for weakest in SECTION_B:
        scores = FULL_A | {q: 8 for q in SECTION_B} | {weakest: 2}

        result = _result(scores)

        assert (result.awarded_marks, result.maximum_marks) == (45 + 24, 75)
        assert _excluded(result) == [weakest]


def test_tied_questions_keep_the_earlier_ones():
    result = _result(FULL_A | {"7": 7, "8": 10, "9": 7, "10": 7})

    assert _excluded(result) == ["10"]
    assert result.awarded_marks == 45 + 24


def test_two_answered_questions_are_out_of_the_same_seventy_five():
    result = _result(FULL_A | {"7": 10, "8": 10})

    assert (result.awarded_marks, result.maximum_marks) == (65, 75)
    assert _excluded(result) == ["10"]  # the two blanks tie at zero; the earlier one counts


def test_a_blank_question_scores_zero_and_is_left_out_when_better_ones_exist():
    result = _result(
        FULL_A | {"7": 6, "8": 6, "9": 6},
        sources={"10": "blank"},
    )

    assert (result.awarded_marks, result.maximum_marks) == (45 + 18, 75)
    assert _excluded(result) == ["10"]
    assert not result.needs_teacher_review


def test_leaf_scores_are_rolled_up_into_whole_questions_before_choosing():
    parts = {"7": {"7a": 5, "7b": 5}}
    rows = [_row(q, m, m) for q, m in SECTION_A.items()]
    rows += [
        _row("7a", 5, 1),
        _row("7b", 5, 3),
        _row("8", 10, 10),
        _row("9", 10, 7),
        _row("10", 10, 9),
    ]

    result = CorrectionResult(
        selection_snapshot=_snapshot(parts), metadata=_metadata(), questions=rows
    )

    assert (result.awarded_marks, result.maximum_marks) == (45 + 26, 75)
    assert _excluded(result) == ["7a", "7b"]


def test_weaknesses_leave_out_the_questions_that_do_not_count():
    result = _result(FULL_A | {"7": 0, "8": 10, "9": 10, "10": 10})

    weaknesses = summarize_weaknesses(result)

    assert weaknesses.weak_areas == []  # Q7 is left out; nothing else lost a mark
    assert predict_grade(result).percentage == 100


# ── problem 2: a question the marker could not score ─────────────────────────


@pytest.mark.parametrize("source", ["dropped", "missing"])
def test_an_unscored_optional_question_sends_the_paper_to_review_instead_of_failing(source):
    scores = FULL_A | {"8": 10, "9": 7, "10": 9}

    result = _result(scores, sources={"7": source})  # no error: the paper is still totalled

    assert (result.awarded_marks, result.maximum_marks) == (45 + 26, 75)
    assert result.needs_teacher_review is True
    assert [q.question_id for q in result.questions if q.needs_teacher_review] == ["7"]


def test_an_unscored_question_that_would_have_counted_is_still_counted_for_review():
    # Only two others were answered, so the unscored question holds a counted place.
    result = _result(FULL_A | {"8": 10, "9": 7}, sources={"7": "dropped"})

    assert result.needs_teacher_review is True
    assert _excluded(result) == ["10"]
    assert result.maximum_marks == 75


def test_a_teachers_mark_for_the_unscored_question_chooses_the_best_three_again():
    # What review does: the stored zero is replaced and the same snapshot totals again.
    snapshot = _snapshot()
    before = snapshot.score(
        (q.question_id, q.maximum_marks, q.awarded_marks)
        for q in _rows(FULL_A | {"8": 5, "9": 6, "10": 7}, sources={"7": "dropped"})
    )
    after = snapshot.score(
        (q.question_id, q.maximum_marks, q.awarded_marks)
        for q in _rows(FULL_A | {"7": 10, "8": 5, "9": 6, "10": 7}, sources={"7": "dropped"})
    )

    assert before is not None
    assert (before.awarded, before.excluded_leaves) == (45 + 18, frozenset({"7"}))
    assert after is not None
    assert (after.awarded, after.excluded_leaves) == (45 + 23, frozenset({"8"}))


@pytest.mark.parametrize(
    "rows",
    [
        [("1", 8, 8)],  # a question the paper has is missing
        [(q, m, 0) for q, m in PAPER.items()] + [("1", 8, 0)],  # a row twice
        [(q, m, 0) for q, m in PAPER.items()] + [("11", 5, 0)],  # a row the paper never had
        [(q, 99 if q == "7" else m, 0) for q, m in PAPER.items()],  # a different maximum
        [(q, m, m + 1 if q == "7" else 0) for q, m in PAPER.items()],  # a score over the maximum
    ],
)
def test_rows_that_do_not_fit_the_snapshot_give_no_selected_total(rows):
    assert _snapshot().score(rows) is None


def test_a_result_whose_rows_do_not_fit_keeps_the_plain_total_instead_of_failing():
    rows = _rows(FULL_A)[:-1]  # the last question never came back

    result = CorrectionResult(selection_snapshot=_snapshot(), metadata=_metadata(), questions=rows)

    assert (result.awarded_marks, result.maximum_marks) == (45, 75)
    assert _excluded(result) == []


def _flagged(result: CorrectionResult) -> list[str]:
    return [q.question_id for q in result.questions if q.needs_teacher_review]


def test_a_paper_whose_rows_do_not_fit_is_sent_to_review_not_totalled_in_silence():
    rows = _rows(FULL_A)[:-1]  # question 10 never came back

    result = CorrectionResult(selection_snapshot=_snapshot(), metadata=_metadata(), questions=rows)

    assert result.needs_teacher_review is True
    assert _flagged(result) == ["7", "8", "9"]  # the optional questions, not Section A
    reasons = {q.review_reason for q in result.questions if q.needs_teacher_review}
    assert reasons == {UNFIT_REVIEW_REASON}


def test_a_leaf_with_a_different_maximum_sends_the_paper_to_review():
    # A rule-capped leaf: the scheme says 10 for Q7, the marker row says 8.
    rows = [_row(q, 8 if q == "7" else m, 0) for q, m in PAPER.items()]

    result = CorrectionResult(selection_snapshot=_snapshot(), metadata=_metadata(), questions=rows)

    assert result.maximum_marks == sum(q.maximum_marks for q in rows)
    assert _flagged(result) == ["7", "8", "9", "10"]


def test_a_flagged_row_keeps_its_own_reason_and_is_not_flagged_twice():
    rows = _rows(FULL_A, sources={"7": "dropped"})[:-1]
    rows[6] = rows[6].model_copy(update={"review_reason": "Could not match an answer"})

    first = CorrectionResult(selection_snapshot=_snapshot(), metadata=_metadata(), questions=rows)
    again = CorrectionResult(
        selection_snapshot=_snapshot(), metadata=_metadata(), questions=first.questions
    )

    seven = next(q for q in again.questions if q.question_id == "7")
    assert seven.review_reason == f"Could not match an answer; {UNFIT_REVIEW_REASON}"
    assert again.questions == first.questions


def test_rows_that_name_none_of_the_optional_questions_send_every_row_to_review():
    rows = [_row(leaf, 5, 0) for leaf in ("a", "b")]  # ids the rubric has never heard of

    result = CorrectionResult(selection_snapshot=_snapshot(), metadata=_metadata(), questions=rows)

    assert _flagged(result) == ["a", "b"]


def test_a_paper_that_fits_is_not_flagged():
    result = _result(FULL_A | {"7": 4, "8": 10, "9": 7, "10": 9})

    assert result.needs_teacher_review is False
    assert all(q.review_reason is None for q in result.questions)


# ── the snapshot rides with the result ────────────────────────────────────────


def test_a_result_survives_a_json_round_trip_with_its_rubric():
    result = _result(FULL_A | {"7": 4, "8": 10, "9": 7, "10": 9})

    restored = CorrectionResult.model_validate_json(result.model_dump_json())

    assert restored == result
    assert restored.selection_snapshot == result.selection_snapshot
    assert _excluded(restored) == ["7"]


def test_a_paper_with_every_question_counted_dumps_exactly_as_before():
    plain = CorrectionResult(metadata=_metadata(), questions=_rows(FULL_A))

    dumped = plain.model_dump()

    assert "selection_snapshot" not in dumped
    assert all("not_counted" not in q for q in dumped["questions"])


def test_the_snapshot_serialises_for_storage_and_validates_back():
    snapshot = _snapshot({"7": {"7a": 5, "7b": 5}})

    stored = asdict(snapshot)
    restored = TypeAdapter(PaperSelectionSnapshot).validate_python(stored)

    assert restored == snapshot


def test_the_integrity_check_rebuilds_the_result_with_its_rubric():
    result = _result(FULL_A | {"7": 4, "8": 10, "9": 7, "10": 9})

    checked = apply_integrity_checks(
        result, _mark_scheme(), settings=IntegritySettings(plagiarism_enabled=False)
    )

    assert checked.selection_snapshot == result.selection_snapshot
    assert (checked.awarded_marks, checked.maximum_marks) == (71, 75)
    assert _excluded(checked) == ["7"]


def _correction_result_calls() -> list[tuple[str, int, bool]]:
    """``(file, line, passes selection_snapshot)`` for every ``CorrectionResult(...)`` call."""
    calls = []
    for path in sorted(Path("lemely").rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "CorrectionResult"
            ):
                keywords = {kw.arg for kw in node.keywords}
                calls.append((path.as_posix(), node.lineno, "selection_snapshot" in keywords))
    return calls


# Rebuilds that may drop the rubric on purpose: a quiz has no optional questions, and a
# subject result merges papers whose own totals were already chosen (the merged rows keep
# their ``not_counted`` flags, which the plain total honours).
_RUBRIC_NEEDS_NOT_PASS = {"lemely/db/quiz_marking_repo.py", "lemely/io/subject.py"}


def test_every_rebuild_of_a_correction_result_passes_the_rubric_on():
    missing = [
        f"{path}:{line}"
        for path, line, passes in _correction_result_calls()
        if not passes and path not in _RUBRIC_NEEDS_NOT_PASS
    ]

    assert missing == [], "CorrectionResult rebuilt without selection_snapshot"


def test_results_merged_without_a_rubric_still_leave_out_the_uncounted_questions():
    result = _result(FULL_A | {"7": 4, "8": 10, "9": 7, "10": 9})

    merged = CorrectionResult(metadata=_metadata(), questions=list(result.questions))

    assert merged.selection_snapshot is None
    assert (merged.awarded_marks, merged.maximum_marks) == (71, 75)


# ── building a snapshot from a mark scheme ────────────────────────────────────


def _mark_scheme(maximum: int = 75, **metadata: object) -> MarkScheme:
    data = _scheme().model_dump(mode="json")
    data["questions"] = [
        {"id": q, "marks": m, "type": "mcq", "mcq_answer": "A"} for q, m in PAPER.items()
    ]
    data["metadata"].update(subject_code="5070", paper_number=2, maximum_mark=maximum, **metadata)
    return MarkScheme.model_validate(data)


def test_a_5070_paper_two_scheme_gets_the_rubric_from_its_shape():
    snapshot = snapshot_for_scheme(_mark_scheme())

    assert snapshot is not None
    assert snapshot.selection == RUBRIC
    assert snapshot.question_parts["7"] == {"7": 10}


def test_a_scheme_that_carries_its_own_selection_uses_it():
    scheme = _mark_scheme().model_copy(
        update={"paper_selection": PaperSelection((OptionalSection(("8", "9", "10"), 2),))}
    )

    snapshot = snapshot_for_scheme(scheme)

    assert snapshot is not None
    assert snapshot.selection.optional_sections[0].question_ids == ("8", "9", "10")


@pytest.mark.parametrize(
    "scheme",
    [
        _mark_scheme(maximum=85),  # the rubric table is for the 75-mark paper
        _scheme(),  # an ordinary paper
    ],
)
def test_other_papers_have_no_rubric(scheme):
    assert snapshot_for_scheme(scheme) is None


def test_a_selection_that_does_not_reach_the_printed_maximum_is_not_used():
    scheme = _mark_scheme().model_copy(
        update={"paper_selection": PaperSelection((OptionalSection(("7", "8", "9", "10"), 2),))}
    )

    assert snapshot_for_scheme(scheme) is None  # 65, not 75


def test_a_selection_naming_questions_the_scheme_lacks_is_not_used():
    scheme = _mark_scheme().model_copy(
        update={"paper_selection": PaperSelection((OptionalSection(("7", "8", "9", "11"), 3),))}
    )

    assert snapshot_for_scheme(scheme) is None


def test_an_mcq_marking_run_totals_the_best_three_of_four():
    scheme = _mark_scheme()
    answers = dict.fromkeys(PAPER, "A") | {"8": "B"}  # Question 8 wrong, so the best three win

    result = correct_mcq_answers(scheme, answers)

    assert (result.awarded_marks, result.maximum_marks) == (75, 75)
    assert _excluded(result) == ["8"]
    assert CorrectionResult.model_validate_json(result.model_dump_json()) == result


def test_the_marker_totals_a_5070_paper_two_on_its_best_three_questions():
    from lemely.io.correction_ai import correct_paper

    scheme = _mark_scheme()
    assert scheme.paper_selection is None  # the scheme carries no rubric of its own
    answers = dict.fromkeys(PAPER, "A") | {"7": "B"}  # Question 7 wrong, the rest right

    result = correct_paper(scheme, answers, mcq_only=True)

    assert (result.awarded_marks, result.maximum_marks) == (75, 75)
    assert _excluded(result) == ["7"]
    assert result.selection_snapshot is not None


def test_the_marker_sends_a_paper_with_a_dropped_optional_answer_to_review_not_to_failure():
    """Problem 2: an answer that could not be matched to Question 7 must not fail the paper."""
    from lemely.core.schemas import ExtractedAnswer, ExtractedAnswers
    from lemely.io.correction_ai import correct_paper

    scheme = _mark_scheme()
    answers = ExtractedAnswers(
        paper_id="p",
        source_scan="scan.pdf",
        answers=[
            ExtractedAnswer(question_id=q, answer="A", confidence=0.95) for q in PAPER if q != "7"
        ],
        dropped_question_ids=["7"],
    )

    result = correct_paper(scheme, answers, mcq_only=True)

    assert (result.awarded_marks, result.maximum_marks) == (75, 75)  # the best three still count
    assert result.needs_teacher_review is True  # and Question 7 is for a teacher to read
    seven = next(q for q in result.questions if q.question_id == "7")
    assert (seven.marker_source, seven.needs_teacher_review, seven.not_counted) == (
        "dropped",
        True,
        True,
    )
