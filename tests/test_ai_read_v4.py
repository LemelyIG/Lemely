"""AI read v4 (lane C of the L8 repair program): guidance as notes, reject and ignore lists.

The reply of a refused leaf may now carry ``reject`` and ``ignore`` (strings the cell prints after
an R or an I), the leaf's ``notes`` are the printed guidance column, and the prompt that asks for
all this is the new version ``ai-read-4``; ``ai-read-3`` stays byte-for-byte what was measured.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from lemely.io.ai_read import AiReadRejected, check_reply, parse_reply
from tests.test_ai_read import cell_of, pt, refusal, reply, sm

# A tick table as the extracted rows print it: 3 ticks credited, 3 rows with no tick.
TICK_TEXT = """\
deepening of the voice ✓ ;
growth of facial and pubic hair ✓ ;
muscular development ✓ ;
breasts develop
menstruation begins
pelvis widens"""
TICK_POINTS = [
    "deepening of the voice ✓",
    "growth of facial and pubic hair ✓",
    "muscular development ✓",
]

GUIDANCE = "R decreases\nIGNORE one which goes milkier\nA gas collected"

PLAIN_TEXT = """\
volume of gas produced ;
the reaction is faster / rate increases ;
more collisions per second ;"""
PLAIN_POINTS = [
    "volume of gas produced",
    "the reaction is faster / rate increases",
    "more collisions per second",
]


def plain_cell(guidance: str | None = GUIDANCE) -> Any:
    return cell_of(refusal(PLAIN_TEXT, qid="3", marks=3, reason="other", guidance=guidance))


def plain_reply(**extra: Any) -> dict[str, Any]:
    return reply("3", 3, PLAIN_POINTS, sm(pt(1), pt(2), pt(3)), **extra)


def rejects_with(cell: Any, payload: dict[str, Any]) -> AiReadRejected:
    with pytest.raises(AiReadRejected) as caught:
        check_reply(cell, json.dumps(payload))
    return caught.value


# --- C5.1: the printed guidance column is the leaf's notes --------------------------------------


def test_an_accepted_leaf_carries_the_printed_guidance_as_its_notes() -> None:
    question = check_reply(plain_cell(), json.dumps(plain_reply()))
    assert question.notes == GUIDANCE


def test_a_leaf_with_no_guidance_has_no_notes() -> None:
    for guidance in (None, "", "  \n "):
        question = check_reply(plain_cell(guidance), json.dumps(plain_reply()))
        assert question.notes is None


# --- C5.2: reject and ignore ---------------------------------------------------------------------


def test_reject_and_ignore_become_the_leafs_rejected_and_ignored_answers() -> None:
    payload = plain_reply(reject=["decreases"], ignore=["one which goes milkier"])
    question = check_reply(plain_cell(), json.dumps(payload))
    assert question.rejected_answers == ["decreases"]
    assert question.ignored_answers == ["one which goes milkier"]


def test_a_reply_without_reject_and_ignore_is_still_a_valid_reply() -> None:
    parsed = parse_reply(json.dumps(plain_reply()))
    assert parsed.reject == []
    assert parsed.ignore == []
    question = check_reply(plain_cell(), json.dumps(plain_reply()))
    assert question.rejected_answers == []
    assert question.ignored_answers == []


def test_a_reject_string_the_cell_does_not_print_is_rejected() -> None:
    caught = rejects_with(plain_cell(), plain_reply(reject=["any answer about magnets"]))
    assert caught.code == "text_not_in_source"
    assert "reject" in caught.detail


def test_an_ignore_string_the_cell_does_not_print_is_rejected() -> None:
    caught = rejects_with(plain_cell(), plain_reply(ignore=["a made up line"]))
    assert caught.code == "text_not_in_source"
    assert "ignore" in caught.detail


def test_a_blank_reject_string_is_rejected() -> None:
    assert rejects_with(plain_cell(), plain_reply(reject=[""])).code == "text_not_in_source"


def test_ignore_text_printed_straight_after_the_word_ignore_is_printed() -> None:
    # V4 refuses an ``accept`` string that follows "ignore" or "not" (it is what is NOT accepted);
    # for an ignore or reject list that same position is where the string belongs.
    cell = plain_cell("IGNORE one which goes milkier\nreject decreases\nnot oxygen")
    payload = plain_reply(
        ignore=["one which goes milkier"], reject=["decreases", "not oxygen", "oxygen"]
    )
    question = check_reply(cell, json.dumps(payload))
    assert question.ignored_answers == ["one which goes milkier"]
    assert question.rejected_answers == ["decreases", "not oxygen", "oxygen"]


def test_an_accept_string_after_a_negation_is_still_refused() -> None:
    cell = plain_cell("IGNORE one which goes milkier")
    payload = plain_reply()
    payload["points"][0]["accept"] = ["one which goes milkier"]
    assert rejects_with(cell, payload).code == "text_not_in_source"


def test_reject_and_ignore_must_be_lists_of_strings() -> None:
    assert rejects_with(plain_cell(), plain_reply(reject="decreases")).code == ("invalid_reply")
    assert rejects_with(plain_cell(), plain_reply(ignore=[1])).code == "invalid_reply"


def test_another_unknown_key_is_still_an_invalid_reply() -> None:
    assert rejects_with(plain_cell(), plain_reply(rejected=[])).code == "invalid_reply"


def test_reject_and_ignore_are_not_part_of_the_structure_signature() -> None:
    from lemely.io.ai_read import structure_signature

    bare = check_reply(plain_cell(), json.dumps(plain_reply()))
    listed = check_reply(plain_cell(), json.dumps(plain_reply(reject=["decreases"], ignore=[])))
    assert structure_signature(bare) == structure_signature(listed)


# --- B1 (review of PR #483): a reject or ignore string is never a creditable answer ------------

#: A cell with no guidance column that prints its R / I inside the rows.
INLINE_TEXT = """\
volume of gas produced ;
the reaction is faster ; R decreases
more collisions per second ; I the word quickly"""


def inline_cell() -> Any:
    return cell_of(refusal(INLINE_TEXT, qid="3", marks=3, reason="other", guidance=None))


def test_a_reject_string_that_is_only_a_credited_row_is_refused_when_there_is_guidance() -> None:
    # The string is printed in the rows, not in the guidance: a creditable answer, not an R line.
    caught = rejects_with(plain_cell(), plain_reply(reject=["volume of gas produced"]))
    assert caught.code == "text_not_in_source"
    assert "reject" in caught.detail


def test_an_ignore_string_that_is_only_a_credited_row_is_refused_when_there_is_guidance() -> None:
    caught = rejects_with(plain_cell(), plain_reply(ignore=["more collisions per second"]))
    assert caught.code == "text_not_in_source"
    assert "ignore" in caught.detail


def test_a_tick_row_cannot_be_the_reject_string_of_its_own_table() -> None:
    cell = cell_of(
        refusal(TICK_TEXT, qid="3c_ii", marks=3, reason="other", guidance="R each additional tick")
    )
    payload = reply(
        "3c_ii",
        3,
        [*TICK_POINTS, "breasts develop", "menstruation begins", "pelvis widens"],
        {
            "kind": "penalty",
            "base": sm(pt(1), pt(2), pt(3)),
            "extras": [pt(4), pt(5), pt(6)],
            "allowed": 3,
            "per": 1,
        },
        point_marks={4: 0, 5: 0, 6: 0},
        reject=["deepening of the voice ✓"],
    )
    assert rejects_with(cell, payload).code == "text_not_in_source"


def test_without_guidance_a_reject_string_must_follow_an_r_or_reject_marker() -> None:
    cell = plain_cell(None)
    assert rejects_with(cell, plain_reply(reject=["volume of gas produced"])).code == (
        "text_not_in_source"
    )
    assert rejects_with(cell, plain_reply(ignore=["the reaction is faster"])).code == (
        "text_not_in_source"
    )


def test_without_guidance_a_string_printed_after_r_or_i_in_the_rows_is_accepted() -> None:
    payload = reply(
        "3",
        3,
        [
            "volume of gas produced",
            "the reaction is faster",
            "more collisions per second",
        ],
        sm(pt(1), pt(2), pt(3)),
        reject=["decreases"],
        ignore=["the word quickly"],
    )
    question = check_reply(inline_cell(), json.dumps(payload))
    assert question.rejected_answers == ["decreases"]
    assert question.ignored_answers == ["the word quickly"]


def test_a_marker_far_before_the_string_does_not_make_it_a_reject_string() -> None:
    far = (
        "R decreases\nvolume of gas produced ;\nthe reaction is faster and so the rate of "
        "reaction increases over the whole of the investigation ;\nmore collisions per second ;"
        "\nthe magnet attracts iron"
    )
    payload = reply(
        "3",
        3,
        [
            "volume of gas produced",
            "the reaction is faster and so the rate of reaction increases over the whole of the "
            "investigation",
            "more collisions per second",
        ],
        sm(pt(1), pt(2), pt(3)),
        reject=["the magnet attracts iron"],
    )
    cell = cell_of(refusal(far, qid="3", marks=3, reason="other", guidance=None))
    assert rejects_with(cell, payload).code == "text_not_in_source"
    near = {**payload, "reject": ["decreases"]}
    assert check_reply(cell, json.dumps(near)).rejected_answers == ["decreases"]


def test_a_reject_string_inside_the_text_of_a_credited_point_is_refused() -> None:
    # Printed in the guidance after an R, yet a credited point's own words contain it.
    cell = plain_cell("R volume\nA gas collected")
    caught = rejects_with(cell, plain_reply(reject=["volume"]))
    assert caught.code == "text_not_in_source"
    assert "credited" in caught.detail


def test_an_ignore_string_equal_to_a_credited_point_is_refused() -> None:
    cell = plain_cell("I more collisions per second")
    caught = rejects_with(cell, plain_reply(ignore=["more collisions per second"]))
    assert caught.code == "text_not_in_source"
    assert "credited" in caught.detail


def test_a_reject_string_equal_to_an_accept_of_a_credited_point_is_refused() -> None:
    cell = plain_cell("A gas collected\nR gas collected")
    payload = plain_reply(reject=["gas collected"])
    payload["points"][0]["accept"] = ["gas collected"]
    caught = rejects_with(cell, payload)
    assert caught.code == "text_not_in_source"
    assert "credited" in caught.detail


def test_a_reject_string_may_equal_a_zero_mark_row_of_a_tick_table() -> None:
    # "breasts develop" is a printed wrong row (0 marks), not a creditable answer.
    cell = cell_of(
        refusal(TICK_TEXT, qid="3c_ii", marks=3, reason="other", guidance="R breasts develop")
    )
    payload = reply(
        "3c_ii",
        3,
        [*TICK_POINTS, "breasts develop", "menstruation begins", "pelvis widens"],
        {
            "kind": "penalty",
            "base": sm(pt(1), pt(2), pt(3)),
            "extras": [pt(4), pt(5), pt(6)],
            "allowed": 3,
            "per": 1,
        },
        point_marks={4: 0, 5: 0, 6: 0},
        reject=["breasts develop"],
    )
    assert check_reply(cell, json.dumps(payload)).rejected_answers == ["breasts develop"]


def test_the_precheck_checklist_asks_that_no_reject_or_ignore_string_is_creditable() -> None:
    checklist = " ".join(script()._CHECKLIST.split())
    assert "no reject / ignore string is a creditable answer" in checklist


# --- B2 (review of PR #483): a banded table is never credited one mark per row ------------------

BAND_ROWS = "evaporation\ncondensation\nfiltration"
BAND_TEXTS = ["evaporation", "condensation", "filtration"]
FOUR_ROWS = "river\nsea\nlake\npond"
FOUR_TEXTS = ["river", "sea", "lake", "pond"]


def band_cell(
    text: str, marks: int, *, guidance: str | None = None, reason: str = "unmarked_rows"
) -> Any:
    return cell_of(refusal(text, qid="2", marks=marks, reason=reason, guidance=guidance))


def per_row(texts: list[str], marks: int) -> dict[str, Any]:
    """The reply the old O3 line asks for: one 1-mark point per row, capped at the tariff."""
    points = [pt(n) for n in range(1, len(texts) + 1)]
    return reply("2", marks, texts, sm(*points, cap=marks))


def whole_table(text: str, marks: int) -> dict[str, Any]:
    """One point holding the table, worth the tariff: all or nothing."""
    return reply("2", marks, [text], pt(1), point_marks={1: marks})


def test_a_table_printed_with_all_three_correct_is_not_credited_one_mark_per_row() -> None:
    cell = band_cell(f"{BAND_ROWS}\nall three correct = 1 mark", 1)
    caught = rejects_with(cell, per_row(BAND_TEXTS, 1))
    assert caught.code == "reason_shape"
    assert "outnumber" in caught.detail


def test_the_same_band_in_the_guidance_column_is_read_the_same_way() -> None:
    cell = band_cell(BAND_ROWS, 1, guidance="all three correct = 1 mark", reason="table_cells")
    assert rejects_with(cell, per_row(BAND_TEXTS, 1)).code == "reason_shape"


def test_a_banded_table_kept_as_one_point_worth_the_tariff_is_accepted() -> None:
    cell = band_cell(f"{BAND_ROWS}\nall three correct = 1 mark", 1)
    question = check_reply(cell, json.dumps(whole_table("evaporation condensation filtration", 1)))
    assert [p.marks for p in question.answer_points] == [1]


def test_four_correct_two_marks_and_two_or_three_correct_one_mark_is_not_per_row() -> None:
    # Fix round 3 (Y1): this pin used to expect the whole table kept as ONE 2-mark point. That
    # point scores 0 for a student with 2 or 3 rows right, where the scheme gives 1: a graded band
    # cannot be said in the rule grammar, so neither read is allowed and the leaf is refused.
    band = "4 correct = 2 marks; 2 or 3 correct = 1 mark"
    cell = band_cell(FOUR_ROWS, 2, guidance=band, reason="table_cells")
    assert rejects_with(cell, per_row(FOUR_TEXTS, 2)).code == "reason_shape"
    caught = rejects_with(cell, whole_table("river sea lake pond", 2))
    assert caught.code == "reason_shape"
    assert "graded band" in caught.detail


def test_unmarked_rows_whose_points_outnumber_the_tariff_are_refused() -> None:
    cell = band_cell(FOUR_ROWS, 3)
    assert rejects_with(cell, per_row(FOUR_TEXTS, 3)).code == "reason_shape"


def test_unmarked_rows_equal_to_the_tariff_are_still_one_mark_per_row() -> None:
    cell = band_cell(BAND_ROWS, 3)
    question = check_reply(cell, json.dumps(per_row(BAND_TEXTS, 3)))
    assert [p.marks for p in question.answer_points] == [1, 1, 1]


def test_one_mark_each_for_any_n_of_a_list_is_a_pick_n_list_not_an_unmarked_table() -> None:
    texts = ["plastics", "sewage", "microbes"]
    cell = band_cell("1 mark each for any two of:\n" + "\n".join(texts), 2)
    question = check_reply(cell, json.dumps(per_row(texts, 2)))
    assert [p.marks for p in question.answer_points] == [1, 1, 1]
    other = band_cell("1 mark each for any three of:\n" + "\n".join(texts), 2)
    assert rejects_with(other, per_row(texts, 2)).code == "reason_shape"


def test_a_banded_sum_capped_below_its_own_point_count_is_refused() -> None:
    # Valid on its face (attainable 3 = tariff, three points for 3 marks), yet "b or c" scores once.
    cell = band_cell(BAND_ROWS, 3, guidance="all correct = 3 marks", reason="table_cells")
    payload = reply(
        "2",
        3,
        BAND_TEXTS,
        sm(pt(1), sm(pt(2), pt(3), cap=1), cap=3),
        point_marks={1: 2},
    )
    assert rejects_with(cell, payload).code == "reason_shape"


@pytest.mark.parametrize(
    "printed",
    [
        "all three correct = 1 mark",
        "all 3 correct = 1 mark",
        "all correct = 2 marks",
        "both correct = 1 mark",
        "4 correct = 2 marks; 2 or 3 correct = 1 mark",
        "2-3 correct = 1 mark",
        "3 correct 2 marks",
        "four correct: 3 marks",
        "1 mark for all three correct",
        "2 marks for 4 correct",
    ],
)
def test_the_band_phrases_cambridge_prints_are_recognised(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is not None


@pytest.mark.parametrize(
    "printed",
    [
        "any two correct answers from the list",
        "any two correct points - 1 mark each",
        "any 3 correct = 3 marks",
        "one correct answer = 1 mark",
        "correct answer for 1 mark",
        "3 correct answers from the following list = 3 marks",
        "the rate is correct",
    ],
)
def test_ordinary_any_n_and_single_answer_phrases_are_not_bands(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is None


def test_an_any_two_correct_list_keeps_its_capped_sum() -> None:
    text = (
        "any two correct points from:\nthe rate increases\nmore collisions\nhigher energy\n"
        "more ions"
    )
    cell = band_cell(text, 2, reason="local_max")
    texts = ["the rate increases", "more collisions", "higher energy", "more ions"]
    question = check_reply(cell, json.dumps(reply("2", 2, texts, sm(*map(pt, range(1, 5)), cap=2))))
    assert question.marks == 2


# --- X1 (recheck of PR #483): a printed band is held to ONE point worth the tariff ---------------

ELEMENTS = "sodium | red\npotassium | lilac\ncalcium | brick red"
ELEMENT_TEXTS = ["sodium | red", "potassium | lilac", "calcium | brick red"]


def test_a_band_read_as_two_one_mark_points_is_refused_though_fewer_than_the_rows() -> None:
    # "all three correct = 2 marks": two right rows score 0, so two 1-mark points over-credit.
    cell = band_cell(ELEMENTS, 2, guidance="all three correct = 2 marks", reason="other")
    payload = reply("2", 2, ELEMENT_TEXTS[:2], sm(pt(1), pt(2)))
    caught = rejects_with(cell, payload)
    assert caught.code == "reason_shape"
    assert "band" in caught.detail


def test_a_band_with_two_rows_merged_into_one_point_is_still_refused() -> None:
    # The merged point is printed (the rows fold into one line), but the calcium row alone scores.
    cell = band_cell(ELEMENTS, 2, guidance="all three correct = 2 marks", reason="other")
    merged = ["sodium | red potassium | lilac", ELEMENT_TEXTS[2]]
    caught = rejects_with(cell, reply("2", 2, merged, sm(pt(1), pt(2))))
    assert caught.code == "reason_shape"


def test_a_band_printed_in_the_rows_is_held_to_one_point_the_same_way() -> None:
    cell = band_cell(f"{ELEMENTS}\nall three correct = 2 marks", 2, reason="other")
    assert rejects_with(cell, reply("2", 2, ELEMENT_TEXTS[:2], sm(pt(1), pt(2)))).code == (
        "reason_shape"
    )


def test_a_band_kept_as_one_point_worth_the_tariff_passes_for_a_tariff_of_two() -> None:
    cell = band_cell(ELEMENTS, 2, guidance="all three correct = 2 marks", reason="other")
    whole = " ".join(ELEMENT_TEXTS)
    question = check_reply(cell, json.dumps(whole_table(whole, 2)))
    assert [p.marks for p in question.answer_points] == [2]


def test_a_band_point_worth_less_than_the_tariff_is_refused() -> None:
    cell = band_cell(ELEMENTS, 2, guidance="all three correct = 2 marks", reason="other")
    whole = " ".join(ELEMENT_TEXTS)
    payload = reply("2", 2, [whole, ELEMENT_TEXTS[0]], sm(pt(1), pt(2)), point_marks={1: 1, 2: 1})
    assert rejects_with(cell, payload).code == "reason_shape"


def test_unmarked_rows_with_more_rows_than_the_tariff_are_not_credited_per_row() -> None:
    # Four rows, a tariff of 2: two 1-mark points drop two rows, and any 2 of 4 would score.
    cell = band_cell(FOUR_ROWS, 2)
    caught = rejects_with(cell, reply("2", 2, FOUR_TEXTS[:2], sm(pt(1), pt(2))))
    assert caught.code == "reason_shape"
    assert "rows" in caught.detail


def test_unmarked_rows_with_more_rows_than_the_tariff_pass_as_one_point_worth_the_tariff() -> None:
    cell = band_cell(FOUR_ROWS, 2)
    question = check_reply(cell, json.dumps(whole_table("river sea lake pond", 2)))
    assert [p.marks for p in question.answer_points] == [2]


def test_unmarked_rows_count_only_the_rows_not_the_guidance_lines() -> None:
    cell = band_cell(BAND_ROWS, 3, guidance="IGNORE units\nA any order", reason="unmarked_rows")
    question = check_reply(cell, json.dumps(per_row(BAND_TEXTS, 3)))
    assert [p.marks for p in question.answer_points] == [1, 1, 1]


def test_unmarked_rows_equal_to_the_tariff_in_points_but_not_in_rows_are_refused() -> None:
    # Five printed rows, a tariff of 3 and three 1-mark points: two rows are left out.
    cell = band_cell("river\nsea\nlake\npond\nstream", 3)
    assert rejects_with(cell, per_row(["river", "sea", "lake"], 3)).code == "reason_shape"


# --- fix round 3 (Y1): a graded band cannot be read as one all-or-nothing point -----------------

GRADED_FOUR = "river\nsea\nlake\npond"
GRADED_BAND = "4 correct = 2 marks; 2 or 3 correct = 1 mark"


def test_a_graded_band_read_as_one_two_mark_point_is_refused() -> None:
    # Probe S1: a student with 2 or 3 rows right would score 0 where the scheme gives 1.
    cell = band_cell(GRADED_FOUR, 2, guidance=GRADED_BAND, reason="other")
    caught = rejects_with(cell, whole_table("river sea lake pond", 2))
    assert caught.code == "reason_shape"
    assert "graded band" in caught.detail


def test_a_graded_band_printed_in_the_rows_is_refused_the_same_way() -> None:
    cell = band_cell(f"{GRADED_FOUR}\n{GRADED_BAND}", 2, reason="other")
    caught = rejects_with(cell, whole_table("river sea lake pond", 2))
    assert caught.code == "reason_shape"
    assert "graded band" in caught.detail


def test_all_three_for_two_marks_and_two_for_one_mark_is_graded() -> None:
    # Probe S2: a count that is not "all" or "both" printed against a smaller mark.
    cell = band_cell(ELEMENTS, 2, guidance="all three for 2 marks; two for 1 mark", reason="other")
    caught = rejects_with(cell, whole_table(" ".join(ELEMENT_TEXTS), 2))
    assert caught.code == "reason_shape"
    assert "graded band" in caught.detail


def test_a_band_that_prints_fewer_marks_than_the_tariff_is_graded() -> None:
    # One band, one mark, a tariff of 2: the other mark is scored some other way.
    cell = band_cell(ELEMENTS, 2, guidance="all three correct = 1 mark", reason="other")
    caught = rejects_with(cell, whole_table(" ".join(ELEMENT_TEXTS), 2))
    assert caught.code == "reason_shape"
    assert "graded band" in caught.detail


def test_three_graded_levels_are_refused_whatever_the_reply_holds() -> None:
    band = "all four = 3 marks; three correct = 2 marks; two correct = 1 mark"
    cell = band_cell(GRADED_FOUR, 3, guidance=band, reason="other")
    assert rejects_with(cell, whole_table("river sea lake pond", 3)).code == "reason_shape"
    assert rejects_with(cell, per_row(FOUR_TEXTS[:3], 3)).code == "reason_shape"


def test_one_band_worth_the_tariff_is_still_one_point_worth_the_tariff() -> None:
    # Green control: nothing graded, the whole table is all or nothing.
    cell = band_cell(ELEMENTS, 2, guidance="all three correct = 2 marks", reason="other")
    question = check_reply(cell, json.dumps(whole_table(" ".join(ELEMENT_TEXTS), 2)))
    assert [p.marks for p in question.answer_points] == [2]


def test_the_same_band_printed_twice_is_not_a_graded_band() -> None:
    # Green control: the rows and the guidance both print "all three correct = 2 marks".
    cell = band_cell(
        f"{ELEMENTS}\nall three correct = 2 marks",
        2,
        guidance="all three correct = 2 marks",
        reason="other",
    )
    question = check_reply(cell, json.dumps(whole_table(" ".join(ELEMENT_TEXTS), 2)))
    assert [p.marks for p in question.answer_points] == [2]


def test_the_precheck_checklist_asks_that_a_printed_band_is_one_point_worth_the_tariff() -> None:
    checklist = " ".join(script()._CHECKLIST.split())
    assert (
        "a printed all-or-nothing band is one point worth the tariff; a graded band "
        "(N correct = 2, M correct = 1) is refused"
    ) in checklist
    assert "not one point per row" not in checklist


@pytest.mark.parametrize(
    "printed",
    [
        "all correct (1)",
        "3 correct scores 2",
        "all three needed for the mark",
        "award 1 mark if all are correct",
        "all three for 2 marks; two for 1 mark",
        "all three are correct = 2 marks",
    ],
)
def test_more_band_phrasings_are_recognised(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is not None


@pytest.mark.parametrize(
    "printed",
    ["one mark per row", "one mark for each correct row", "all rows are listed", "1 mark each"],
)
def test_per_row_phrasings_are_not_bands(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is None


# --- fix round 3 (S-g): more ways to print a band -------------------------------------------------


@pytest.mark.parametrize(
    "printed",
    [
        "both = 2 marks",
        "all = 3 marks",
        "all three = 2",
        "2 marks only if both correct",
        "both answers needed for 2 marks",
        "both needed (2)",
        "all 3 rows correct = 1 mark",
        "all three answers correct for 2 marks",
        "all four for the mark",
        "2 correct \u2192 1 mark",
        "2 correct -> 1 mark",
        "all must be correct for 1 mark",
        "both must be correct = 2 marks",
        "both for the mark",
        "all correct for the mark",
        "all 4 boxes correct = 2 marks",
        "both responses correct (1)",
        "all three lines correct for 1 mark",
        "both parts correct = 1",
        "all items right = 1 mark",
    ],
)
def test_band_phrasings_the_third_review_found_are_recognised(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is not None


@pytest.mark.parametrize(
    "printed",
    [
        "one mark per row",
        "one mark for each correct row",
        "1 mark each",
        "any two correct answers",
        "any 2 answers correct = 1 mark",
        "answer correct to 3 s.f. = 1",
        "allow 2 correct significant figures",
        "NOTE each correct answer = 1 mark",
        "NOTE if both formula and name given both must be correct",
        "1 mark only if both formula and name are given",
        "both right and left (1 mark)",
        "all recorded in the correct column",
        "the correct data marks",
    ],
)
def test_ordinary_marking_notes_are_still_not_bands(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is None


def test_a_missed_band_wording_is_caught_whatever_the_reason() -> None:
    # Probe S4: "all 3 rows correct = 1 mark", reason other, read as three 1-mark points under a
    # sum capped at 1: one right row would score where the band gives nothing.
    cell = band_cell(ELEMENTS, 1, guidance="all 3 rows correct = 1 mark", reason="other")
    payload = reply("2", 1, ELEMENT_TEXTS, sm(pt(1), pt(2), pt(3), cap=1))
    caught = rejects_with(cell, payload)
    assert caught.code == "reason_shape"
    assert "band" in caught.detail


def test_a_band_with_an_arrow_is_held_to_one_point_worth_the_tariff() -> None:
    cell = band_cell(ELEMENTS, 2, guidance="all three correct \u2192 2 marks", reason="other")
    assert rejects_with(cell, reply("2", 2, ELEMENT_TEXTS[:2], sm(pt(1), pt(2)))).code == (
        "reason_shape"
    )
    question = check_reply(cell, json.dumps(whole_table(" ".join(ELEMENT_TEXTS), 2)))
    assert [p.marks for p in question.answer_points] == [2]


# --- recheck round 2 (S-a, S-b, S-c, S-d): the reject and ignore lists ---------------------------

# A ";" ends the reach of a marker (fix round 3, S-h), so the marker and the credited wording it
# would otherwise spill over onto are joined by a comma here.
SPILL_ROWS = (
    "not temperature, volume of gas produced.\n"
    "the reaction is faster / rate increases ;\nmore collisions per second ;"
)


def rows_cell(text: str, guidance: str | None = None) -> Any:
    return cell_of(refusal(text, qid="3", marks=3, reason="other", guidance=guidance))


def rows_reply(**extra: Any) -> dict[str, Any]:
    return reply("3", 3, PLAIN_POINTS, sm(pt(1), pt(2), pt(3)), **extra)


def test_a_full_stop_on_a_reject_string_does_not_hide_a_credited_answer() -> None:
    # Read the printed "volume of gas produced." with its stop: "gas produced." is still credited.
    caught = rejects_with(rows_cell(SPILL_ROWS), rows_reply(reject=["gas produced."]))
    assert caught.code == "text_not_in_source"
    assert "credited" in caught.detail


def test_edge_punctuation_on_either_side_does_not_hide_a_credited_answer() -> None:
    rows = "not temperature, (volume of gas produced)\nthe reaction is faster ;\nmore ;"
    cell = rows_cell(rows)
    payload = reply(
        "3",
        3,
        ["volume of gas produced", "the reaction is faster", "more"],
        sm(pt(1), pt(2), pt(3)),
        reject=["(gas produced)"],
    )
    caught = rejects_with(cell, payload)
    assert caught.code == "text_not_in_source"
    assert "credited" in caught.detail


def test_a_guidance_a_line_cannot_be_listed_as_a_reject() -> None:
    guidance = "R volume\nA gas volume produced.\nA rate goes up\nIGNORE units"
    cell = rows_cell(PLAIN_TEXT, guidance)
    caught = rejects_with(cell, rows_reply(reject=["rate goes up"]))
    assert caught.code == "text_not_in_source"
    assert "reject" in caught.detail
    assert rejects_with(cell, rows_reply(ignore=["gas volume produced"])).code == (
        "text_not_in_source"
    )


def test_the_r_line_of_the_guidance_can_still_be_listed() -> None:
    cell = rows_cell(PLAIN_TEXT, "R decreases\nA rate goes up\nIGNORE units")
    question = check_reply(cell, json.dumps(rows_reply(reject=["decreases"], ignore=["units"])))
    assert question.rejected_answers == ["decreases"]
    assert question.ignored_answers == ["units"]


def test_an_r_on_one_line_does_not_cover_the_text_at_the_start_of_the_next_line() -> None:
    rows = (
        "volume of gas produced ;\nthe reaction is faster / rate increases ; R decreases\n"
        "the magnet attracts iron\nmore collisions per second ;"
    )
    cell = rows_cell(rows)
    assert rejects_with(cell, rows_reply(reject=["the magnet attracts iron"])).code == (
        "text_not_in_source"
    )
    assert check_reply(cell, json.dumps(rows_reply(reject=["decreases"]))).rejected_answers == [
        "decreases"
    ]


def test_text_after_an_a_on_the_same_line_is_not_a_reject_string() -> None:
    rows = (
        "volume of gas produced ;\nthe reaction is faster / rate increases ; R decreases A quickly"
        "\nmore collisions per second ;"
    )
    cell = rows_cell(rows)
    assert rejects_with(cell, rows_reply(reject=["quickly"])).code == "text_not_in_source"
    assert check_reply(cell, json.dumps(rows_reply(reject=["decreases"]))).rejected_answers == [
        "decreases"
    ]


def test_a_lower_case_a_is_a_word_not_an_allow_token() -> None:
    rows = PLAIN_TEXT + " R a decrease"
    question = check_reply(rows_cell(rows), json.dumps(rows_reply(reject=["decrease"])))
    assert question.rejected_answers == ["decrease"]


def test_the_i_of_a_roman_numeral_is_not_an_ignore_marker() -> None:
    rows = "(i) sweating the body cools ;\n(ii) shivering ;\nvasodilation ;"
    payload = reply(
        "3",
        3,
        ["sweating", "shivering", "vasodilation"],
        sm(pt(1), pt(2), pt(3)),
        ignore=["the body cools"],
    )
    assert rejects_with(rows_cell(rows), payload).code == "text_not_in_source"
    marked = rows.replace("(i) sweating", "(i) sweating I")
    assert check_reply(rows_cell(marked), json.dumps(payload)).ignored_answers == ["the body cools"]


def test_an_r_line_printed_in_the_rows_is_accepted_while_a_guidance_column_exists() -> None:
    rows = PLAIN_TEXT + " R mass"
    question = check_reply(
        rows_cell(rows, "IGNORE units"), json.dumps(rows_reply(reject=["mass"], ignore=["units"]))
    )
    assert question.rejected_answers == ["mass"]


def test_a_credited_row_is_still_no_reject_string_with_a_guidance_column() -> None:
    cell = rows_cell(PLAIN_TEXT + " R mass", "IGNORE units")
    assert rejects_with(cell, rows_reply(reject=["volume of gas produced"])).code == (
        "text_not_in_source"
    )


# --- fix round 3 (S-h): a marker never reaches a credited alternative on its own line ------------


def single_cell(text: str) -> Any:
    return cell_of(refusal(text, qid="3", marks=1, reason="other"))


def single_reply(point: str, **extra: Any) -> dict[str, Any]:
    return reply("3", 1, [point], sm(pt(1)), **extra)


def test_a_marker_inside_a_bracket_does_not_reach_the_alternative_after_it() -> None:
    cell = single_cell("temperature (not heat) / thermal energy ;")
    caught = rejects_with(cell, single_reply("temperature", reject=["thermal energy"]))
    assert caught.code == "text_not_in_source"
    assert "does not follow" in caught.detail
    # the string inside the bracket is the legitimate reject
    question = check_reply(cell, json.dumps(single_reply("temperature", reject=["heat"])))
    assert question.rejected_answers == ["heat"]


def test_a_semicolon_ends_the_reach_of_a_marker() -> None:
    cell = rows_cell(PLAIN_TEXT, "R heat ; thermal energy")
    assert rejects_with(cell, rows_reply(reject=["thermal energy"])).code == "text_not_in_source"
    assert check_reply(cell, json.dumps(rows_reply(reject=["heat"]))).rejected_answers == ["heat"]


def test_a_credit_or_award_line_after_a_reject_is_not_a_reject_string() -> None:
    for guidance in (
        "do not credit heat ; credit thermal energy",
        "R heat ; award thermal energy",
        "R heat credit thermal energy",
        "R heat awarded thermal energy",
    ):
        caught = rejects_with(
            rows_cell(PLAIN_TEXT, guidance), rows_reply(reject=["thermal energy"])
        )
        assert caught.code == "text_not_in_source", guidance
        assert "does not follow" in caught.detail, guidance


@pytest.mark.parametrize(
    ("guidance", "listed"),
    [
        ("do not credit heat", "heat"),
        ("do not credit heat ; credit thermal energy", "heat"),
        ("R heat / warmth", "warmth"),
        ("R volumes", "volumes"),
        ("do not allow steam", "steam"),
    ],
)
def test_a_negated_credit_word_or_a_slash_list_still_lists_the_reject(
    guidance: str, listed: str
) -> None:
    question = check_reply(rows_cell(PLAIN_TEXT, guidance), json.dumps(rows_reply(reject=[listed])))
    assert question.rejected_answers == [listed]


def test_the_a_of_vitamin_a_is_not_an_allow_token() -> None:
    cell = rows_cell(PLAIN_TEXT, "R vitamin A deficiency")
    question = check_reply(cell, json.dumps(rows_reply(reject=["vitamin A deficiency"])))
    assert question.rejected_answers == ["vitamin A deficiency"]
    # a real allow token still ends the reach
    cell = rows_cell(PLAIN_TEXT, "R heat A thermal energy")
    assert rejects_with(cell, rows_reply(reject=["thermal energy"])).code == "text_not_in_source"


@pytest.mark.parametrize(
    ("guidance", "label", "marker_word"),
    [
        ("do not credit heat", "reject", "not"),
        ("R heat", "reject", "R"),
        ("R heat", "reject", "r."),
        ("IGNORE units", "ignore", "I"),
        ("IGNORE units", "ignore", "ignore"),
        ("do not credit heat", "reject", "do not"),
    ],
)
def test_a_string_that_is_only_a_marker_word_is_no_reject_or_ignore_string(
    guidance: str, label: str, marker_word: str
) -> None:
    cell = rows_cell(PLAIN_TEXT, guidance)
    caught = rejects_with(cell, rows_reply(**{label: [marker_word]}))
    assert caught.code == "text_not_in_source"
    assert "does not follow" in caught.detail


def test_a_string_that_starts_with_a_marker_and_says_more_is_still_listed() -> None:
    question = check_reply(
        rows_cell(PLAIN_TEXT, "not heat"), json.dumps(rows_reply(reject=["not heat"]))
    )
    assert question.rejected_answers == ["not heat"]


def two_repeats(cell: Any, first: dict[str, Any], second: dict[str, Any]) -> Any:
    from lemely.io.ai_read import agree, outcome_from_reply

    outcomes = [
        outcome_from_reply(cell, json.dumps(first), repeat=1),
        outcome_from_reply(cell, json.dumps(second), repeat=2),
    ]
    return agree(cell, outcomes), outcomes


def test_the_shipped_lists_are_what_both_repeats_listed() -> None:
    cell = plain_cell("R falls\nreject decreases\nIGNORE units\nIGNORE one milkier")
    first = plain_reply(reject=["falls", "decreases"], ignore=["units", "one milkier"])
    second = plain_reply(reject=["decreases", "falls"], ignore=["units"])
    verdict, outcomes = two_repeats(cell, first, second)
    assert verdict.status == "accepted"
    assert verdict.question.rejected_answers == ["falls", "decreases"]
    assert verdict.question.ignored_answers == ["units"]
    # the repeat's own question is left as it was read
    assert outcomes[0].question.ignored_answers == ["units", "one milkier"]


def test_a_list_only_one_repeat_made_is_dropped_and_the_signatures_still_agree() -> None:
    cell = plain_cell("R decreases")
    verdict, _ = two_repeats(cell, plain_reply(reject=["decreases"]), plain_reply())
    assert verdict.status == "accepted"
    assert verdict.question.rejected_answers == []
    assert verdict.question.ignored_answers == []


def test_the_lists_are_matched_folded_and_keep_the_first_repeats_wording() -> None:
    cell = plain_cell("R decreases")
    first = plain_reply(reject=["decreases"])
    second = plain_reply(reject=["  Decreases."])
    verdict, _ = two_repeats(cell, first, second)
    assert verdict.question.rejected_answers == ["decreases"]


def test_a_single_repeat_ships_its_own_lists() -> None:
    from lemely.io.ai_read import agree, outcome_from_reply

    cell = plain_cell("R decreases")
    outcome = outcome_from_reply(cell, json.dumps(plain_reply(reject=["decreases"])))
    verdict = agree(cell, [outcome])
    assert verdict.question.rejected_answers == ["decreases"]


def test_the_score_counts_the_reads_refused_over_a_reject_or_ignore_string() -> None:
    rows = [
        {"stem": "0610_s24_41", "status": "rejected", "reason": "text_not_in_source",
         "detail": "reject: rate goes up does not follow an R / I / not on its line"},
        {"stem": "0610_s24_42", "status": "rejected", "reason": "text_not_in_source",
         "detail": "ignore: volume is a credited answer"},
        {"stem": "0610_s24_42", "status": "rejected", "reason": "text_not_in_source",
         "detail": "reject: volume is a credited answer"},
        {"stem": "5070_s24_41", "status": "rejected", "reason": "text_not_in_source",
         "detail": "point p2: the rate"},  # a point text, not a list string
        {"stem": "5070_s24_41", "status": "rejected", "reason": "reason_shape", "detail": "x"},
        {"stem": "5070_s24_42", "status": "accepted", "reason": None, "detail": ""},
    ]  # fmt: skip
    rows.append(
        {"stem": "0610_s24_43", "status": "rejected", "reason": "text_not_in_source",
         "detail": "reject: each additional tick states a mark rule, not an answer the cell "
                   "does not credit"},
    )  # fmt: skip
    assert script().list_refusals(rows) == {
        "0610": {"not_after_marker": 1, "credited_answer": 2, "mark_rule": 1},
        "5070": {"not_after_marker": 0, "credited_answer": 0, "mark_rule": 0},
    }


def test_the_score_counts_the_reads_refused_over_a_band() -> None:
    rows = [
        {"stem": "0610_s24_41", "status": "rejected", "reason": "reason_shape",
         "detail": "a graded band cannot be read: 2 bands are printed (x; y). One point"},
        {"stem": "0610_s24_41", "status": "rejected", "reason": "reason_shape",
         "detail": "a graded band cannot be read: 2 bands are printed (x; y). One point"},
        {"stem": "0610_s24_42", "status": "rejected", "reason": "reason_shape",
         "detail": "a printed band is one point worth the tariff 2, not 2 point(s) worth marks"},
        {"stem": "5070_s24_41", "status": "rejected", "reason": "reason_shape",
         "detail": "4 points worth marks outnumber the tariff 2 of a table of 4 rows with no "
                   "marker per row or a printed band: keep it one point worth the tariff"},
        {"stem": "5070_s24_41", "status": "rejected", "reason": "reason_shape",
         "detail": "2 point(s) worth marks for 4 printed rows and a tariff of 2 with no marker"},
        {"stem": "5070_s24_42", "status": "rejected", "reason": "trigger_2", "detail": "x"},
        {"stem": "5070_s24_42", "status": "accepted", "reason": None, "detail": ""},
    ]  # fmt: skip
    assert script().band_refusals(rows) == {
        "0610": {"graded": 2, "printed_band": 1, "unmarked_rows": 0},
        "5070": {"graded": 0, "printed_band": 0, "unmarked_rows": 2},
    }


def test_score_run_writes_both_refusal_tallies_for_each_subject(tmp_path: Any) -> None:
    run = tmp_path / "run"
    run.mkdir()
    stem = "0610_s21_ms_41"
    cells = [
        {"stem": stem, "status": "rejected", "reason": "reason_shape", "seconds": 1.0, "usd": 0.001,
         "detail": "a graded band cannot be read: x"},
        {"stem": stem, "status": "rejected", "reason": "text_not_in_source", "seconds": 2.0,
         "usd": 0.001, "detail": "reject: only once states a mark rule, not an answer"},
    ]  # fmt: skip
    (run / "cells.jsonl").write_text("".join(json.dumps(row) + "\n" for row in cells))
    keys = tmp_path / "keys-root"
    (keys / "keys").mkdir(parents=True)
    key = {
        "stem": stem,
        "subject": "0610",
        "leaves": {"1": {"tariff": 1, "structure": {"kind": "flat"}}},
    }
    (keys / "keys" / f"{stem}.json").write_text(json.dumps(key))
    result = script().score_run(run, keys, subjects=("0610",))
    summary = result["0610"]
    assert summary["list_refusals"] == {
        "not_after_marker": 0,
        "credited_answer": 0,
        "mark_rule": 1,
    }
    assert summary["band_refusals"] == {"graded": 1, "printed_band": 0, "unmarked_rows": 0}
    assert json.loads((run / "score.json").read_text())["0610"]["band_refusals"]["graded"] == 1


# --- C5.3: a tick table with "R each additional tick" is a penalty node -------------------------


def test_the_tick_table_with_a_penalty_passes_the_checker() -> None:
    cell = cell_of(
        refusal(TICK_TEXT, qid="3c_ii", marks=3, reason="other", guidance="R each additional tick")
    )
    texts = [*TICK_POINTS, "breasts develop", "menstruation begins", "pelvis widens"]
    payload = reply(
        "3c_ii",
        3,
        texts,
        {
            "kind": "penalty",
            "base": sm(pt(1), pt(2), pt(3)),
            "extras": [pt(4), pt(5), pt(6)],
            "allowed": 3,
            "per": 1,
        },
        point_marks={4: 0, 5: 0, 6: 0},
    )
    question = check_reply(cell, json.dumps(payload))
    # the rule is the penalty node and the printed guidance: it is not also a reject string
    assert question.notes == "R each additional tick"
    assert question.rejected_answers == []


def test_a_penalty_rule_listed_as_a_reject_string_is_refused() -> None:
    # Fix round 3 (S-i): the marker is told not to credit a reject form, so "each additional tick"
    # in "reject" would stop an extra tick from ever being awarded: the penalty would never apply.
    cell = cell_of(
        refusal(TICK_TEXT, qid="3c_ii", marks=3, reason="other", guidance="R each additional tick")
    )
    texts = [*TICK_POINTS, "breasts develop", "menstruation begins", "pelvis widens"]
    penalty = {
        "kind": "penalty",
        "base": sm(pt(1), pt(2), pt(3)),
        "extras": [pt(4), pt(5), pt(6)],
        "allowed": 3,
        "per": 1,
    }
    payload = reply(
        "3c_ii", 3, texts, penalty, point_marks={4: 0, 5: 0, 6: 0}, reject=["each additional tick"]
    )
    caught = rejects_with(cell, payload)
    assert caught.code == "text_not_in_source"
    assert "mark rule" in caught.detail


@pytest.mark.parametrize(
    "rule",
    [
        "each additional tick",
        "any additional answer",
        "every extra tick",
        "per extra answer",
        "not in combination with MP3",
        "only once",
        "max 2",
        "maximum of 3",
        "max. two",
    ],
)
def test_a_mark_rule_is_no_reject_or_ignore_string(rule: str) -> None:
    for label, marker in (("reject", "R"), ("ignore", "IGNORE")):
        cell = rows_cell(PLAIN_TEXT, f"{marker} {rule}")
        caught = rejects_with(cell, rows_reply(**{label: [rule]}))
        assert caught.code == "text_not_in_source", (label, rule)
        assert "mark rule" in caught.detail, (label, rule)


@pytest.mark.parametrize("answer", ["maximum temperature", "an extra layer", "each tick", "once"])
def test_a_reject_string_that_only_sounds_like_a_mark_rule_is_listed(answer: str) -> None:
    question = check_reply(
        rows_cell(PLAIN_TEXT, f"R {answer}"), json.dumps(rows_reply(reject=[answer]))
    )
    assert question.rejected_answers == [answer]


# --- the prompt: ai-read-3 stays frozen, ai-read-4 is its own version ----------------------------

#: The sha256 of the system text of ``ai-read-3`` as measured (L6, L8). It must never change.
AI_READ_3_SHA256 = "3a6096f8497f2cef817edb5ac6949acd774435b1fc84300fa205676c63e48711"


def prompts() -> Any:
    from lemely.io.prompts import ai_read as prompt

    return prompt


def v4_system() -> str:
    return str(prompts().AI_READ_SYSTEM_V4)


def test_ai_read_3_is_the_frozen_text_that_was_measured() -> None:
    import hashlib

    prompt = prompts()
    assert hashlib.sha256(prompt.AI_READ_SYSTEM_V3.encode()).hexdigest() == AI_READ_3_SHA256
    assert prompt.prompt_sha256("ai-read-3") == AI_READ_3_SHA256


#: The sha256 of the system text of ``ai-read-4``. Until the first paid run reads with it this pin
#: moves with the text; from then on the text never changes (a change is ``ai-read-5``).
AI_READ_4_SHA256 = "b8201ffeed1acf8b0a132cb7bb5ad2839f6d8e70a7fbbcf3d718401082af37e8"


def test_ai_read_4_text_is_pinned() -> None:
    import hashlib

    assert hashlib.sha256(v4_system().encode()).hexdigest() == AI_READ_4_SHA256
    assert prompts().prompt_sha256("ai-read-4") == AI_READ_4_SHA256


def test_ai_read_4_is_its_own_version_with_its_own_sha() -> None:
    # ai-read-5 is the default since the holdout check (test_ai_read_v5.py); 4 stays reachable.
    prompt = prompts()
    assert prompt.AI_READ_SYSTEMS["ai-read-4"] == prompt.AI_READ_SYSTEM_V4
    assert prompt.prompt_sha256("ai-read-4") != AI_READ_3_SHA256


def test_an_unknown_prompt_version_has_no_sha() -> None:
    with pytest.raises(KeyError):
        prompts().prompt_sha256("ai-read-9")


def test_a_request_can_name_ai_read_4_and_the_frozen_ai_read_3() -> None:
    from lemely.io.ai_read import build_request

    prompt = prompts()
    assert (
        build_request(plain_cell(), prompt_version="ai-read-4").system == prompt.AI_READ_SYSTEM_V4
    )
    frozen = build_request(plain_cell(), prompt_version="ai-read-3")
    assert frozen.system == prompt.AI_READ_SYSTEM_V3


def test_ai_read_4_asks_for_the_reject_and_ignore_fields() -> None:
    system = v4_system()
    assert '"reject":[],"ignore":[]' in system
    assert "reject" in system.split("GUIDANCE", 1)[1].split("RULE GRAMMAR", 1)[0]
    assert '"ignore"' in system


def test_ai_read_4_keeps_table_labels_instead_of_bare_values() -> None:
    system = v4_system()
    assert "Never describe, label or summarise them" not in system
    assert "<row label>: <value>" in system
    assert "Never describe, label or summarise them" in prompts().AI_READ_SYSTEM_V3


def test_ai_read_4_maps_each_additional_to_a_penalty_and_combination_to_best() -> None:
    mapping = v4_system().split("PRINTED PHRASE -> NODE", 1)[1].split("REPLY", 1)[0]
    flat = " ".join(mapping.split())
    assert '"R each additional' in flat
    assert "penalty" in flat.split('"R each additional', 1)[1].split(" - ")[0]
    for phrase in ("not in combination", "only once"):
        assert phrase in flat
        assert "best" in flat.split(phrase, 1)[1][:400]


def test_ai_read_4_reads_marks_printed_once_for_several_rows_as_one_mark_per_row() -> None:
    flat = " ".join(v4_system().split())
    assert "one 1-mark point per row" in flat
    assert "one 1-mark point per row" not in " ".join(prompts().AI_READ_SYSTEM_V3.split())


def test_ai_read_4_limits_one_mark_per_row_to_rows_as_many_as_the_tariff_and_no_band() -> None:
    flat = " ".join(v4_system().split())
    line = flat.split("Marks printed once for several rows", 1)[1].split(" - A heading", 1)[0]
    assert "as many as the tariff" in line
    assert 'prints no "N correct" or "all correct" band' in line


def test_ai_read_4_keeps_a_banded_table_as_one_point_worth_the_tariff() -> None:
    flat = " ".join(v4_system().split())
    line = flat.split("Marks printed once for several rows", 1)[1].split(" - A heading", 1)[0]
    assert "all three correct = 1 mark" in line
    assert "4 correct = 2 marks; 2 or 3 correct = 1 mark" in line
    assert "ONE point worth the tariff (all or nothing)" in line


def test_ai_read_4_says_a_heading_cap_covers_the_lines_under_it() -> None:
    flat = " ".join(v4_system().split())
    assert "up to the next heading" in flat


def test_every_v4_example_passes_the_checker_it_teaches() -> None:
    prompt = prompts()
    assert len(prompt.AI_READ_EXAMPLES_V4) > len(prompt.AI_READ_EXAMPLES)
    for example in prompt.AI_READ_EXAMPLES_V4:
        cell = cell_of(
            refusal(
                example.text,
                qid=example.question_id,
                marks=example.marks,
                reason=example.reason,
                guidance=example.guidance,
            )
        )
        question = check_reply(cell, json.dumps(example.reply))
        assert question.marks == example.marks
        assert question.notes == example.guidance


def test_every_v4_example_reply_names_reject_and_ignore() -> None:
    for example in prompts().AI_READ_EXAMPLES_V4:
        assert isinstance(example.reply["reject"], list)
        assert isinstance(example.reply["ignore"], list)


def test_the_v4_examples_cover_a_labelled_table_a_penalty_a_combination_and_a_heading_cap() -> None:
    reasons = {e.reason for e in prompts().AI_READ_EXAMPLES_V4}
    assert {"table_cells", "guidance_rule"} <= reasons
    kinds = {
        node["kind"]
        for e in prompts().AI_READ_EXAMPLES_V4
        for node in _nodes(e.reply["rule"]["root"])
    }
    assert {"penalty", "best", "sum", "cover"} <= kinds


def _nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    found = [node]
    for child in node.get("children", []):
        found.extend(_nodes(child))
    if "base" in node:
        found.extend(_nodes(node["base"]))
    return found


def test_no_v4_example_comes_from_the_measured_split() -> None:
    leaked = prompts().AiReadExample(
        stem="5070_s24_ms_41", question_id="4", marks=1, reason="other", text="x", reply={}
    )
    prompt = prompts()
    original = prompt.AI_READ_EXAMPLES_V4
    try:
        prompt.AI_READ_EXAMPLES_V4 = (*original, leaked)
        assert prompt.example_stems_in_split({"5070_s24_ms_41"}) == ["5070_s24_ms_41"]
    finally:
        prompt.AI_READ_EXAMPLES_V4 = original
    assert all(e.stem is None for e in original)


def test_every_refusal_reason_has_plain_words_and_the_new_codes_are_named() -> None:
    from lemely.io.det.refusals import REFUSAL_REASONS

    plain = prompts().REASON_PLAIN
    assert set(REFUSAL_REASONS) <= set(plain)
    new_codes = ("table_cells", "guidance_rule", "unmarked_rows", "label_slide")
    assert set(new_codes) <= set(plain)
    for code in new_codes:
        assert plain[code] != plain["other"]


def test_a_label_slide_refusal_is_asked_about_in_plain_words_and_its_shape_is_not_checked() -> None:
    # Lane B's parser (PR #485) refuses a leaf whose boundaries slid with this reason.
    from lemely.io.ai_read import build_request

    cell = cell_of(refusal(PLAIN_TEXT, qid="3", marks=3, reason="label_slide"))
    user = build_request(cell).user
    assert "a heading, a subscript or a denominator was printed in the next point" in user
    assert "the marks and points do not line up in a way it can prove" not in user
    question = check_reply(cell, json.dumps(plain_reply()))
    assert question.marks == 3


def test_the_v4_request_names_the_guidance_column_apart_from_the_rows() -> None:
    from lemely.io.ai_read import build_request

    user = build_request(plain_cell("R each additional tick")).user
    assert "Its rows as extracted: <<<" + PLAIN_TEXT + ">>>" in user
    assert "Its guidance column as extracted: <<<R each additional tick>>>" in user
    assert "guidance column" not in build_request(plain_cell(None)).user


def test_the_frozen_request_keeps_the_guidance_inside_the_rows() -> None:
    from lemely.io.ai_read import build_request

    user = build_request(plain_cell("R each additional tick"), prompt_version="ai-read-3").user
    assert "<<<" + PLAIN_TEXT + "\nR each additional tick>>>" in user
    assert "guidance column" not in user


# --- the splice keeps the notes ------------------------------------------------------------------


def test_a_spliced_leaf_keeps_its_notes_and_lists() -> None:
    from lemely.core.loose_schemas import MarkScheme
    from lemely.io.ai_read import agree, read_cell, splice
    from tests.test_ai_read import _flat, _metadata, _Settings  # noqa: F401  (shared builders)

    refused = refusal(PLAIN_TEXT, qid="3", marks=3, reason="other", guidance=GUIDANCE)
    cell = cell_of(refused)
    payload = plain_reply(reject=["decreases"])
    from tests.test_ai_read import FakeClient

    verdict = agree(cell, [read_cell(FakeClient([payload]), cell)])
    result = splice("5070_s24_41", _metadata(4), [_flat("1")], [refused], {"3": verdict})
    assert isinstance(result, MarkScheme)
    leaf = result.get_question_by_id("3")
    assert leaf is not None
    assert leaf.notes == GUIDANCE
    assert leaf.rejected_answers == ["decreases"]


# --- outcome_from_reply: a reply already received is checked again, no call ----------------------


def test_a_saved_reply_is_checked_again_without_a_call() -> None:
    from lemely.io.ai_read import ACCEPTED, REJECTED, outcome_from_reply

    cell = plain_cell()
    good = outcome_from_reply(
        cell, json.dumps(plain_reply()), repeat=2, calls=1, usd=0.002, seconds=3.5
    )
    assert good.status == ACCEPTED
    assert (good.repeat, good.calls, good.usd, good.seconds) == (2, 1, 0.002, 3.5)
    assert good.question is not None
    assert good.question.notes == GUIDANCE
    assert good.signature is not None
    bad = outcome_from_reply(cell, json.dumps(plain_reply(reject=["magnets"])), repeat=1)
    assert bad.status == REJECTED
    assert bad.reason == "text_not_in_source"
    assert bad.reply_text is not None
    assert bad.calls == 0


# --- run_ai_read.py: lane, lane cap, live confirmation ------------------------------------------


def script() -> Any:
    from tests.test_ai_read import _load_script

    return _load_script()


def write_ledger(path: Any, rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def test_lane_committed_is_settled_spend_plus_open_reservations_of_that_lane(tmp_path: Any) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(
        ledger,
        [
            {"lane": "l8", "kind": "reserve", "usd": 0.05, "id": "a"},
            {"lane": "l8", "kind": "settle", "usd": 0.0012, "reserved": 0.05, "id": "a"},
            {"lane": "l8", "kind": "reserve", "usd": 0.04, "id": "b"},
            {"lane": "l6", "kind": "reserve", "usd": 9.0, "id": "c"},
            {"lane": "l6", "kind": "settle", "usd": 8.0, "reserved": 9.0, "id": "c"},
        ],
    )
    used, still_open = script().lane_committed(ledger, "l8")
    assert used == pytest.approx(0.0412)
    assert still_open == 1
    assert script().lane_committed(ledger, "l9") == (0.0, 0)
    assert script().lane_committed(tmp_path / "none.jsonl", "l8") == (0.0, 0)


def test_lane_budget_lowers_the_ask_to_what_is_left_of_the_cap(tmp_path: Any) -> None:
    from lemely.io.ai_read import AiReadStopped

    ledger = tmp_path / "ledger.jsonl"
    write_ledger(
        ledger,
        [
            {"lane": "l8", "kind": "reserve", "usd": 0.5, "id": "a"},
            {"lane": "l8", "kind": "settle", "usd": 5.5, "reserved": 0.5, "id": "a"},
        ],
    )
    assert script().lane_budget(ledger, "l8", cap=6.0, asked=2.0) == pytest.approx(0.5)
    assert script().lane_budget(ledger, "l8", cap=8.0, asked=2.0) == pytest.approx(2.0)
    with pytest.raises(AiReadStopped, match="cap"):
        script().lane_budget(ledger, "l8", cap=5.5, asked=1.0)


def test_lane_budget_refuses_while_the_lane_has_an_open_reservation(tmp_path: Any) -> None:
    from lemely.io.ai_read import AiReadStopped

    ledger = tmp_path / "ledger.jsonl"
    write_ledger(ledger, [{"lane": "l8", "kind": "reserve", "usd": 0.05, "id": "a"}])
    with pytest.raises(AiReadStopped, match="open"):
        script().lane_budget(ledger, "l8", cap=6.0, asked=1.0)


def test_lane_budget_also_stops_at_the_ledgers_total_cap(tmp_path: Any) -> None:
    from lemely.io.ai_read import AiReadStopped

    ledger = tmp_path / "ledger.jsonl"
    rows: list[dict[str, Any]] = [
        {"kind": "init", "total_cap": 10.0},
        {"lane": "l1", "kind": "reserve", "usd": 8.5, "id": "a"},
        {"lane": "l1", "kind": "settle", "usd": 8.5, "reserved": 8.5, "id": "a"},
        {"lane": "l8", "kind": "reserve", "usd": 0.5, "id": "b"},
        {"lane": "l8", "kind": "settle", "usd": 0.5, "reserved": 0.5, "id": "b"},
    ]
    write_ledger(ledger, rows)
    # 4.5 is left of the lane's cap, but only 1.0 of the whole ledger's
    assert script().lane_budget(ledger, "l8", cap=5.0, asked=3.0) == pytest.approx(1.0)
    rows.append({"lane": "l2", "kind": "settle", "usd": 1.0, "id": "c"})
    write_ledger(ledger, rows)
    with pytest.raises(AiReadStopped, match="total cap"):
        script().lane_budget(ledger, "l8", cap=5.0, asked=3.0)


def test_a_ledger_with_no_total_cap_only_has_the_lane_cap(tmp_path: Any) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(ledger, [{"lane": "l8", "kind": "settle", "usd": 1.0, "id": "a"}])
    assert script().lane_budget(ledger, "l8", cap=5.0, asked=9.0) == pytest.approx(4.0)


def test_a_paid_run_needs_lane_cap_and_confirmation_before_anything_else(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = script().main(["--stem", "0610_s21_ms_41", "--max-usd", "1"])
    assert rc == 3
    err = capsys.readouterr().err
    for flag in ("--lane", "--lane-cap", "--confirm-live-spend"):
        assert flag in err


def test_a_confirmed_run_still_needs_a_positive_cap(capsys: pytest.CaptureFixture[str]) -> None:
    rc = script().main(
        [
            "--stem",
            "0610_s21_ms_41",
            "--max-usd",
            "1",
            "--lane",
            "l8",
            "--lane-cap",
            "0",
            "--confirm-live-spend",
        ]
    )
    assert rc == 3
    assert "--lane-cap" in capsys.readouterr().err


# --- review S2: a mistyped lane does not start with the whole cap --------------------------------


def test_a_lane_with_no_ledger_rows_is_refused_unless_it_is_new(tmp_path: Any) -> None:
    from lemely.io.ai_read import AiReadStopped

    ledger = tmp_path / "ledger.jsonl"
    write_ledger(
        ledger,
        [
            {"lane": "l8", "kind": "reserve", "usd": 0.05, "id": "a"},
            {"lane": "l8", "kind": "settle", "usd": 0.04, "reserved": 0.05, "id": "a"},
        ],
    )
    for typo in ("l8r", "L8"):
        with pytest.raises(AiReadStopped, match="--new-lane"):
            script().lane_budget(ledger, typo, cap=5.0, asked=1.0)
    assert script().lane_budget(ledger, "l8r", cap=5.0, asked=1.0, new_lane=True) == 1.0
    with pytest.raises(AiReadStopped, match="--new-lane"):
        script().lane_budget(tmp_path / "none.jsonl", "l8", cap=5.0, asked=1.0)


def test_the_runner_refuses_an_unknown_lane_before_any_client_is_built(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(ledger, [{"lane": "l8", "kind": "settle", "usd": 0.5, "id": "a"}])
    args = [
        "--stem",
        "0610_s21_ms_41",
        "--max-usd",
        "1",
        "--lane-cap",
        "5",
        "--ledger",
        str(ledger),
    ]
    rc = script().main([*args, "--lane", "l8r", "--confirm-live-spend"])
    assert rc == 3
    assert "--new-lane" in capsys.readouterr().err


def test_the_lane_line_states_settled_open_and_cap(tmp_path: Any) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(
        ledger,
        [
            {"lane": "l8", "kind": "reserve", "usd": 0.05, "id": "a"},
            {"lane": "l8", "kind": "settle", "usd": 0.04, "reserved": 0.05, "id": "a"},
            {"lane": "l8", "kind": "reserve", "usd": 0.07, "id": "b"},
        ],
    )
    line = script().lane_line(ledger, "l8", cap=5.0, limit=0.3, asked=0.25)
    assert "settled $0.0400" in line
    assert "open $0.0700 (1)" in line
    assert "cap $5.00" in line
    assert "limit $0.3000" in line


def test_a_ledger_row_with_no_id_is_counted_not_a_crash(tmp_path: Any) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(
        ledger,
        [
            {"lane": "l1", "kind": "reserve", "usd": 2.4},
            {"lane": "l1", "kind": "settle", "usd": 2.21, "reserved": 2.4},
        ],
    )
    assert script().lane_committed(ledger, "l1") == (pytest.approx(2.21), 0)


# --- review S1: one run per lane at a time --------------------------------------------------------


def test_a_lane_lock_is_held_by_one_run_at_a_time(tmp_path: Any) -> None:
    from lemely.io.ai_read import AiReadStopped

    ledger = tmp_path / "ledger.jsonl"
    with script().lane_lock(ledger, "l8"):
        assert (tmp_path / "ledger.jsonl.l8.lock").exists()
        with pytest.raises(AiReadStopped, match="another run"), script().lane_lock(ledger, "l8"):
            raise AssertionError("the second run must not start")
        with script().lane_lock(ledger, "l6"):  # another lane is free
            pass
    with script().lane_lock(ledger, "l8"):  # released at the end of the first run
        pass


def test_a_symlinked_ledger_shares_the_lane_lock_of_the_real_one(tmp_path: Any) -> None:
    from lemely.io.ai_read import AiReadStopped

    real = tmp_path / "a" / "ledger.jsonl"
    real.parent.mkdir()
    real.write_text("")
    link = tmp_path / "b" / "ledger.jsonl"
    link.parent.mkdir()
    link.symlink_to(real)
    with (
        script().lane_lock(real, "l8"),
        pytest.raises(AiReadStopped, match="in use"),
        script().lane_lock(link, "l8"),
    ):
        pass


def test_a_paid_run_does_not_start_while_the_lane_is_locked(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(ledger, [{"lane": "l8", "kind": "settle", "usd": 0.5, "id": "a"}])
    before = ledger.read_text()
    with script().lane_lock(ledger, "l8"):
        rc = script().main(
            [
                "--stem",
                "0610_s21_ms_41",
                "--max-usd",
                "1",
                "--lane",
                "l8",
                "--lane-cap",
                "5",
                "--confirm-live-spend",
                "--ledger",
                str(ledger),
            ]
        )
    assert rc == 3
    assert "another run" in capsys.readouterr().err
    assert ledger.read_text() == before


def test_settle_open_takes_the_same_lock_so_it_cannot_close_a_live_runs_calls(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(ledger, [{"lane": "l8", "kind": "reserve", "usd": 0.07, "id": "b"}])
    before = ledger.read_text()
    with script().lane_lock(ledger, "l8"):
        rc = script().main(["--settle-open", "--lane", "l8", "--ledger", str(ledger)])
    assert rc == 3
    assert "another run" in capsys.readouterr().err
    assert ledger.read_text() == before
    assert script().main(["--settle-open", "--lane", "l8", "--ledger", str(ledger)]) == 0
    assert script().lane_committed(ledger, "l8")[1] == 0


# --- review S4: a failed call is not booked at the whole bound ---------------------------------


class _HttpStatus(Exception):
    """What the Anthropic SDK raises for an error status: it carries ``status_code``."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def _provider_failure(kind: type[Exception], cause: BaseException) -> Exception:
    exc = kind("the provider failed")
    exc.__cause__ = cause
    return exc


