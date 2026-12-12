"""Pins `_verify_calculated_answers` on the printed-correct numeric forms.

The calculated-answer backstop must keep the accuracy mark when the student
writes the scheme's value in a printed-correct form (standard form, spaced or
comma thousands, an SI prefix on the unit, a percentage, a comma decimal mark).
Pure functions: no DB, no network.
"""

import time

import pytest

from lemely.core.loose_schemas import (
    AnswerPoint,
    CalculatedAnswer,
    Question,
    QuestionType,
)
from lemely.io.correction_ai import (
    _extract_accepted_values,
    _extract_normalised_numbers,
    _verify_calculated_answers,
)


def _verify(
    answer: str,
    value: float,
    working: str | None = None,
    *,
    accept: list[str] | None = None,
    sig_figs: int | None = None,
    dp: int | None = None,
    unit: str | None = None,
) -> list[str]:
    q = Question.model_construct(
        id="1",
        marks=1,
        type=QuestionType.EXPLANATION,
        answer_points=[
            AnswerPoint(
                id="p1",
                point="final value",
                marks=1,
                accept=accept or [],
                calculated_answer=CalculatedAnswer(
                    value=value, sig_figs=sig_figs, dp=dp, unit=unit
                ),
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


# --- forms added on top of the original set -----------------------------------


@pytest.mark.parametrize(
    ("answer", "value"),
    [
        ("14 000 kJ", 14_000_000.0),  # grouped thousands, then an SI prefix
        ("14 MJ", 14_000_000.0),
        ("-3.3 × 10⁶ J", -3_300_000.0),  # the sign is kept on a standard form
        ("\u22122.2 × 10⁻¹⁸", -2.2e-18),  # a Unicode minus sign
        ("\u2212273 °C", -273.0),  # plain number, Unicode minus (the plain reader drops it)
        ("-12.5 %", -0.125),
        ("3.3\u00d710^6 m/s", 3_300_000.0),  # no spaces round the times sign
        ("3.3 * 10^6", 3_300_000.0),
        ("3.3 \\times 10^{6}".replace("{", "").replace("}", ""), 3_300_000.0),
    ],
)
def test_signs_and_compound_forms_are_read(answer: str, value: float) -> None:
    assert _verify(answer, value) == []


@pytest.mark.parametrize(
    ("answer", "value"),
    [
        ("-3.3 × 10⁶ J", 3_300_000.0),  # wrong sign on a standard form
        ("-12.5 %", 0.125),
        ("11 000 J", 1_100.0),  # grouped thousands are 11 000, not 1 100
        ("4,400 m", 4.4),  # three digits after the comma are thousands, not a decimal
        ("points 1,2,3", 1.2),  # a list is not a comma decimal
        ("1 × 10^999", 5.0),  # an absurd exponent must not raise
        ("7.1 W", 7_100.0),  # kW vs W: the prefix is not guessed
        ("7100 W", 7.1),  # a scheme value in kW is not matched by the same quantity in W
        ("0.125", 12.5),  # the bare scale, no % sign: unchanged, still rejected
        ("12.5", 0.125),
    ],
)
def test_wrong_signs_and_scales_still_lose_the_accuracy_mark(answer: str, value: float) -> None:
    assert _verify(answer, value) != []


def test_kilowatt_prefix_matches_the_scheme_value_in_watts() -> None:
    # "7.1 kW" is 7 100 W: the prefix makes the candidate, the unit is never checked.
    assert _verify("7.1 kW", 7_100.0) == []


# --- values the point's own accept list prints (owner decision 142b) ----------


@pytest.mark.parametrize(
    ("answer", "value", "accept"),
    [
        ("7300 W", 7_100.0, ["7300 (W) OR 7.3 k(W)"]),
        ("7.3 kW", 7_100.0, ["7300 (W) OR 7.3 k(W)"]),
        ("2.7 m/s²", 2.9, ["2.7 (m / s²) if use of g as 10 clearly shown in working"]),
        ("3.84 × 10⁸ m", 3.8e8, ["3.8(4) × 10⁸ (m)", "384 000 000 (m)"]),
        ("384 000 000 m", 3.8e8, ["3.8(4) × 10⁸ (m)", "384 000 000 (m)"]),
        ("3930", 3.93, ["3930 J / (kg °C)"]),
        ("13 %", 0.125, ["0.13", "13%"]),
        ("4.6 m/s", 4.5, ["4.4 (m / s) to 4.6 (m / s) inclusive"]),  # a printed end of a range
        ("4.4 m/s", 4.5, ["4.4 (m / s) to 4.6 (m / s) inclusive"]),
    ],
)
def test_value_printed_in_the_accept_list_keeps_the_accuracy_mark(
    answer: str, value: float, accept: list[str]
) -> None:
    assert _verify(answer, value, accept=accept) == []
    # the accept list is what rescues it: without it the value is not in the answer
    assert _verify(answer, value) != []


@pytest.mark.parametrize(
    ("answer", "value", "accept"),
    [
        ("7400 W", 7_100.0, ["7300 (W) OR 7.3 k(W)"]),  # a value the scheme does not print
        ("2.5 m/s²", 2.9, ["2.7 (m / s²) if use of g as 10 clearly shown in working"]),
        ("2", 66.0, ["any rounding of 66.3265 to more than 2 s.f."]),  # a count, not an answer
        ("-273.15", -45.0, ["use of –273 or –273.15 for absolute zero"]),  # method, not an answer
        ("3.9 × 10⁸ m", 3.8e8, ["3.8(4) × 10⁸ (m)", "384 000 000 (m)"]),
        (
            "4.55 m/s",
            4.5,
            ["4.4 (m / s) to 4.6 (m / s) inclusive"],
        ),  # between the ends: no range data
        ("4 marks", 780.0, ["0.78 kJ for 4 marks"]),  # the condition's number is not an answer
        ("5", 7.0, ["ecf from part (a)", "accept 3 or 5 as the unit"]),  # prose, not a value
    ],
)
def test_numbers_the_accept_list_does_not_print_as_answers_still_lose_the_mark(
    answer: str, value: float, accept: list[str]
) -> None:
    assert _verify(answer, value, accept=accept) != []


@pytest.mark.parametrize(
    ("answer", "value", "accept"),
    [
        ("2.05 m", 2.0, ["2.0(5) (m)"]),  # the bracketed digit is part of one printed form
        ("2.0 m", 1.0, ["2.0(5) (m)"]),  # ... and absent from the other
    ],
)
def test_optional_bracketed_digits_in_an_accept_value_are_read_both_ways(
    answer: str, value: float, accept: list[str]
) -> None:
    assert _verify(answer, value, accept=accept) == []


def test_accept_value_is_compared_with_the_points_own_precision() -> None:
    # sig_figs=1 on the point: 7400 rounds to the printed 7000, as the scheme value would.
    assert _verify("7400 J", 3.0, accept=["7000 (J)"], sig_figs=1) == []
    # without the precision the same pair is 5% apart, so the mark is cut
    assert _verify("7400 J", 3.0, accept=["7000 (J)"]) != []


# --- prose accept entries print no answer (review of PR 472, B1) ---------------


@pytest.mark.parametrize(
    ("answer", "working", "value", "accept", "dp"),
    [
        ("x = 9", "3 × 3", 6.71, ["allow 2 or 3 s.f."], None),
        ("x = 9", "2 × 4", 5.37, ["5.37 correct to 2 dp"], None),
        ("x = 9", "3 + 1", 66.3, ["any rounding of 66.3265 to 3 or more s.f."], None),
        ("x = 9", "3 × 3", 6.71, ["3sf"], None),
        ("x = 9", "2 × 3", 6.71, ["2 s f"], None),
        ("x = 9", "1 + 5", 6.71, ["6.7 to 1 dp"], None),
        ("x = 9", "0 + 2", 6.71, ["0 if no working"], None),
        ("2.4", None, 6.0, ["2 s.f."], 0),
        ("x = 9", "3 + 2", 6.71, ["3 significant figures", "2 decimal places"], None),
        ("x = 9", "1 + 1", 6.71, ["1 mark if unit missing"], None),
    ],
)
def test_prose_accept_entries_print_no_accepted_value(
    answer: str, working: str | None, value: float, accept: list[str], dp: int | None
) -> None:
    # A count of figures, places or marks is not a printed answer: the small
    # integer in the student's working must not keep the accuracy mark.
    assert _verify(answer, value, working, accept=accept, dp=dp) != []


def test_one_prose_side_drops_the_whole_accept_entry() -> None:
    # "5.37" is a printed value, but the entry as a whole is a rounding rule.
    assert _verify("x = 5.37", 6.0, accept=["5.37 correct to 2 dp"]) != []
    # an entry whose every side is a value with its unit still counts
    assert _verify("7.3 kW", 7_100.0, accept=["7300 (W) OR 7.3 k(W)"]) == []
    assert _verify("4.5 m/s", 9.0, accept=["4.4 (m / s) to 4.6 (m / s) inclusive"]) != []


# --- coordinates and lists are not comma decimals (review of PR 472, B2) -------


@pytest.mark.parametrize(
    ("answer", "working", "value"),
    [
        ("x = 7", "midpoint (4,5)", 4.5),
        ("m = 3", "through (1,25)", 1.25),
        ("x = 9", "costs 2,50 and 3", 2.5),  # a comma decimal is read from the answer only
        ("point (4,5)", None, 4.5),  # a coordinate pair in the answer itself
        ("x = [1,25]", None, 1.25),
        ("x = 9", "point (3,300)", 3300.0),  # grouped thousands in brackets are a pair too
        ("4,5, 6", None, 4.5),  # a list
    ],
)
def test_coordinates_and_lists_are_not_comma_decimals(
    answer: str, working: str | None, value: float
) -> None:
    assert _verify(answer, value, working) != []


@pytest.mark.parametrize(
    ("answer", "value"),
    [
        ("4,4 m", 4.4),
        ("x = 4,4 m", 4.4),
        ("3,300 J", 3_300.0),
        ("(a) 4,4 m", 4.4),  # brackets that close before the number are not a pair
    ],
)
def test_comma_forms_in_the_answer_field_are_still_read(answer: str, value: float) -> None:
    assert _verify(answer, value) == []


# --- the accept parser is bounded on hostile scheme text (review of PR 472, B3) -


@pytest.mark.parametrize(
    "entry",
    [
        "1" + " " * 20_000 + "x",
        " " * 20_000,
        "1" + " " * 20_000 + "\u00d7",
        "1 \u00d7 10" + " " * 20_000 + "y",
        "1" + " \t\n" * 7_000 + "to 2",
        "5 or " * 5_000,
        "1" * 100_000,
    ],
    ids=[
        "number-then-spaces",
        "spaces-only",
        "number-times-spaces",
        "standard-form-spaces",
        "mixed-whitespace-to",
        "repeated-or",
        "long-digit-run",
    ],
)
def test_accept_parser_is_fast_on_hostile_entries(entry: str) -> None:
    started = time.perf_counter()
    _extract_accepted_values([entry])
    assert time.perf_counter() - started < 1.0


def test_oversized_or_empty_accept_entries_print_nothing() -> None:
    assert _extract_accepted_values([" " * 20_000, "5 or " * 5_000 + "5", "1" * 100_000]) == []


def test_accept_parser_still_reads_a_value_set_in_a_long_run_of_spaces() -> None:
    # whitespace runs are collapsed before parsing, so a padded entry is read as its short form
    assert _extract_accepted_values(
        ["7300" + " " * 5_000 + "(W)" + " " * 5_000 + "OR  7.3 k(W)"]
    ) == [7_300.0]


# --- a non-finite number never raises (review of PR 472, S1) -------------------


@pytest.mark.parametrize(
    "answer",
    [
        "9 \u00d7 10^308",  # 9e308 overflows a float to inf
        "1e400",  # the plain reader overflows the same way
        "1" + ",000" * 133,  # a 400-digit grouped number
        "-1e400",
    ],
)
@pytest.mark.parametrize("precision", [{"sig_figs": 2}, {"dp": 2}, {}])
def test_overflowing_numbers_never_raise_and_never_match(
    answer: str, precision: dict[str, int]
) -> None:
    assert _verify(answer, 5.0, **precision) != []


def test_a_huge_finite_number_is_still_compared_without_raising() -> None:
    assert _verify("1.7 \u00d7 10^308", 1.7e308, sig_figs=2) == []
    assert _verify("1.7 \u00d7 10^308", 5.0, sig_figs=2) != []


def test_overflow_yields_no_normalised_candidate_and_no_accepted_value() -> None:
    assert _extract_normalised_numbers("9 \u00d7 10^308") == []
    assert _extract_accepted_values(["9 \u00d7 10^308 (J)", "1" * 400]) == []


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_a_non_finite_scheme_value_is_cut_without_raising(value: float) -> None:
    assert _verify("5", value, sig_figs=2) != []


# --- an exponent is not read again as a coefficient (review of PR 472, S2) -----


@pytest.mark.parametrize(
    ("working", "value"),
    [
        ("10^2 × 10^3", 2_000.0),
        ("10^4 × 10^4", 40_000.0),
        ("10² × 10³", 2_000.0),
        ("10^2 x 10^3", 2_000.0),
    ],
)
def test_an_exponent_is_not_read_again_as_a_coefficient(working: str, value: float) -> None:
    assert _verify("E = 50 J", value, working) != []


def test_a_coefficient_before_a_power_of_ten_is_still_read() -> None:
    assert _verify("see working", 2_000.0, "2 × 10^3") == []
    assert _verify("see working", 3e-5, "3 × 10^-5") == []


# --- an SI prefix is read only on a unit the point expects (review of PR 472, S3) -


@pytest.mark.parametrize(
    ("answer", "working", "value", "unit"),
    [
        ("E = 50 J", "m = 5 kg", 5_000.0, None),  # given mass in working, unit unknown
        ("E = 50 J", "m = 5 kg", 5_000.0, "J"),
        ("E = 50 J", "m = 5 kg", 5_000.0, "N"),
        ("see working", "count 4 Ms", 4e6, None),
        ("see working", "3 Gs", 3e9, None),
        ("see working", "5k(x+2)", 5_000.0, None),  # algebra, not a unit
        ("see working", "5k(x+2)", 5_000.0, "J"),
        ("see working", "5 kg", 5_000.0, "kg"),  # the scheme is in kg: 5 kg is 5, not 5000
        ("1.7 MJ", None, 1.7e6, "W"),  # a prefix on a unit the point does not ask for
        ("7.1 kW", None, 7_100.0, "J"),
    ],
)
def test_si_prefix_is_not_read_on_a_unit_the_point_does_not_expect(
    answer: str, working: str | None, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, working, unit=unit) != []


@pytest.mark.parametrize(
    ("answer", "value", "unit"),
    [
        ("5 kg", 5_000.0, "g"),  # the scheme is in grams
        ("7.1 kW", 7_100.0, "W"),
        ("1.7 MJ", 1.7e6, "J"),
        ("3 Ms", 3e6, "s"),
        ("2.2 k(J)", 2_200.0, "J"),
        ("2 km", 2_000.0, "m"),
        ("2 km/s", 2_000.0, "m/s"),
        ("14 000 kJ", 1.4e7, "J"),
        ("1.7 MJ", 1.7e6, None),  # unit unknown: the SI units a prefix usually rides on
        ("7.1 kW", 7_100.0, None),
        ("2.2 k(J)", 2_200.0, None),
        ("2 kPa", 2_000.0, None),
    ],
)
def test_si_prefix_is_read_on_a_unit_the_point_expects(
    answer: str, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, unit=unit) == []


def test_si_prefix_in_an_accept_value_follows_the_same_unit_rule() -> None:
    # the scheme is in grams: "5 kg" printed in its accept list is 5000 g
    assert _verify("5000 g", 1.0, accept=["5 kg"], unit="g") == []
    # no unit named: a kilogram is not scaled, so the printed 5 is not 5000
    assert _verify("5000 g", 1.0, accept=["5 kg"]) != []


# --- an accept entry yields a value only if all of it is a clean number (review of PR 472, B4)


@pytest.mark.parametrize(
    ("answer", "working", "value", "accept"),
    [
        ("1/6", None, 0.0833, ["1/12"]),  # any answer holding a "1" used to keep the mark
        ("0.4", "5 + 3", 0.625, ["5/8"]),
        ("10", "5 + 5", 25.0, ["5²"]),
        ("10", "2 + 2", 8.0, ["2^3"]),
        ("x = 7", "10 + 3", 10_000.0, ["10⁴ Pa"]),
        ("x = 9", "4 + 1", 12.57, ["4 pi"]),
        ("x = 9", "12 + 1", 0.6, ["12 out of 20"]),
        ("x = 9", "3 + 1", 0.75, ["3 by 4"]),
        ("x = 9", "2.5 + 1", 5.0, ["2.5*2"]),
        ("x = 9", "2 + 1", 0.667, ["2/3 cm"]),
        ("x = 9", "1 + 1", 0.0833, ["0.0833 or 1/12"]),
    ],
)
def test_accept_entry_that_is_not_one_clean_number_yields_no_leading_number(
    answer: str, working: str | None, value: float, accept: list[str]
) -> None:
    assert _verify(answer, value, working, accept=accept) != []


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("1/12", [1 / 12]),
        ("5/8", [5 / 8]),
        ("2/3 cm", [2 / 3]),
        ("0.0833 or 1/12", [0.0833, 1 / 12]),
        ("-1/4", [-0.25]),
        ("1 / 4 m", [0.25]),
        ("5 m s^-1", [5.0]),
        ("5 m/s²", [5.0]),
        ("5 m²", [5.0]),
        ("5 m2", [5.0]),
        ("5 kg m^-3", [5.0]),
        ("5 Ω", [5.0]),
        ("5 µm", [5.0]),
        ("5 °C", [5.0]),
        ("5 oe", [5.0]),
        ("3930 J / (kg °C)", [3930.0]),
        ("13%", [0.13]),
        ("1 × 10⁻³ s⁻¹", [1e-3]),
        ("4,4 m", []),  # no comma decimal in a scheme entry
        ("3,300 m", [3300.0]),
        ("1/0", []),
        ("1/12/2023", []),
        ("1/12.5", []),
        ("1 1/2", []),
        ("0.5/2", []),
        ("5²", []),
        ("2^3", []),
        ("10⁴ Pa", []),
        ("10^-3", []),
        ("4 pi", []),
        ("12 out of 20", []),
        ("3 by 4", []),
        ("2.5*2", []),
        ("5 per 2", []),
        ("3 and 5", []),
        ("5 m - 3", []),
        ("5 m 3", []),
        ("5 m^", []),
    ],
)
def test_accept_entry_values(entry: str, expected: list[float]) -> None:
    assert _extract_accepted_values([entry]) == pytest.approx(expected)


def test_a_fraction_in_the_accept_list_keeps_a_matching_answer() -> None:
    assert _verify("1/12", 0.0833, accept=["1/12"], dp=None) == []
    assert _verify("0.083", 9.0, accept=["1/12"]) == []
    assert _verify("0.0833", 9.0, accept=["0.0833 or 1/12"]) == []
    assert _verify("0.17", 9.0, accept=["1/12"]) != []


# --- a prefix or % is read from the answer, never from the working (review of PR 472, B5) ---


@pytest.mark.parametrize(
    ("answer", "working", "value", "unit"),
    [
        ("500", "5 km × 100", 5_000.0, "m"),  # the classic ×100 for ×1000
        ("250", "2.5 kg × 100", 2_500.0, "g"),
        ("3200 J", "3.2 MJ × 1000", 3.2e6, "J"),
        ("3.5", "35% = 35 ÷ 10", 0.35, None),
        ("see working", "P = 7.1 kW", 7_100.0, "W"),  # an intermediate in working is not the answer
        ("see working", "12.5 %", 0.125, None),
        ("x = 9", "14 000 kJ", 1.4e7, "J"),
        ("x = 9", "3,300,000", 3_300_000.0, None),  # grouped: answer only
        ("x = 9", "2 100 times", 2_100.0, None),
        ("x = 9", "2 100 \u00d7 10^3", 2_100_000.0, None),  # not a plain coefficient
    ],
)
def test_prefix_percent_and_grouped_forms_are_not_read_from_working(
    answer: str, working: str, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, working, unit=unit) != []


@pytest.mark.parametrize(
    ("answer", "working", "value", "unit"),
    [
        ("5 km", None, 5_000.0, "m"),  # the same forms in the answer field are read
        ("12.5 %", None, 0.125, None),
        ("x = 9", "E = 1.7 × 10⁶ J", 1_700_000.0, None),  # standard form in working still counts
        ("x = 9", "2.2 x 10^-18", 2.2e-18, None),
        ("x = 9", "AC = 28.89", 28.89, None),  # plain numbers in working, as on develop
        # working: the left side of an equation is still read
        ("see working", "E = 3.3 \u00d7 10\u2076 = 3 300 000 J", 3.3e6, "J"),
    ],
)
def test_forms_read_from_the_answer_and_standard_form_in_working_still_count(
    answer: str, working: str | None, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, working, unit=unit) == []


# --- a dash after a number keeps its sign: no positive value from "-3.3 x 10^6" (PR 472, B6, B7)


@pytest.mark.parametrize(
    ("answer", "working", "value", "unit"),
    [
        ("x = 2\n\u22123.3 \u00d7 10^6", None, 3.3e6, None),  # the sign opens a new line
        ("x = 9", "m = 2\n-3.3 \u00d7 10^6", 3.3e6, None),  # in working, ASCII hyphen
        ("(b) -3.3 \u00d7 10^6", None, 3.3e6, None),  # after a part label
        ("(ii) \u22122.5%", None, 0.025, None),
        ("(a) \u20131.7 MJ", None, 1.7e6, "J"),
        ("\u0394H = 2 \u00d7 445\n\u2212890 kJ", None, 890_000.0, "J"),
    ],
)
def test_a_negative_form_after_a_number_or_a_label_is_not_the_positive_value(
    answer: str, working: str | None, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, working, unit=unit) != []


@pytest.mark.parametrize(
    ("answer", "value", "unit"),
    [
        ("x = 2\n\u22123.3 \u00d7 10^6", -3.3e6, None),
        ("(b) -3.3 \u00d7 10^6", -3.3e6, None),
        ("(ii) \u22122.5%", -0.025, None),
        ("\u0394H = 2 \u00d7 445\n\u2212890 kJ", -890_000.0, "J"),
    ],
)
def test_the_same_negative_form_still_keeps_a_negative_value(
    answer: str, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, unit=unit) == []


@pytest.mark.parametrize(
    "text",
    [
        "1 \u2212" * 100_000,
        "1 " * 150_000,
        "1 \u2212 10^3 " * 25_000,
        "2 \u00d7 10^3 " * 30_000,
        "1 \n" * 100_000 + "\u22123.3 \u00d7 10^6",
    ],
    ids=["number-dash", "numbers", "number-dash-power", "standard-forms", "number-lines"],
)
def test_reading_a_300k_character_answer_and_working_stays_fast(text: str) -> None:
    # CPU time, so other processes on the machine do not count; linear code takes ~0.3 s here
    started = time.process_time()
    _extract_normalised_numbers(text)
    _extract_normalised_numbers(text, comma_decimal=False, standard_form_only=True)
    assert time.process_time() - started < 1.0


# --- the left side of an equation in the answer is a restated given (review of PR 472, S2) ---


@pytest.mark.parametrize(
    ("answer", "value", "unit"),
    [
        ("5 km = 500 m", 5_000.0, "m"),  # a wrong conversion: only the right side is the answer
        ("x = 5 km = 500 m", 5_000.0, "m"),
        ("2.5 kg = 250 g", 2_500.0, "g"),
        ("3.2 MJ = 3200 J", 3.2e6, "J"),
        ("7.1 kW = 710 W", 7_100.0, "W"),
        ("3.2 k(J) = 320 J", 3_200.0, "J"),
        ("35% = 3.5", 0.35, None),
        ("35% = 0.035", 0.35, None),
        ("5 \u00d7 10^3 = 500", 5_000.0, None),
        ("5 \u00d7 10^3 m = about 500 m", 5_000.0, "m"),
        ("5 km =\n500 m", 5_000.0, "m"),  # the number is on the next line
    ],
)
def test_a_wrong_right_side_is_not_rescued_by_the_given_on_the_left(
    answer: str, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, unit=unit) != []


@pytest.mark.parametrize(
    ("answer", "value", "unit"),
    [
        ("5 km", 5_000.0, "m"),
        ("x = 500 m", 500.0, "m"),  # a variable on the left reads as before
        ("500 m = 0.5 km", 500.0, "m"),
        ("F = 2.5 N", 2.5, "N"),
        ("E = 1.7 MJ", 1.7e6, "J"),
        ("1.7 MJ = 1 700 000 J", 1.7e6, "J"),
        ("1.7 MJ = 1.7 \u00d7 10^6 J", 1.7e6, "J"),
        ("5 km = 5000 m", 5_000.0, "m"),
        ("7.1 kW = 7100 W", 7_100.0, "W"),
        ("12.5% = 0.125", 0.125, None),
        ("12.5% = 1/8", 0.125, None),
        ("35% = 35 \u00f7 100 = 0.35", 0.35, None),
        ("3.3 \u00d7 10^6 = 3 300 000", 3.3e6, None),
        ("3.3 \u00d7 10^6 m/s = 3 300 000 m/s", 3.3e6, None),
        ("5 km = x", 5_000.0, "m"),  # no number on the right: the left side is the answer
        ("5 km =", 5_000.0, "m"),
    ],
)
def test_an_equation_keeps_a_right_answer_on_either_side(
    answer: str, value: float, unit: str | None
) -> None:
    assert _verify(answer, value, unit=unit) == []


@pytest.mark.parametrize(
    "text",
    [
        "5 km = " * 43_000,
        "5 % = " * 50_000,
        "2 \u00d7 10^3 m s^-1 = " * 20_000,
        "5 k" + " " * 100_000 + "m" + " " * 100_000 + "= 5",
        "1 \u00d7 10^3 " + "m" * 100_000 + " = 4",
    ],
    ids=["kilometres", "percentages", "standard-form-units", "space-runs", "letter-run"],
)
def test_the_equation_check_stays_linear_on_a_long_answer(text: str) -> None:
    started = time.process_time()
    _extract_normalised_numbers(text)
    assert time.process_time() - started < 1.0
