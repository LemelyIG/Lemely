import pytest

from lemely.core.loose_schemas import MarkScheme
from lemely.core.paper_selection import (
    OptionalSection,
    PaperScore,
    PaperSelection,
    available_marks,
    rubric_selection,
    score_paper,
)

SECTION_A = {"1": 8, "2": 8, "3": 8, "4": 7, "5": 7, "6": 7}
SECTION_B = {"7": 10, "8": 10, "9": 10, "10": 10}
PAPER_MARKS = SECTION_A | SECTION_B


def selection(question_ids=("7", "8", "9", "10"), answer_count=3):
    return PaperSelection(optional_sections=(OptionalSection(question_ids, answer_count),))


def test_available_marks_count_only_the_required_optional_questions():
    assert sum(PAPER_MARKS.values()) == 85

    assert available_marks(selection(), PAPER_MARKS) == 75


def test_available_marks_use_the_highest_member_maxima():
    marks = {"1": 5, "2": 4, "3": 6, "4": 8}

    assert available_marks(selection(("2", "3", "4"), 2), marks) == 5 + 8 + 6


def test_two_completed_optional_questions_score_out_of_the_available_maximum():
    scores = SECTION_A | {"7": 10, "8": 10}

    assert score_paper(selection(), PAPER_MARKS, scores) == PaperScore(
        awarded=65, available=75, counted_question_ids=("7", "8")
    )


def test_four_attempts_count_the_best_three_whole_questions():
    scores = SECTION_A | {"7": 4, "8": 10, "9": 7, "10": 9}

    assert score_paper(selection(), PAPER_MARKS, scores) == PaperScore(
        awarded=45 + 26, available=75, counted_question_ids=("8", "9", "10")
    )


def test_tied_scores_keep_the_earlier_question():
    scores = {"7": 7, "8": 10, "9": 7, "10": 7}

    assert score_paper(selection(), PAPER_MARKS, scores) == PaperScore(
        awarded=24, available=75, counted_question_ids=("7", "8", "9")
    )


def test_scored_zero_is_counted_before_an_unscored_question():
    scores = {"8": 0, "9": 3}

    assert score_paper(selection(), PAPER_MARKS, scores) == PaperScore(
        awarded=3, available=75, counted_question_ids=("8", "9")
    )


def test_sections_are_selected_independently():
    two_sections = PaperSelection(
        optional_sections=(
            OptionalSection(("2", "3"), 1),
            OptionalSection(("4", "5", "6"), 2),
        )
    )
    marks = {"1": 10, "2": 5, "3": 5, "4": 4, "5": 4, "6": 4}
    scores = {"1": 9, "2": 2, "3": 5, "4": 1, "5": 4, "6": 3}

    assert score_paper(two_sections, marks, scores) == PaperScore(
        awarded=9 + 5 + 7, available=10 + 5 + 8, counted_question_ids=("3", "5", "6")
    )


@pytest.mark.parametrize(
    ("question_ids", "answer_count"),
    [
        (("7", "8", "9", "10"), 0),
        (("7", "8", "9", "10"), 4),
        (("7", "8", "9", "10"), 5),
        (("7", "8", "9", "10"), True),
        (("7", "8", "9", "10"), 2.0),
        (("7",), 1),
        (("7", "8", "8"), 2),
        (("7", "", "9"), 2),
        (("7", 8, "9"), 2),
    ],
)
def test_malformed_sections_are_rejected(question_ids, answer_count):
    with pytest.raises(ValueError):
        OptionalSection(question_ids, answer_count)


def test_a_question_cannot_belong_to_two_sections():
    with pytest.raises(ValueError, match="more than one optional section"):
        PaperSelection(
            optional_sections=(OptionalSection(("7", "8"), 1), OptionalSection(("8", "9"), 1))
        )


def test_a_selection_needs_at_least_one_section():
    with pytest.raises(ValueError):
        PaperSelection(optional_sections=())


def test_list_inputs_are_stored_as_tuples():
    section = OptionalSection(["7", "8"], 1)

    assert PaperSelection(optional_sections=[section]) == PaperSelection(
        optional_sections=(OptionalSection(("7", "8"), 1),)
    )