def _ledgered(tmp_path: Any, failure: BaseException, times: int = 1) -> tuple[Any, Any, Any]:
    """A ledgered client whose next ``times`` calls all fail with ``failure``."""
    from tests.test_ai_read import FakeClient

    path = tmp_path / "ledger.jsonl"
    ledger = script().SpendLedger(path, lane="l8", max_usd=1.0)
    client = FakeClient([failure] * times, bound=0.068)
    return path, ledger, script().LedgeredClient(client, ledger)


def test_a_call_the_provider_answered_with_an_error_status_is_settled_at_a_small_constant(
    tmp_path: Any,
) -> None:
    from lemely.io.ai_read import read_cell
    from lemely.io.providers import ProviderError, ProviderTransientError

    for kind, status in ((ProviderError, 400), (ProviderTransientError, 529)):
        sub = tmp_path / f"{status}"
        sub.mkdir()
        path, ledger, client = _ledgered(sub, _provider_failure(kind, _HttpStatus(status)))
        outcome = read_cell(client, plain_cell())
        assert outcome.reason == "call_failed"
        reserve, settle = (json.loads(line) for line in path.read_text().splitlines())
        assert (reserve["kind"], reserve["usd"]) == ("reserve", 0.068)
        assert settle["kind"] == "settle"
        assert settle["usd"] == script().FAILED_CALL_USD < 0.01
        assert settle["id"] == reserve["id"]
        assert "failed" in settle["note"]
        assert ledger.spent_usd == pytest.approx(script().FAILED_CALL_USD)
        assert script().lane_committed(path, "l8")[1] == 0  # nothing left open to block a run


