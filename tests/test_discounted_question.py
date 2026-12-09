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

from lemely.core.loose_schemas import MarkScheme, Question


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
