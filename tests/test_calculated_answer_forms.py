"""Pins `_verify_calculated_answers` on the printed-correct numeric forms.

The calculated-answer backstop must keep the accuracy mark when the student
writes the scheme's value in a printed-correct form (standard form, spaced or
comma thousands, an SI prefix on the unit, a percentage, a comma decimal mark).
Pure functions: no DB, no network.
"""

import pytest

from lemely.core.loose_schemas import (
    AnswerPoint,
    CalculatedAnswer,
    Question,
    QuestionType,
)
from lemely.io.correction_ai import _verify_calculated_answers


def _verify(answer: str, value: float, working: str | None = None) -> list[str]:
    q = Question.model_construct(
        id="1",
        marks=1,
        type=QuestionType.EXPLANATION,
        answer_points=[
            AnswerPoint(
                id="p1",
                point="final value",
                marks=1,
                calculated_answer=CalculatedAnswer(value=value),
            )
        ],
        parts=[],
        assessment_objectives=[],
        rejected_answers=[],
        ignored_answers=[],
    )
    awarded, matched, rejections = _verify_calculated_answers(q, answer, working, ["p1"], 1)
    assert (awarded == 1) == (matched == ["p1"]) == (rejections == [])
    return rejections


@pytest.mark.parametrize(
    ("answer", "value"),
    [
        ("3.3 × 10⁶ m/s", 3_300_000.0),
        ("3.3 x 10^6 J", 3_300_000.0),
        ("3.3×10^6", 3_300_000.0),
        ("2.2 × 10⁻¹⁸ s⁻¹", 2.2e-18),
        ("2.2 x 10^-18", 2.2e-18),
        ("1.1 × 10⁴ J", 11_000.0),
        ("11 000 J", 11_000.0),
        ("380 000 000", 380_000_000.0),
        ("3,300,000", 3_300_000.0),
        ("2 645 m", 2_645.0),
        ("1.7 MJ", 1_700_000.0),
        ("7.1 kW", 7_100.0),
        ("2.2 k(J)", 2_200.0),
        ("12.5 %", 0.125),
        ("4,4 m", 4.4),
        # already worked before the change: must keep working
        ("12.5%", 12.5),
        ("3.3e6", 3_300_000.0),
        ("4.40", 4.4),
        ("3300000", 3_300_000.0),
    ],
)
def test_printed_correct_forms_keep_the_accuracy_mark(answer: str, value: float) -> None:
    assert _verify(answer, value) == []


@pytest.mark.parametrize(
    ("answer", "value"),
    [
        ("3.4 × 10⁶ m/s", 3_300_000.0),  # wrong coefficient
        ("3.3 × 10⁵ m/s", 3_300_000.0),  # wrong exponent
        ("1.7 kJ", 1_700_000.0),  # wrong prefix: 1 700, not 1 700 000
        ("4.9 m", 4.4),
        ("-4.4", 4.4),
        ("10 6", 3_300_000.0),  # bare digits, no x/× and no ^: not a standard form
        ("3.3 × 10 6", 3_300_000.0),  # exponent without ^ or superscript is not read
    ],
)
def test_wrong_forms_still_lose_the_accuracy_mark(answer: str, value: float) -> None:
    assert _verify(answer, value) != []


def test_working_text_is_normalised_too() -> None:
    assert _verify("see working", 1_700_000.0, working="E = 1.7 × 10⁶ J") == []