def test_a_server_error_status_may_have_been_billed_so_it_keeps_its_reservation(
    tmp_path: Any,
) -> None:
    # A 502 / 504 from the loopback gateway can follow an upstream call that ran and billed.
    from lemely.io.ai_read import read_cell
    from lemely.io.providers import ProviderTransientError

    for status in (500, 502, 503, 504):
        sub = tmp_path / f"{status}"
        sub.mkdir()
        path, ledger, client = _ledgered(
            sub, _provider_failure(ProviderTransientError, _HttpStatus(status))
        )
        assert read_cell(client, plain_cell()).reason == "call_failed"
        assert [json.loads(line)["kind"] for line in path.read_text().splitlines()] == ["reserve"]
        assert ledger.spent_usd == pytest.approx(0.068)  # outcome unknown: charged at the bound


def test_a_rate_limit_or_overload_answer_was_never_billed(tmp_path: Any) -> None:
    from lemely.io.ai_read import read_cell
    from lemely.io.providers import ProviderTransientError

    for status in (429, 529, 408):
        sub = tmp_path / f"{status}"
        sub.mkdir()
        path, ledger, client = _ledgered(
            sub, _provider_failure(ProviderTransientError, _HttpStatus(status))
        )
        assert read_cell(client, plain_cell()).reason == "call_failed"
        assert ledger.spent_usd == pytest.approx(script().FAILED_CALL_USD)
        assert script().lane_committed(path, "l8")[1] == 0