def test_members_missing_from_the_paper_are_rejected():
    with pytest.raises(ValueError, match="11"):
        available_marks(selection(("9", "10", "11"), 2), PAPER_MARKS)

    with pytest.raises(ValueError, match="11"):
        score_paper(selection(("9", "10", "11"), 2), PAPER_MARKS, {})


@pytest.mark.parametrize("scores", [{"11": 1}, {"7": 11}, {"7": -1}])
def test_scores_outside_the_paper_are_rejected(scores):
    with pytest.raises(ValueError):
        score_paper(selection(), PAPER_MARKS, scores)


PAPER_2 = [("1", 15), ("2", 15), ("3", 15), ("4", 10), ("5", 10), ("6", 10), ("7", 10)]


def test_the_5070_paper_two_rubric_selects_the_last_four_questions():
    assert rubric_selection("5070", 2, 75, PAPER_2) == PaperSelection(
        (OptionalSection(("4", "5", "6", "7"), 3),)
    )
    assert available_marks(rubric_selection("5070", 2, 75, PAPER_2), dict(PAPER_2)) == 75


@pytest.mark.parametrize(
    ("subject", "paper", "maximum", "totals"),
    [
        ("0610", 2, 75, PAPER_2),
        ("5070", 4, 75, PAPER_2),
        ("5070", 2, 80, PAPER_2),
        ("5070", 2, 75, PAPER_2[:4]),
        ("5070", 2, 75, [*PAPER_2[:6], ("7", 9)]),
        ("5070", 2, 75, [("1", 20), *PAPER_2[1:]]),
        ("5070", 2, 75, [*PAPER_2[:6], ("6", 10)]),
        (
            "5070",
            2,
            75,
            [("1", 15), ("2", 15), ("3", 15), ("4", 10), ("4", 10), ("6", 10), ("7", 10)],
        ),
    ],
)
def test_a_paper_that_does_not_fit_the_rubric_has_no_selection(subject, paper, maximum, totals):
    assert rubric_selection(subject, paper, maximum, totals) is None


def test_a_mark_scheme_carries_a_selection_that_round_trips():
    data = {
        "metadata": {
            "subject": "Chemistry",
            "subject_code": "5070",
            "paper_number": 2,
            "paper_variant": 1,
            "session_month": "May/June",
            "session_year": 2019,
            "paper_type": "theory_extended",
            "scheme_format": "point_based",
            "maximum_mark": 75,
        },
        "questions": [{"id": "1", "type": "recall", "marks": 1, "answer_points": []}],
        "paper_selection": {"optional_sections": [{"question_ids": ["7", "8"], "answer_count": 1}]},
    }
    scheme = MarkScheme.model_validate(data)
    assert scheme.paper_selection == PaperSelection((OptionalSection(("7", "8"), 1),))
    restored = MarkScheme.model_validate_json(scheme.model_dump_json())
    assert restored.paper_selection == scheme.paper_selection
    del data["paper_selection"]
    bare = MarkScheme.model_validate(data)
    assert bare.paper_selection is None
    assert "paper_selection" not in bare.model_dump()
    assert "paper_selection" not in bare.model_dump_json()


def test_a_malformed_selection_is_refused_when_a_scheme_loads():
    with pytest.raises(ValueError):
        MarkScheme.model_validate(
            {
                "metadata": {
                    "subject": "Chemistry",
                    "subject_code": "5070",
                    "paper_number": 2,
                    "paper_variant": 1,
                    "session_month": "May/June",
                    "session_year": 2019,
                    "paper_type": "theory_extended",
                    "scheme_format": "point_based",
                    "maximum_mark": 75,
                },
                "questions": [{"id": "1", "type": "recall", "marks": 1, "answer_points": []}],
                "paper_selection": {
                    "optional_sections": [{"question_ids": ["7", "8"], "answer_count": 2}]
                },
            }
        )


def test_the_selection_is_not_in_the_scheme_parse_json_schema():
    import json

    assert "paper_selection" not in json.dumps(MarkScheme.model_json_schema())
