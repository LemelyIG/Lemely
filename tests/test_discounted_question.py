"""A question the mark scheme prints as "Question Discounted" credits every candidate its mark.

Owner decision 132. The first real case is 0625_s24_ms_21 Q14 (one mark, MCQ paper). The
paper keeps its printed maximum, so the discounted mark counts in the total and the grade
thresholds still apply.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import ValidationError

from lemely.core.binding import BindingCheck, BindingReport
from lemely.core.binding_gate import all_multiple_choice
from lemely.core.correction import DISCOUNTED_QUESTION_NOTE, correct_mcq_answers
from lemely.core.loose_schemas import MarkScheme, Question
from lemely.core.paper_selection import OptionalSection, PaperSelection
from lemely.core.question_papers import (
    QuestionPaper,
    QuestionPaperMetadata,
    QuestionPaperQuestion,
)
from lemely.core.schemas import (
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExtractedAnswer,
    ExtractedAnswers,
)
from lemely.core.selection_snapshot import PaperSelectionSnapshot
from lemely.io.correction_ai import _without_review_on_discounted, correct_paper
from lemely.io.det.mcq import parse_mcq_tables
from lemely.io.det.reconcile import check as reconcile_check
from lemely.io.question_papers import _pair_paper
from lemely.io.validation import validate_mark_scheme


def discounted_scheme() -> dict[str, Any]:
    """A three-mark MCQ scheme whose question 2 is discounted."""
    return {
        "metadata": {
            "subject": "Physics",
            "subject_code": "0625",
            "paper_number": 2,
            "paper_variant": 1,
            "session_month": "May/June",
            "session_year": 2024,
            "paper_type": "mcq",
            "tier": None,
            "maximum_mark": 3,
            "scheme_format": "mcq",
            "assessment_objectives": [],
            "subject_specific_principles": [],
            "published": True,
            "source_document": "0625_s24_ms_21.pdf",
        },
        "abbreviation_legend": {},
        "questions": [
            {"id": "1", "marks": 1, "type": "mcq", "mcq_answer": "A"},
            {
                "id": "2",
                "marks": 1,
                "type": "mcq",
                "discounted": True,
                "mcq_answer": None,
                "answer_points": [],
            },
            {"id": "3", "marks": 1, "type": "mcq", "mcq_answer": "D"},
        ],
    }


def _question(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "2",
        "marks": 1,
        "type": "mcq",
        "discounted": True,
        "mcq_answer": None,
    }
    return {**base, **overrides}


# ---------------------------------------------------------------------------
# Step 1: the schema field
# ---------------------------------------------------------------------------


class TestDiscountedSchema:
    def test_a_discounted_mcq_needs_no_answer_letter(self) -> None:
        scheme = MarkScheme.model_validate(discounted_scheme())
        question = scheme.questions[1]
        assert question.discounted is True
        assert question.mcq_answer is None

    def test_the_discounted_mark_counts_in_the_printed_maximum(self) -> None:
        document = discounted_scheme()
        document["metadata"]["maximum_mark"] = 2
        with pytest.raises(ValidationError, match="does not equal"):
            MarkScheme.model_validate(document)

    def test_an_ordinary_mcq_still_needs_its_letter(self) -> None:
        with pytest.raises(ValidationError, match="must set mcq_answer"):
            Question.model_validate(_question(discounted=False))

    @pytest.mark.parametrize(
        "overrides",
        [
            {"type": "explanation"},
            {"marks": 0},
            {"mcq_answer": "B"},
            {"answer_points": [{"id": "p1", "point": "x", "marks": 1}]},
            {"parts": [{"id": "2a", "marks": 1, "type": "mcq", "mcq_answer": "A"}]},
        ],
        ids=["not-mcq", "no-mark", "has-letter", "has-points", "has-parts"],
    )
    def test_a_discounted_question_is_only_a_bare_mcq_leaf(self, overrides: dict[str, Any]) -> None:
        with pytest.raises(ValidationError, match="discounted question must be an MCQ leaf"):
            Question.model_validate(_question(**overrides))

    def test_an_ordinary_question_dumps_without_the_flag(self) -> None:
        scheme = MarkScheme.model_validate(discounted_scheme())
        assert "discounted" not in scheme.questions[0].model_dump()
        assert "discounted" not in scheme.questions[2].model_dump(mode="json")
        assert scheme.questions[1].model_dump()["discounted"] is True

    def test_a_discounted_scheme_round_trips(self) -> None:
        scheme = MarkScheme.model_validate(discounted_scheme())
        again = MarkScheme.model_validate_json(scheme.model_dump_json())
        assert again == scheme
        assert again.questions[1].discounted is True

    def test_the_reply_schema_models_are_given_does_not_mention_it(self) -> None:
        assert "discounted" not in str(MarkScheme.model_json_schema())

    def test_the_flag_is_off_by_default(self) -> None:
        document = copy.deepcopy(discounted_scheme())
        del document["questions"][1]["discounted"]
        document["questions"][1]["mcq_answer"] = "B"
        scheme = MarkScheme.model_validate(document)
        assert scheme.questions[1].discounted is False


# ---------------------------------------------------------------------------
# Step 2: marking
# ---------------------------------------------------------------------------


def _answers(**by_id: str) -> ExtractedAnswers:
    return ExtractedAnswers(
        paper_id="p",
        source_scan="scan.png",
        answers=[
            ExtractedAnswer(question_id=qid.removeprefix("q"), answer=text, confidence=0.99)
            for qid, text in by_id.items()
        ],
    )


def _row(result: CorrectionResult, question_id: str) -> CorrectedQuestion:
    return next(q for q in result.questions if q.question_id == question_id)


def _mark(extracted: ExtractedAnswers) -> CorrectionResult:
    return correct_paper(discounted_scheme(), extracted, gemini_client=None, mcq_only=True)


def test_the_student_note_is_the_approved_text() -> None:
    assert DISCOUNTED_QUESTION_NOTE == (
        "This question was removed from the paper. Everyone gets the mark."
    )
    assert not set(DISCOUNTED_QUESTION_NOTE) & set("!\u2014\u2013")


def test_a_discounted_row_carries_the_note_and_an_ordinary_one_does_not() -> None:
    result = _mark(_answers(q1="A", q3="D"))
    assert _row(result, "2").feedback == DISCOUNTED_QUESTION_NOTE
    assert _row(result, "1").feedback is None
    assert _row(result, "3").feedback is None


def _assert_credited(row: CorrectedQuestion) -> None:
    assert row.awarded_marks == 1
    assert row.maximum_marks == 1
    assert row.needs_teacher_review is False
    assert row.review_reason is None
    assert row.marker_source == "deterministic"
    assert row.feedback == "This question was removed from the paper. Everyone gets the mark."


class TestCorrectPaperCreditsEveryone:
    def test_a_blank_answer_gets_the_mark(self) -> None:
        result = _mark(_answers(q1="A", q3="D"))
        _assert_credited(_row(result, "2"))

    def test_a_wrong_letter_gets_the_mark(self) -> None:
        result = _mark(_answers(q1="A", q2="B", q3="D"))
        _assert_credited(_row(result, "2"))
        assert _row(result, "2").student_answer == "B"

    def test_a_perfect_script_scores_the_printed_maximum(self) -> None:
        result = _mark(_answers(q1="A", q2="C", q3="D"))
        assert (result.awarded_marks, result.maximum_marks) == (3, 3)
        assert result.needs_teacher_review is False

    def test_the_discounted_mark_is_not_dropped_from_the_maximum(self) -> None:
        result = _mark(_answers(q1="B", q2="A", q3="A"))
        assert (result.awarded_marks, result.maximum_marks) == (1, 3)

    def test_an_answer_extraction_dropped_still_gets_the_mark(self) -> None:
        extracted = _answers(q1="A", q3="D").model_copy(update={"dropped_question_ids": ["2"]})
        _assert_credited(_row(_mark(extracted), "2"))

    def test_an_answer_the_binder_could_not_place_still_gets_the_mark(self) -> None:
        extracted = _answers(q1="A", q3="D").model_copy(
            update={
                "unbound_question_ids": ["2"],
                "unbound_question_reasons": {"2": "label_not_seen"},
            }
        )
        _assert_credited(_row(_mark(extracted), "2"))

    def test_a_reread_that_disagrees_does_not_flag_it(self) -> None:
        extracted = _answers(q1="A", q2="B", q3="D")
        extracted.answers[1] = extracted.answers[1].model_copy(
            update={"answer_reread": "C", "reread_agreement": 0.0}
        )
        _assert_credited(_row(_mark(extracted), "2"))

    def test_an_unverified_binding_flags_the_other_questions_but_not_this_one(self) -> None:
        extracted = ExtractedAnswers(
            paper_id="p",
            source_scan="scan.png",
            answers=[
                ExtractedAnswer(
                    question_id=qid, answer=letter, confidence=0.99, binding_status=status
                )
                for qid, letter, status in (
                    ("1", "A", "unverified"),
                    ("2", "B", "unverified"),
                    ("3", "D", None),
                )
            ],
        )
        result = _mark(extracted)
        _assert_credited(_row(result, "2"))
        assert _row(result, "1").needs_teacher_review is True

    def test_no_other_question_changes(self) -> None:
        result = _mark(_answers(q1="B"))
        assert [(q.question_id, q.awarded_marks) for q in result.questions] == [
            ("1", 0),
            ("2", 1),
            ("3", 0),
        ]
        assert _row(result, "1").review_reason is None
        assert _row(result, "3").review_reason == "missing answer"

    def test_the_paper_still_counts_as_all_multiple_choice(self) -> None:
        assert all_multiple_choice(MarkScheme.model_validate(discounted_scheme())) is True


def _doubted_result(*, also_doubt_row_one: bool = False) -> CorrectionResult:
    """A marked paper whose discounted question 2 is sent to review, with a binding report."""
    marked = _mark(_answers(q1="A", q2="B", q3="D"))
    doubted = {"2"} | ({"1"} if also_doubt_row_one else set())
    questions = [
        q.model_copy(update={"needs_teacher_review": True, "review_reason": "reread disagreed"})
        if q.question_id in doubted
        else q
        for q in marked.questions
    ]
    binding = BindingReport(
        binder="label",
        checks=[
            BindingCheck(id="G8", passed=False, scope="question", question_ids=["2"], detail="x")
        ],
        verdict="pass",
        retried=True,
        model="a-model",
    )
    return CorrectionResult(metadata=marked.metadata, questions=questions, binding=binding)


class TestClearingTheDoubtKeepsTheRestOfTheResult:
    """The helper must change the discounted rows and nothing else on the result."""

    def test_only_the_discounted_row_is_cleared(self) -> None:
        before = _doubted_result()
        after = _without_review_on_discounted(before, frozenset({"2"}))
        assert _row(after, "2").needs_teacher_review is False
        assert _row(after, "2").review_reason is None
        assert [q for q in after.questions if q.question_id != "2"] == [
            q for q in before.questions if q.question_id != "2"
        ]

    def test_every_other_field_is_untouched(self) -> None:
        before = _doubted_result()
        after = _without_review_on_discounted(before, frozenset({"2"}))
        # The paper-level flag is derived from the rows, so it follows the cleared row.
        assert before.needs_teacher_review is True
        assert after.needs_teacher_review is False
        assert after.model_dump(exclude={"questions", "needs_teacher_review"}) == before.model_dump(
            exclude={"questions", "needs_teacher_review"}
        )
        assert after.binding == before.binding
        assert (after.awarded_marks, after.maximum_marks) == (
            before.awarded_marks,
            before.maximum_marks,
        )

    def test_the_paper_stays_flagged_when_another_row_is_still_in_doubt(self) -> None:
        before = _doubted_result(also_doubt_row_one=True)
        after = _without_review_on_discounted(before, frozenset({"2"}))
        assert _row(after, "1").needs_teacher_review is True
        assert after.needs_teacher_review is True

    def test_a_field_the_helper_has_never_heard_of_survives(self) -> None:
        class WithLaterField(CorrectionResult):
            later_field: str | None = None

        plain = _doubted_result()
        before = WithLaterField(
            metadata=plain.metadata,
            questions=plain.questions,
            binding=plain.binding,
            later_field="kept",
        )
        after = _without_review_on_discounted(before, frozenset({"2"}))
        assert isinstance(after, WithLaterField)
        assert after.later_field == "kept"
        assert after.binding == before.binding
        assert _row(after, "2").needs_teacher_review is False

    def test_the_selection_snapshot_and_its_totals_survive(self) -> None:
        """A paper marked under an optional-section rubric keeps it through the helper.

        Question 8 is discounted and flagged by a disagreeing reread. Clearing that flag
        must not rebuild the result field by field: a rebuild without the snapshot totals
        the paper out of every optional question and drops the rubric for good.
        """
        rubric = PaperSelection((OptionalSection(("7", "8", "9", "10"), 3),))
        snapshot = PaperSelectionSnapshot(rubric, {q: {q: 10} for q in ("1", "7", "8", "9", "10")})

        def row(question_id: str, awarded: int, doubt: str | None = None) -> CorrectedQuestion:
            return CorrectedQuestion(
                question_id=question_id,
                awarded_marks=awarded,
                maximum_marks=10,
                confidence=ConfidenceBand.HIGH,
                confidence_score=0.95,
                needs_teacher_review=doubt is not None,
                review_reason=doubt,
                topic=f"topic-{question_id}",
                marker_source="ai",
            )

        before = CorrectionResult(
            selection_snapshot=snapshot,
            metadata=_doubted_result().metadata,
            questions=[
                row("1", 10),
                row("7", 4),
                row("8", 10, doubt="reread disagreed"),
                row("9", 7),
                row("10", 9),
            ],
        )
        # Best three of the four optional questions count: question 7 is the one left out.
        assert before.selection_snapshot == snapshot
        assert (before.awarded_marks, before.maximum_marks) == (36, 40)
        assert [q.question_id for q in before.questions if q.not_counted] == ["7"]
        assert before.needs_teacher_review is True

        after = _without_review_on_discounted(before, frozenset({"8"}))

        assert after.selection_snapshot == before.selection_snapshot
        assert (after.awarded_marks, after.maximum_marks) == (36, 40)
        assert [q.question_id for q in after.questions if q.not_counted] == ["7"]
        assert _row(after, "8").needs_teacher_review is False
        assert _row(after, "8").review_reason is None
        assert after.needs_teacher_review is False

    def test_nothing_to_clear_returns_the_same_result(self) -> None:
        before = _doubted_result()
        assert _without_review_on_discounted(before, frozenset()) is before


class TestCorrectMcqAnswersCreditsEveryone:
    def test_a_missing_answer_gets_the_mark(self) -> None:
        result = correct_mcq_answers(discounted_scheme(), {"1": "A", "3": "D"})
        _assert_credited(_row(result, "2"))

    def test_a_wrong_letter_gets_the_mark(self) -> None:
        result = correct_mcq_answers(discounted_scheme(), {"1": "A", "2": "B", "3": "D"})
        _assert_credited(_row(result, "2"))

    def test_an_invalid_letter_gets_the_mark(self) -> None:
        result = correct_mcq_answers(discounted_scheme(), {"1": "A", "2": "E", "3": "D"})
        _assert_credited(_row(result, "2"))

    def test_a_perfect_script_scores_the_printed_maximum(self) -> None:
        result = correct_mcq_answers(discounted_scheme(), {"1": "A", "2": "A", "3": "D"})
        assert (result.awarded_marks, result.maximum_marks) == (3, 3)


# ---------------------------------------------------------------------------
# Step 3: the rest of the pipeline leaves a discounted question alone
# ---------------------------------------------------------------------------


def _question_paper() -> QuestionPaper:
    return QuestionPaper(
        metadata=QuestionPaperMetadata(
            subject_code="0625",
            paper_number=2,
            paper_variant=1,
            session_month="May/June",
            session_year=2024,
            is_mcq=True,
            stated_total_marks=3,
            source_document="0625_s24_qp_21.pdf",
        ),
        questions=[
            QuestionPaperQuestion(
                ref=ref,
                stem=f"Stem of question {ref}.",
                options={"A": "one", "B": "two", "C": "three", "D": "four"},
                marks=1,
                page_number=2,
                has_figure=False,
            )
            for ref in ("1", "2", "3")
        ],
    )


class TestRestOfThePipeline:
    def test_a_discounted_question_is_not_a_validation_warning(self) -> None:
        assert validate_mark_scheme(MarkScheme.model_validate(discounted_scheme())) == []

    def test_a_discounted_question_never_enters_the_question_bank(self) -> None:
        outcome = _pair_paper(
            _question_paper(),
            MarkScheme.model_validate(discounted_scheme()),
            qp_stem="0625_s24_qp_21",
            already_banked=set(),
        )
        assert {row.source_question_id for row in outcome.rows} == {
            "0625_s24_qp_21#1",
            "0625_s24_qp_21#3",
        }
        assert outcome.skipped_no_marking_points == 1
        assert all(row.mcq_answer is not None for row in outcome.rows)


# ---------------------------------------------------------------------------
# Step 4: the deterministic parser keeps the question, so the paper is whole
# ---------------------------------------------------------------------------


def _printed_key() -> list[list[list[str | None]]]:
    """The answer table of 0625_s24_ms_21: 40 rows, question 14 printed as discounted."""
    rows: list[list[str | None]] = [["", "Question", "", "", "Answer", "", "", "Marks", ""]]
    for number in range(1, 41):
        answer = "Question Discounted" if number == 14 else "ABCD"[number % 4]
        rows.append([str(number), None, None, answer, None, None, "1", None, None])
    return [rows]


def _forty_mark_scheme() -> MarkScheme:
    document = discounted_scheme()
    document["metadata"]["maximum_mark"] = 40
    questions = parse_mcq_tables(_printed_key())
    return MarkScheme.model_validate({**document, "questions": questions})


class TestParsedFromThePrintedScheme:
    def test_the_parsed_scheme_has_forty_marks_and_one_discounted_question(self) -> None:
        scheme = _forty_mark_scheme()
        assert sum(q.marks for q in scheme.questions) == 40
        assert [q.id for q in scheme.questions if q.discounted] == ["14"]

    def test_the_paper_total_reconciles_with_the_cover_maximum(self) -> None:
        scheme = _forty_mark_scheme()
        reconcile_check(scheme.questions, scheme.metadata)

    def test_a_perfect_script_scores_forty_of_forty(self) -> None:
        scheme = _forty_mark_scheme()
        script = {q.id: (q.mcq_answer.value if q.mcq_answer else "A") for q in scheme.questions}
        result = correct_paper(scheme, script, gemini_client=None, mcq_only=True)
        assert (result.awarded_marks, result.maximum_marks) == (40, 40)
        assert result.needs_teacher_review is False

    def test_a_script_that_leaves_the_discounted_question_blank_scores_forty(self) -> None:
        scheme = _forty_mark_scheme()
        script = {q.id: q.mcq_answer.value for q in scheme.questions if q.mcq_answer}
        result = correct_paper(scheme, script, gemini_client=None, mcq_only=True)
        assert (result.awarded_marks, result.maximum_marks) == (40, 40)
        assert result.needs_teacher_review is False

    def test_the_stored_scheme_keeps_the_flag(self) -> None:
        scheme = _forty_mark_scheme()
        stored = MarkScheme.model_validate_json(scheme.model_dump_json())
        assert [q.id for q in stored.questions if q.discounted] == ["14"]
        assert stored.get_question_by_id("14") == scheme.get_question_by_id("14")

    def test_the_hand_written_form_of_question_14_loads(self) -> None:
        question = Question.model_validate(
            {
                "id": "14",
                "marks": 1,
                "type": "mcq",
                "discounted": True,
                "mcq_answer": None,
                "answer_points": [],
            }
        )
        assert question.discounted is True