def test_the_cost_ceiling_and_the_paid_call_guard_stop_a_call_before_it_is_sent(
    tmp_path: Any,
) -> None:
    # CostCeilingError is a RunStopError (lemely/runtime/errors.py), so it settles at 0 as stated.
    from lemely.io.ai_read import read_cell
    from lemely.runtime.errors import CostCeilingError, PaidCallGuardError, RunStopError

    assert issubclass(CostCeilingError, RunStopError)
    for index, failure in enumerate((CostCeilingError("ceiling"), PaidCallGuardError("guard"))):
        sub = tmp_path / str(index)
        sub.mkdir()
        path, ledger, client = _ledgered(sub, failure)
        with pytest.raises(RunStopError):
            read_cell(client, plain_cell())
        assert ledger.spent_usd == 0.0
        assert script().lane_committed(path, "l8")[1] == 0


def test_a_call_stopped_before_it_was_sent_costs_nothing(tmp_path: Any) -> None:
    from lemely.io.ai_read import read_cell
    from lemely.runtime.errors import RunStopError

    path, ledger, client = _ledgered(tmp_path, RunStopError("the cost ceiling was reached"))
    with pytest.raises(RunStopError):
        read_cell(client, plain_cell())
    _, settle = (json.loads(line) for line in path.read_text().splitlines())
    assert settle["usd"] == 0.0
    assert ledger.spent_usd == 0.0


def test_a_timeout_or_dropped_connection_is_booked_at_an_allowance_not_the_bound(
    tmp_path: Any,
) -> None:
    # Was "keeps the reservation" (charged at the bound). Four timeouts then held $0.2746 of a
    # $0.35 cap on a run that had spent $0.016 (2026-12-10); see test_ai_read_v5.py, section E.
    from lemely.io.ai_read import read_cell
    from lemely.io.providers import ProviderError

    # The call is tried once more (tests/test_ai_read_v5.py, section F): two calls, two allowances.
    path, ledger, client = _ledgered(
        tmp_path, _provider_failure(ProviderError, TimeoutError("timed out")), times=2
    )
    assert read_cell(client, plain_cell()).reason == "call_failed"
    kinds = [json.loads(line)["kind"] for line in path.read_text().splitlines()]
    assert kinds == ["reserve", "settle", "reserve", "settle"]
    assert ledger.spent_usd == pytest.approx(2 * script().TIMEOUT_CALL_USD)


# --- run_ai_read.py: results are kept as they come, and a run can resume -------------------------


def settings() -> Any:
    from tests.test_ai_read import _Gemini, _Settings

    return _Settings(_Gemini("claude-haiku-5-5"))


def test_execute_reuses_a_saved_read_and_only_calls_for_the_rest(tmp_path: Any) -> None:
    from lemely.io.ai_read import outcome_from_reply
    from tests.test_ai_read import FakeClient

    cell = plain_cell()
    saved = outcome_from_reply(cell, json.dumps(plain_reply()), repeat=1, calls=1, usd=0.001)
    client = FakeClient([plain_reply()])
    seen: list[Any] = []
    [verdict] = script().execute(
        settings(),
        client,
        [cell],
        ledger_path=tmp_path / "l.jsonl",
        max_usd=1.0,
        repeats=2,
        workers=1,
        reuse={(cell.stem, "3", 1): saved},
        on_outcome=seen.append,
    )
    assert verdict.status == "accepted"
    assert len(client.requests) == 1  # repeat 2 only
    assert [(o.repeat, o.calls) for o in seen] == [(2, 1)]  # the reused read is not announced
    assert verdict.outcomes[0] is saved


def test_the_outcome_store_keeps_each_read_on_disk_as_it_arrives(tmp_path: Any) -> None:
    from lemely.io.ai_read import outcome_from_reply

    cell = plain_cell()
    store = script().OutcomeStore(tmp_path)
    store.add(outcome_from_reply(cell, json.dumps(plain_reply()), repeat=1, calls=1, usd=0.002))
    rows = [json.loads(line) for line in (tmp_path / "cells.jsonl").read_text().splitlines()]
    assert [(r["question_id"], r["repeat"], r["status"]) for r in rows] == [("3", 1, "accepted")]
    reply_file = tmp_path / "replies" / f"{cell.stem}__3__r1.txt"
    assert json.loads(reply_file.read_text())["question_id"] == "3"


def test_load_saved_checks_saved_replies_again_and_skips_what_has_none(tmp_path: Any) -> None:
    from lemely.io.ai_read import REJECTED, outcome_from_reply

    cell = plain_cell()
    store = script().OutcomeStore(tmp_path)
    for repeat, payload in ((1, plain_reply()), (2, plain_reply(reject=["magnets"]))):
        store.add(outcome_from_reply(cell, json.dumps(payload), repeat=repeat, calls=1, usd=0.001))
    # a call that failed has no reply to read again
    failed = script()._failed(cell, 3, "call_failed", "down")
    store.add(failed)
    # a reply file that no longer matches its recorded sha is not trusted
    other = tmp_path / "replies" / f"{cell.stem}__3__r2.txt"
    other.write_text(other.read_text() + " ")
    saved = script().load_saved(tmp_path, [cell])
    assert set(saved) == {(cell.stem, "3", 1)}
    assert saved[(cell.stem, "3", 1)].status == "accepted"
    assert saved[(cell.stem, "3", 1)].calls == 1
    assert saved[(cell.stem, "3", 1)].status != REJECTED


def test_load_saved_ignores_a_half_written_last_line(tmp_path: Any) -> None:
    from lemely.io.ai_read import outcome_from_reply

    cell = plain_cell()
    script().OutcomeStore(tmp_path).add(
        outcome_from_reply(cell, json.dumps(plain_reply()), repeat=1, calls=1, usd=0.001)
    )
    with (tmp_path / "cells.jsonl").open("a") as handle:
        handle.write('{"stem": "5070_s24_41", "question_id": "3", "rep')
    assert set(script().load_saved(tmp_path, [cell])) == {(cell.stem, "3", 1)}


def test_a_killed_run_resumes_from_what_it_saved_and_pays_only_for_the_rest(tmp_path: Any) -> None:
    from tests.test_ai_read import FakeClient, _ledger_lines

    cell = plain_cell()
    run_dir = tmp_path / "run"
    ledger = tmp_path / "l.jsonl"
    store = script().OutcomeStore(run_dir)
    # first process: the first read arrives, then the process dies on the second
    with pytest.raises(IndexError):
        script().execute(
            settings(),
            FakeClient([plain_reply()]),
            [cell],
            ledger_path=ledger,
            max_usd=1.0,
            repeats=2,
            workers=1,
            on_outcome=store.add,
        )
    # one paid read, and the call the process died in: reserved and never settled
    assert [line["kind"] for line in _ledger_lines(ledger)] == ["reserve", "settle", "reserve"]
    assert script().lane_committed(ledger, "l6")[1] == 1
    assert script().settle_open(ledger, "l6") == 1
    assert script().lane_committed(ledger, "l6")[1] == 0
    # second process: the saved read is checked again and only the missing one is made
    saved = script().load_saved(run_dir, [cell])
    assert set(saved) == {(cell.stem, "3", 1)}
    client = FakeClient([plain_reply()])
    [verdict] = script().execute(
        settings(),
        client,
        [cell],
        ledger_path=ledger,
        max_usd=1.0,
        repeats=2,
        workers=1,
        reuse=saved,
        on_outcome=store.add,
    )
    assert verdict.status == "accepted"
    assert len(client.requests) == 1
    assert len(_ledger_lines(ledger)) == 6
    assert verdict.calls == 2  # both reads are counted, the saved one as it was paid for


def fake_run(tmp_path: Any, *, version: str = "ai-read-3") -> tuple[Any, Any, Any]:
    """A finished run folder of one stem with one refused leaf, and the parse that refuses it."""
    from tests.test_ai_read import FakeClient, FakePage, _flat, _metadata

    stem = "5070_s24_ms_41"
    refused = refusal(PLAIN_TEXT, qid="3", marks=3, reason="other", guidance=GUIDANCE)

    def parse(pdf: Any) -> Any:
        return _metadata(4), [_flat("1")], [refused]

    def pages(pdf: Any) -> Any:
        class Loaded:
            pages = (FakePage(8),)

        return Loaded()

    prepared = script().prepare_stem(stem, tmp_path / "pdf", parse=parse, load_pages=pages)
    verdicts = script().execute(
        settings(),
        FakeClient([plain_reply(), plain_reply()]),
        prepared.cells,
        ledger_path=tmp_path / "l.jsonl",
        max_usd=1.0,
        repeats=2,
        workers=1,
    )
    src = tmp_path / "src"
    script().write_run(src, [prepared], prepared.cells, verdicts, prompt_version=version)
    return src, parse, refused


def test_a_replay_reads_the_saved_replies_again_and_writes_a_new_run(tmp_path: Any) -> None:
    src, parse, _ = fake_run(tmp_path)
    # pretend the first run had judged the cell differently, as the old code did
    rows = [json.loads(x) for x in (src / "verdicts.jsonl").read_text().splitlines()]
    rows[0]["status"] = "rejected"
    (src / "verdicts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "out"
    report = script().replay_run(src, tmp_path / "pdf", out, parse=parse)
    assert report["status"]["accepted"] == 1
    assert report["refusals_changed"] == []
    assert report["cells_changed"] == [
        {"stem": "5070_s24_ms_41", "question_id": "3", "before": "rejected", "after": "accepted"}
    ]
    assert report["leaves_with_notes"] == 1
    assert report["schemes_after"] == 1
    assert report["calls"] == 2  # the original calls, none made now
    scheme = json.loads((out / "schemes" / "5070_s24_ms_41.json").read_text())
    leaf = next(q for q in scheme["questions"] if q["id"] == "3")
    assert leaf["notes"] == GUIDANCE
    flags = json.loads((out / "schemes" / "5070_s24_ms_41.ai_read.json").read_text())
    assert flags["prompt_version"] == "ai-read-3"
    assert flags["prompt_sha256"] == AI_READ_3_SHA256


def test_a_replay_skips_a_stem_whose_refusals_are_no_longer_the_same(tmp_path: Any) -> None:
    from tests.test_ai_read import _flat, _metadata

    src, _, _ = fake_run(tmp_path)
    moved = refusal(
        PLAIN_TEXT + "\nextra line", qid="3", marks=3, reason="other", guidance=GUIDANCE
    )

    def parse(pdf: Any) -> Any:
        return _metadata(4), [_flat("1")], [moved]

    report = script().replay_run(src, tmp_path / "pdf", tmp_path / "out", parse=parse)
    assert report["refusals_changed"] == ["5070_s24_ms_41"]
    assert report["cells"] == 0


def test_settle_open_charges_a_killed_call_at_its_reservation_and_never_less(tmp_path: Any) -> None:
    ledger = tmp_path / "ledger.jsonl"
    write_ledger(
        ledger,
        [
            {"lane": "l8", "kind": "reserve", "usd": 0.05, "id": "a"},
            {"lane": "l8", "kind": "reserve", "usd": 0.04, "id": "b"},
            {"lane": "l8", "kind": "settle", "usd": 0.001, "reserved": 0.04, "id": "b"},
            {"lane": "l6", "kind": "reserve", "usd": 0.07, "id": "c"},
        ],
    )
    before, _ = script().lane_committed(ledger, "l8")
    assert script().settle_open(ledger, "l8") == 1
    after, still_open = script().lane_committed(ledger, "l8")
    assert still_open == 0
    assert after == pytest.approx(0.051)  # 0.05 for the killed call and 0.001 for the settled one
    assert after >= before - 0.04  # settling the open call at its bound never lowers the charge
    assert script().lane_committed(ledger, "l6") == (0.07, 1)  # another lane is untouched
    assert script().settle_open(ledger, "l8") == 0
    assert script().main(["--settle-open"]) == 3


# --- the Opus pre-check sees what the read added --------------------------------------------------


def test_the_precheck_tree_shows_the_reject_and_ignore_lists() -> None:
    payload = plain_reply(reject=["decreases"], ignore=["one which goes milkier"])
    tree = script().render_tree(check_reply(plain_cell(), json.dumps(payload)))
    assert 'reject: "decreases"' in tree
    assert 'ignore: "one which goes milkier"' in tree


def test_the_precheck_tree_has_no_list_lines_when_there_are_none() -> None:
    tree = script().render_tree(check_reply(plain_cell(), json.dumps(plain_reply())))
    assert "reject" not in tree
    assert "ignore" not in tree


def test_the_precheck_checklist_asks_about_the_reject_and_ignore_lists() -> None:
    checklist = " ".join(script()._CHECKLIST.split())
    assert "accept / underlined / reject / ignore lists hold only printed text" in checklist


# --- fix round 4 (B1): a graded band with one visible band is still graded -----------------------


@pytest.mark.parametrize(
    "printed",
    [
        "all three = 2 marks, any two = 1 mark",
        "all three correct = 2 marks; any two correct = 1 mark",
        "4/4 correct = 2; 3/4 = 1",
        "all correct = 2 marks, one error = 1 mark",
        "two marks if all correct, one mark if one mistake",
    ],
)
def test_a_graded_band_whose_lower_band_is_not_recognised_is_refused(printed: str) -> None:
    # Review 483d B1: _BAND sees only the tariff band, so one point worth the tariff was accepted
    # and a student with a partial answer scored 0 where the scheme gives 1.
    for where in ("guidance", "rows"):
        if where == "guidance":
            cell = band_cell(ELEMENTS, 2, guidance=printed, reason="other")
        else:
            cell = band_cell(f"{ELEMENTS}\n{printed}", 2, reason="other")
        caught = rejects_with(cell, whole_table(" ".join(ELEMENT_TEXTS), 2))
        # printed in the rows, "any two = 1 mark" is also a pick-N cap, refused as trigger_2
        assert caught.code in ("reason_shape", "trigger_2"), (where, printed)
        if where == "guidance":
            assert caught.code == "reason_shape", printed
            assert "graded band" in caught.detail, printed


@pytest.mark.parametrize(
    ("printed", "tariff"),
    [
        ("all three correct = 2 marks", 2),
        ("both correct = 2 marks", 2),
        ("all 4 correct (2)", 2),
        ("all three correct = 2 marks, otherwise = 0", 2),
        ("all three correct = 1 mark", 1),
        ("both needed for the mark", 1),
    ],
)
def test_an_all_or_nothing_band_with_no_lower_mark_is_still_one_point(
    printed: str, tariff: int
) -> None:
    cell = band_cell(ELEMENTS, tariff, guidance=printed, reason="other")
    question = check_reply(cell, json.dumps(whole_table(" ".join(ELEMENT_TEXTS), tariff)))
    assert [p.marks for p in question.answer_points] == [tariff]


def test_a_fractional_lower_mark_is_graded() -> None:
    printed = "all three correct = 2 marks, one error = 0.5"
    cell = band_cell(ELEMENTS, 2, guidance=printed, reason="other")
    caught = rejects_with(cell, whole_table(" ".join(ELEMENT_TEXTS), 2))
    assert caught.code == "reason_shape"
    assert "graded band" in caught.detail


# --- fix round 4 (S1): more ways to print a band -------------------------------------------------


@pytest.mark.parametrize(
    "printed",
    [
        "all four ticks correct for 2 marks",
        "all labels correct = 1 mark",
        "all words correct = 1 mark",
        "all three correct, 2 marks",
        "4 correct => 2",
        "4 correct ⇒ 2",
        "4/4 = 2 marks; 2/4 or 3/4 = 1 mark",
        "every row correct = 1 mark",
        "each row must be correct for the mark",
        "fully correct table (2); one error (1)",
        "complete table (2)",
        "all three needed to gain the mark",
        "all three needed to score 2 marks",
        "the mark requires all three",
    ],
)
def test_review_483d_band_phrasings_are_recognised(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is not None, printed


@pytest.mark.parametrize(
    "printed",
    [
        "each correct answer = 1 mark",
        "each row = 1 mark",
        "every tick scores 1 mark",
        "all correct answers, 1 mark each",
        "any two correct ticks = 2 marks",
        "1/2 = 0.5",
        "one error (1)",
        "the table is complete",
        "full marks for a clear answer",
    ],
)
def test_per_item_and_plain_phrases_are_still_not_bands(printed: str) -> None:
    from lemely.io import ai_read

    assert ai_read._BAND.search(ai_read._fold(printed)) is None, printed


def test_all_four_ticks_correct_is_one_point_not_four_capped_at_two() -> None:
    # Review 483d S1: the noun "ticks" was unknown, so no band was seen, and 4 one-mark points
    # capped at 2 (one right tick scored 1 where the band gives 0) were accepted.
    ticks = "heat\nlight\nsound\nmotion"
    cell = band_cell(ticks, 2, guidance="all four ticks correct for 2 marks", reason="other")
    texts = ["heat", "light", "sound", "motion"]
    caught = rejects_with(cell, reply("2", 2, texts, sm(*map(pt, range(1, 5)), cap=2)))
    assert caught.code == "reason_shape"
    assert "band" in caught.detail
    one_point = check_reply(cell, json.dumps(whole_table("heat light sound motion", 2)))
    assert [p.marks for p in one_point.answer_points] == [2]


def test_all_labels_correct_is_one_point_not_three_capped_at_one() -> None:
    cell = band_cell(BAND_ROWS, 1, guidance="all labels correct = 1 mark", reason="other")
    caught = rejects_with(cell, reply("2", 1, BAND_TEXTS, sm(pt(1), pt(2), pt(3), cap=1)))
    assert caught.code == "reason_shape"
    assert "band" in caught.detail


def test_a_graded_band_in_fractions_is_refused() -> None:
    cell = band_cell(FOUR_ROWS, 2, guidance="4/4 = 2 marks; 2/4 or 3/4 = 1 mark", reason="other")
    caught = rejects_with(cell, whole_table("river sea lake pond", 2))
    assert caught.code == "reason_shape"
    assert "graded band" in caught.detail


# --- fix round 4 (S2): a marker never reaches a credited alternative ------------------------------


@pytest.mark.parametrize(
    "guidance",
    [
        "R heat, condone warmth",
        "R heat, condoned warmth",
        "R heat, CON warmth",
        "R heat, ecf warmth",
        "R heat, ECF warmth",
        "temperature [not heat] / warmth",
        "temperature {not heat} / warmth",
    ],
)
def test_condone_con_ecf_and_square_or_curly_brackets_end_the_reach_of_a_marker(
    guidance: str,
) -> None:
    # Review 483d S2: each of these listed "warmth", a credited alternative, as a reject string.
    caught = rejects_with(rows_cell(PLAIN_TEXT, guidance), rows_reply(reject=["warmth"]))
    assert caught.code == "text_not_in_source", guidance
    assert "does not follow" in caught.detail, guidance


@pytest.mark.parametrize(
    ("guidance", "listed"),
    [
        ("R heat, condone warmth", "heat"),
        ("R heat, CON warmth", "heat"),
        ("R heat, ecf warmth", "heat"),
        ("temperature [not heat] / warmth", "heat"),
        ("temperature {not heat} / warmth", "heat"),
        ("do not condone heat", "heat"),
        ("condone warmth, R heat", "heat"),
        ("R con artist", "con artist"),
        ("R [heat]", "heat"),
    ],
)
def test_the_reject_before_or_inside_such_a_clause_is_still_listed(
    guidance: str, listed: str
) -> None:
    question = check_reply(rows_cell(PLAIN_TEXT, guidance), json.dumps(rows_reply(reject=[listed])))
    assert question.rejected_answers == [listed]


# --- fix round 4 (S3): more ways to print a mark rule ---------------------------------------------


@pytest.mark.parametrize(
    "rule",
    [
        "additional ticks",
        "ADDITIONAL TICK",
        "extra ticks",
        "each incorrect tick",
        "each wrong answer",
        "incorrect responses",
        "more than two ticks",
        "more than 3 answers",
        "ticks in excess of four",
        "max2",
        "max.2",
        "1 mark only",
        "marks only",
    ],
)
def test_more_mark_rules_are_no_reject_or_ignore_string(rule: str) -> None:
    for label, marker in (("reject", "R"), ("ignore", "IGNORE")):
        cell = rows_cell(PLAIN_TEXT, f"{marker} {rule}")
        caught = rejects_with(cell, rows_reply(**{label: [rule]}))
        assert caught.code == "text_not_in_source", (label, rule)
        assert "mark rule" in caught.detail, (label, rule)


@pytest.mark.parametrize(
    "answer",
    [
        "incorrect spelling",
        "wrong gas",
        "more than one",
        "excess air",
        "maximum temperature",
        "the mark scheme",
        "extra layer",
    ],
)
def test_a_reject_string_that_only_sounds_like_a_second_mark_rule_is_listed(answer: str) -> None:
    question = check_reply(
        rows_cell(PLAIN_TEXT, f"R {answer}"), json.dumps(rows_reply(reject=[answer]))
    )
    assert question.rejected_answers == [answer]


# --- fix round 5 (B1'): a lower mark refuses a one-point read whether or not _BAND saw a band -----


@pytest.mark.parametrize(
    "printed",
    [
        "all four correctly labelled = 2 marks; two or three correctly labelled = 1 mark",
        "all four labelled correctly = 2 marks; 2 or 3 = 1 mark",
        "two marks for all four; one mark for two or three",
        "all four in the correct order = 2 marks; three = 1 mark",
        "4 ticks in the correct boxes = 2 marks; 3 ticks = 1 mark",
        "all four rows complete = 2 marks; 3 rows = 1 mark",
        "4 = 2 marks; 2-3 = 1 mark",
        "all four correct 2; two or three correct 1",
        "2 if all four correct; 1 if 2 or 3 correct",
        "all correct [2]; 3 correct [1]",
        "B2 all four correct; B1 two or three correct",
        "all four matched correctly 2 marks; two matched correctly 1 mark",
        "all four correct = 2 marks / one error = 1 / two or more errors = 0",
        "all four correct = 2 marks; one error = 1/more errors = 0",
        "all four correct = 2 marks; one error = 1m",
        "all four correct = 2 marks; one error = 1mk",
        "all four correct (2m); one error (1m)",
        "all four correct = 2 marks; max 1 if one error",
        "all four correct = 2 marks; one error, max 1",
        "all four correct = 2 marks; one error: deduct 1",
        "all four correct = 2 marks; deduct one per error",
        "all four correct = 2 marks; -1 per error",
        "all four correct = 2 marks; one error loses one",
        "all four correct = 2 marks; otherwise = 0 or 1 if one error",
        "all four correct = 2 marks; one error = 0/1",
        "all four correct = 2 marks; else 0; one error 1",
        "all four correct = 2 marks; one error [1]",
        "all four correct = 2 marks; one error scores 1",
        "all four correct = 2 marks; one error = one",
        "all four correct = 2 marks; one error = half",
        "all four correct = 2 marks; B1 for two correct",
    ],
)
def test_a_lower_mark_beside_a_one_point_read_is_refused_band_or_not(printed: str) -> None:
    # Review 483f B1': _BAND sees no band in most of these, so no lower-mark check ran and one
    # point worth the tariff was accepted: a partial answer scored 0 where the scheme gives marks.
    for reason in ("other", "table_cells"):
        cell = band_cell(FOUR_ROWS, 2, guidance=printed, reason=reason)
        caught = rejects_with(cell, whole_table(" ".join(FOUR_TEXTS), 2))
        assert caught.code == "reason_shape", (reason, printed)
        assert "graded band" in caught.detail, (reason, printed)


@pytest.mark.parametrize(
    ("printed", "tariff"),
    [
        ("all four correct = 2 marks", 2),
        ("all four correctly labelled = 2 marks", 2),
        ("both correct = 2 marks", 2),
        ("all 4 correct (2)", 2),
        ("all four correct = 2 marks, otherwise = 0", 2),
        ("all four correct = 2 marks; otherwise 0", 2),
        ("all four correct = 1 mark; one error = 0", 1),
        ("both needed for the mark", 1),
        ("2 marks for all four", 2),
        ("max 2", 2),
        ("all four correct = 3 marks", 3),
    ],
)
def test_a_one_point_read_with_no_lower_mark_printed_is_still_accepted(
    printed: str, tariff: int
) -> None:
    cell = band_cell(FOUR_ROWS, tariff, guidance=printed, reason="other")
    question = check_reply(cell, json.dumps(whole_table(" ".join(FOUR_TEXTS), tariff)))
    assert [p.marks for p in question.answer_points] == [tariff]


def test_a_lower_mark_does_not_refuse_a_read_that_is_not_one_point_worth_the_tariff() -> None:
    # two 1-mark points on a tariff 2: the printed "1 mark" is the per-point mark, not a band
    cell = band_cell("river\nsea", 2, guidance="1 mark for each", reason="other")
    question = check_reply(cell, json.dumps(per_row(["river", "sea"], 2)))
    assert [p.marks for p in question.answer_points] == [1, 1]


# --- fix round 5 (S2'): a credit word printed AFTER its answer ends the reach of a marker --------


@pytest.mark.parametrize(
    "guidance",
    [
        "R heat, warmth acceptable",
        "R heat. Warmth is acceptable.",
        "R heat (warmth acceptable)",
        "R heat, warmth is allowed",
        "R heat, warmth also allowed",
        "R heat, warmth can be credited",
        "R heat, warmth gains credit",
        "R heat, warmth scores",
        "R heat, warmth (A)",
        "R heat, warmth = A",
        "R heat, warmth ✓",
        "R heat, warmth is fine",
        "R heat, ora warmth",
        "R heat, warmth ora",
        "R heat, accepts warmth",
        "R heat, allows warmth",
        "R heat, credits warmth",
        "R heat, FT warmth",
        "R heat, e.c.f. warmth",
        "R heat, Con warmth",
    ],
)
def test_a_credit_word_after_the_answer_ends_the_reach_of_a_marker(guidance: str) -> None:
    # Review 483f S2': each of these listed "warmth", a credited alternative, as a reject string.
    caught = rejects_with(rows_cell(PLAIN_TEXT, guidance), rows_reply(reject=["warmth"]))
    assert caught.code == "text_not_in_source", guidance
    assert "does not follow" in caught.detail, guidance


@pytest.mark.parametrize(
    ("guidance", "listed"),
    [
        ("R heat, warmth acceptable", "heat"),
        ("R heat. Warmth is acceptable.", "heat"),
        ("R heat (warmth acceptable)", "heat"),
        ("R heat, warmth (A)", "heat"),
        ("R heat, warmth = A", "heat"),
        ("R heat, ora warmth", "heat"),
        ("R heat / warmth", "heat"),
        ("R heat / warmth", "warmth"),
        ("do not credit heat", "heat"),
        ("NOT heat", "heat"),
        ("R heat is not acceptable", "heat"),
        ("R heat not allowed", "heat"),
        ("R heat, not acceptable", "heat"),
    ],
)
def test_the_reject_before_a_postfix_credit_word_is_still_listed(
    guidance: str, listed: str
) -> None:
    question = check_reply(rows_cell(PLAIN_TEXT, guidance), json.dumps(rows_reply(reject=[listed])))
    assert question.rejected_answers == [listed]


# --- fix round 5 (S3'): more mark rules are no reject or ignore string ---------------------------


@pytest.mark.parametrize(
    "rule",
    [
        "1 mark for each error",
        "deduct one mark for each error",
        "one mark per error",
        "each error",
        "per error",
        "every mistake",
        "1 mark max",
        "two marks maximum",
        "up to 2 marks",
        "up to two marks",
        "further ticks",
        "extra labels",
        "additional circles",
        "surplus ticks",
        "extra words",
        "ticks beyond four",
        "first answer only",
        "first correct answer only",
        "only the first answer",
        "once only",
        "not both",
        "contradictory answers",
        "list of answers",
    ],
)
def test_more_printed_mark_rules_are_no_reject_or_ignore_string(rule: str) -> None:
    # Review 483f S3': each of these was accepted as a string the cell does not credit.
    for label, marker in (("reject", "R"), ("ignore", "IGNORE")):
        cell = rows_cell(PLAIN_TEXT, f"{marker} {rule}")
        caught = rejects_with(cell, rows_reply(**{label: [rule]}))
        assert caught.code == "text_not_in_source", (label, rule)
        assert "mark rule" in caught.detail, (label, rule)


@pytest.mark.parametrize(
    "answer",
    [
        "further oxidation",
        "first ionisation energy",
        "up to date",
        "surplus water",
        "standard error",
        "both",
        "once",
        "contradiction",
        "list",
        "mark scheme",
    ],
)
def test_a_reject_string_that_only_sounds_like_a_third_mark_rule_is_listed(answer: str) -> None:
    question = check_reply(
        rows_cell(PLAIN_TEXT, f"R {answer}"), json.dumps(rows_reply(reject=[answer]))
    )
    assert question.rejected_answers == [answer]


# --- fix round 6 (B1''): any number below the tariff refuses a one-point read ---------------------


@pytest.mark.parametrize(
    "printed",
    [
        "all three correct = 2 marks; one error - 1",
        "all three correct = 2 marks; one error \u2013 1",
        "two marks for all four correct; one for two or three correct",
        "2 marks for all four correct; one for two or three",
        "all four correct = 2 marks; award one if two or three are correct",
        "all four correct = 2 marks; otherwise one",
        "all four correct = 2 marks; else 1",
        "all four correctly labelled - 2; two or three correctly labelled - 1",
        "all four labelled correctly: two marks; two or three labelled correctly: one",
        "four correct - 2 marks, two or three - one",
        "award 0, 1 or 2 marks",
        "C2 all four correct; C1 two or three correct",
        "all four correct = 2 marks; 2 or 3 correct, one",
        "all four correct = 2 marks; ½ mark each",
        "all four correct = 2 marks; half a mark for two",
        "all four correct = 3 marks; two correct = two",
        "all four correct (3); (2) for three",
    ],
)
def test_any_number_below_the_tariff_refuses_a_one_point_read(printed: str) -> None:
    # Review 483g B1'': _MARK_COUNT cannot read every form a lower mark is printed in, so a
    # graded band shipped as one all-or-nothing point. Any number token below the tariff refuses.
    tariff = 3 if "= 3 marks" in printed or "(3)" in printed else 2
    for reason in ("other", "unmarked_rows"):
        cell = band_cell(FOUR_ROWS, tariff, guidance=printed, reason=reason)
        caught = rejects_with(cell, whole_table(" ".join(FOUR_TEXTS), tariff))
        assert caught.code == "reason_shape", (reason, printed)
        assert "graded band" in caught.detail, (reason, printed)


@pytest.mark.parametrize(
    ("printed", "tariff"),
    [
        ("all three correct = 2 marks", 2),
        ("both correct = 2 marks", 2),
        ("all 4 correct (2)", 2),
        ("all four correct = 2 marks, otherwise = 0", 2),
        ("all four correct = 2 marks; otherwise 0 marks", 2),
        ("all four correct = 3 marks; five or six wrong = 0", 3),
        ("all four correct = 3 marks", 3),
        ("all four correct = 1 mark", 1),
        ("all four needed for the mark", 1),
        ("all four correct = 1 mark; one error = 0", 1),
    ],
)
def test_no_number_below_the_tariff_still_leaves_a_one_point_read_accepted(
    printed: str, tariff: int
) -> None:
    for reason in ("other", "unmarked_rows"):
        cell = band_cell(FOUR_ROWS, tariff, guidance=printed, reason=reason)
        question = check_reply(cell, json.dumps(whole_table(" ".join(FOUR_TEXTS), tariff)))
        assert [p.marks for p in question.answer_points] == [tariff], (reason, printed)


def test_a_number_below_the_tariff_in_a_multi_point_read_is_left_alone() -> None:
    # the rule applies to a one-point read only: two 1-mark points on tariff 2 print "1 mark"
    cell = band_cell("river\nsea", 2, guidance="one mark for each; 1 mark per row", reason="other")
    question = check_reply(cell, json.dumps(per_row(["river", "sea"], 2)))
    assert [p.marks for p in question.answer_points] == [1, 1]


# --- fix round 6 (S2''): a credit statement printed after an answer ends the reach of a marker ---


@pytest.mark.parametrize(
    "guidance",
    [
        "R heat, warmth gets the mark",
        "R heat, warmth gets a mark",
        "R heat, warmth gets credit",
        "R heat, warmth earns the mark",
        "R heat, warmth receives credit",
        "R heat, warmth gets 1 mark",
        "R heat, give marks for warmth",
        "R heat, give the mark for warmth",
        "R heat, gives a mark for warmth",
    ],
)
def test_a_credit_statement_after_the_answer_ends_the_reach_of_a_marker(guidance: str) -> None:
    # Review 483g S2'': each of these listed "warmth", a credited alternative, as a reject string.
    caught = rejects_with(rows_cell(PLAIN_TEXT, guidance), rows_reply(reject=["warmth"]))
    assert caught.code == "text_not_in_source", guidance
    assert "does not follow" in caught.detail, guidance


@pytest.mark.parametrize(
    ("guidance", "listed"),
    [
        ("R heat, warmth gets the mark", "heat"),
        ("R heat, give marks for warmth", "heat"),
        ("R heat, warmth does not get the mark", "warmth"),
        ("R heat, warmth never gets credit", "warmth"),
        ("R heat given off", "heat given off"),
        ("R gives off heat", "gives off heat"),
        ("R gets hot", "gets hot"),
    ],
)
def test_a_credit_statement_still_lists_the_reject_before_it_and_a_negated_one_cuts_nothing(
    guidance: str, listed: str
) -> None:
    question = check_reply(rows_cell(PLAIN_TEXT, guidance), json.dumps(rows_reply(reject=[listed])))
    assert question.rejected_answers == [listed]


# --- fix round 6 (S3''): more mark rules are no reject or ignore string ---------------------------


@pytest.mark.parametrize(
    "rule",
    [
        "a second tick",
        "second tick",
        "over four ticks",
        "5 or more ticks",
        "five ticks",
        "any more ticks",
        "at most two ticks",
        "at least two ticks",
        "no more than two",
        "no more than two answers",
        "two ticks in one row",
        "contradictions",
        "lists",
        "a list of more than two",
        "list of more than three answers",
    ],
)
def test_still_more_printed_mark_rules_are_no_reject_or_ignore_string(rule: str) -> None:
    # Review 483g S3'': each of these was accepted as a string the cell does not credit.
    for label, marker in (("reject", "R"), ("ignore", "IGNORE")):
        cell = rows_cell(PLAIN_TEXT, f"{marker} {rule}")
        caught = rejects_with(cell, rows_reply(**{label: [rule]}))
        assert caught.code == "text_not_in_source", (label, rule)
        assert "mark rule" in caught.detail, (label, rule)


@pytest.mark.parametrize(
    "answer",
    [
        "second law",
        "two atoms",
        "five carbon atoms",
        "most of the heat",
        "at the top",
        "no more heat",
        "contradiction",
        "list",
        "more than one",
        "a second",
    ],
)
def test_a_reject_string_that_only_sounds_like_a_fourth_mark_rule_is_listed(answer: str) -> None:
    question = check_reply(
        rows_cell(PLAIN_TEXT, f"R {answer}"), json.dumps(rows_reply(reject=[answer]))
    )
    assert question.rejected_answers == [answer]
