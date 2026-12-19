"""0610 and 5070: shapes the parser read wrong are refused behind ``strict_science_shapes``.

L8 repair, lane B (classes C1, C2, C4, C5, C7, C8, C10 of the repair plan). The cells below are the
real ones of the schemes the PR #477 review found misgraded; each is shown refused with the flag
and parsed as before without it, so every other subject reads exactly as it did.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lemely.core.loose_schemas import Question
from lemely.io.det.parser import DeterministicMarkSchemeParser, parse_with_refusals
from lemely.io.det.profiles import get_profile
from lemely.io.det.refusals import REFUSAL_REASONS, StructureRefusal
from lemely.io.det.rows import GRID_MARK
from lemely.io.det.tables import ExtractedTable
from lemely.runtime.errors import ParseError
from tests.test_parse_with_refusals import _fake_page, _scheme_pdf, _table

HEAD = ["Question", "Answer", "Marks"]
HEAD_G = ["Question", "Answer", "Marks", "Guidance"]
WIDE_HEAD = ["Question", "Answer", "", "", "Marks"]


def _parse(
    rows: list[list[str]], *, strict: bool, head: list[str] = HEAD, strip_marks: bool = False
) -> tuple[list[Question], list[StructureRefusal]]:
    refusals: list[StructureRefusal] = []
    questions = DeterministicMarkSchemeParser()._parse_theory_tables(
        [[head, *rows]],
        refusals=refusals,
        strict_shapes=strict,
        strip_mark_markers=strip_marks,
    )
    return questions, refusals


def _leaf(questions: list[Question], leaf_id: str) -> Question:
    for q in questions:
        if q.id == leaf_id:
            return q
        if q.parts:
            try:
                return _leaf(q.parts, leaf_id)
            except KeyError:
                continue
    raise KeyError(leaf_id)


def _refused_with(rows: list[list[str]], reason: str, *, head: list[str] = HEAD) -> None:
    """Refused with *reason* under the flag, and read as before without it."""
    _, refusals = _parse(rows, strict=True, head=head)
    assert [r.reason for r in refusals] == [reason]
    _, plain = _parse(rows, strict=False, head=head)
    assert plain == []


# --- the flag -------------------------------------------------------------


@pytest.mark.parametrize(("code", "expected"), [("0610", True), ("5070", True)])
def test_the_flag_is_set_for_biology_and_o_level_chemistry(code: str, expected: bool) -> None:
    assert get_profile(code).strict_science_shapes is expected


@pytest.mark.parametrize("code", ["0580", "0606", "0625", "9709", "4MA1", "4WM", "0000", "nope"])
def test_the_flag_is_off_for_every_other_subject(code: str) -> None:
    assert get_profile(code).strict_science_shapes is False


def test_new_reason_codes_are_registered() -> None:
    assert {"table_cells", "guidance_rule", "unmarked_rows", "label_slide"} <= REFUSAL_REASONS


def test_the_profile_decides_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same table is refused for 0610 and read, unchanged, for 0625."""
    rows = [["1", "process 1\nprocess 2\nprocess 3", "3"]]
    pages = [_fake_page(), _fake_page(), _fake_page(tables=[_table(*rows)])]
    # The 0610 profile reads the page's characters; the fake page has none, so the rebuilt-cell
    # selector is handed the same table (extraction itself is tested in test_det_extraction_*).
    monkeypatch.setattr(
        "lemely.io.det.parser.select_tables_with_emphasis",
        lambda *_a, **_k: [ExtractedTable(page=3, rows=_table(*rows))],
    )
    _, kept, kept_refusals = parse_with_refusals(_scheme_pdf(monkeypatch, pages, "0625"))
    assert kept_refusals == []
    assert [(p.marks, p.point) for p in kept[0].answer_points] == [(3, rows[0][1])]
    _, left, refusals = parse_with_refusals(_scheme_pdf(monkeypatch, pages, "0610"))
    assert left == []
    assert [(r.question_id, r.reason) for r in refusals] == [("1", "unmarked_rows")]


# --- C7: one tariff over several printed rows -------------------------------


def test_c7_three_marks_over_three_rows_is_refused_not_kept_as_one_point() -> None:
    """5070_s19_ms_21 3d: process 1 / 2 / 3 beside a 3, scored all or nothing."""
    _refused_with([["1", "process 1\nprocess 2\nprocess 3", "3"]], "unmarked_rows")


def test_c7_two_parallel_lines_beside_a_two_are_refused() -> None:
    """5070_w22_ms_22 9a_iii."""
    cell = "particles more crowded / closer together\ngreater collision frequency"
    _refused_with([["1", cell, "2"]], "unmarked_rows")


def test_c7_a_tariff_over_unmarked_rows_is_a_refusal_not_a_parse_error() -> None:
    """0610_s20_ms_41 2a, 0610_s24_ms_32 6a_i: these raised ParseError, which hid the cell."""
    rows = [["1", "white precipitate", "3"], ["", "dissolves in excess", ""], ["", "no change", ""]]
    _, refusals = _parse(rows, strict=True)
    assert [(r.question_id, r.reason) for r in refusals] == [("1", "unmarked_rows")]
    with pytest.raises(ParseError, match="covers several rows"):
        _parse(rows, strict=False)


def test_c7_one_line_beside_a_multi_mark_tariff_stays_parsed() -> None:
    questions, refusals = _parse([["1", "an answer on a single line", "2"]], strict=True)
    assert refusals == []
    assert [(p.marks, p.point) for p in _leaf(questions, "1").answer_points] == [
        (2, "an answer on a single line")
    ]


def test_c7_a_marker_on_each_idea_is_split_as_before() -> None:
    cell = "first idea ;\nsecond idea ;"
    questions, refusals = _parse([["1", cell, "2"]], strict=True)
    assert refusals == []
    assert [p.marks for p in _leaf(questions, "1").answer_points] == [1, 1]


def test_c7_a_stray_subscript_line_is_not_a_row() -> None:
    questions, refusals = _parse([["1", "formula is H O\n2", "2"]], strict=True)
    assert refusals == []
    assert len(_leaf(questions, "1").answer_points) == 1


# --- C4: a cap the split cannot apply -----------------------------------------


def test_c4_any_one_from_a_box_is_refused() -> None:
    """0610_w19_ms_42 1a_ii: two Box-2 features must not score 2."""
    cell = (
        "Box 2: any one from:\nanimal has 3 pairs of legs ;\nwings ;\nBox 3: any one from:\n"
        "claws of different sizes ;\neyes on stalks ;"
    )
    _refused_with([["1", cell, "2"]], "local_max")


def test_c4_a_heading_that_carries_the_marks_is_refused() -> None:
    """0610_w19_ms_42 6b: the bare header 'gaps 2 and 3, any two from: ;;' was a 2-mark idea."""
    cell = (
        "gap 1: heat OR long-wave / infra-red, radiation ;\ngaps 2 and 3, any two from: ;;\n"
        "paddy fields / rice farming\ndecay / decomposition ;\n"
        "gap 5: sulfur dioxide / nitrogen oxide(s) ;\ngap 6: non-biodegradable / single-use ;"
    )
    _refused_with([["1", cell, "6"]], "local_max")


@pytest.mark.parametrize(
    "cell",
    [
        "put the same volumes ;\nthe final volume adds up to a total of 5 cm\u00b3 ;",
        "table drawn with two columns ;\nfour correct concentrations linked to any four times ;",
    ],
)
def test_c4_a_quantity_is_not_a_cap(cell: str) -> None:
    """0610_m24_ms_52 1b_ii ("a total of 5 cm3") and 0610_s25_ms_61 1a_i ("any four times")."""
    questions, refusals = _parse([["1", cell, "2"]], strict=True)
    assert refusals == []
    assert [p.marks for p in _leaf(questions, "1").answer_points] == [1, 1]


def test_c4_a_plain_pool_line_is_still_a_pool() -> None:
    questions, refusals = _parse([["1", "any two from:\nA ;\nB ;\nC ;", "2"]], strict=True)
    assert refusals == []
    assert [(p.marks, p.is_optional) for p in _leaf(questions, "1").answer_points] == [
        (1, True),
        (1, True),
        (1, True),
    ]


# --- C5: guidance --------------------------------------------------------------


def test_c5_guidance_beside_a_continuation_row_reaches_the_leaf_notes() -> None:
    """0610_s26_ms_41 3a_ii: 'I just to compare with plant A' was dropped."""
    rows = [
        ["1", "to compare with the effect of ringing ;", "1", "A control"],
        ["", "idea two ;", "1", "I just 'to compare with plant A'"],
    ]
    questions, refusals = _parse(rows, strict=True, head=HEAD_G)
    assert refusals == []
    assert _leaf(questions, "1").notes == "A control\nI just 'to compare with plant A'"
    plain, _ = _parse(rows, strict=False, head=HEAD_G)
    assert _leaf(plain, "1").notes == "A control"


def test_c5_the_same_guidance_reprinted_is_kept_once() -> None:
    rows = [["1", "idea one ;", "1", "ignore X"], ["", "idea two ;", "1", "ignore X"]]
    questions, _ = _parse(rows, strict=True, head=HEAD_G)
    assert _leaf(questions, "1").notes == "ignore X"


@pytest.mark.parametrize(
    "guidance",
    [
        "R each additional tick",
        "not awarded in combination with MP 2, 3 or 4",
        "credit only once, i.e. MP2 OR MP3/4",
        "each additional wrong answer cancels one correct",
    ],
)
def test_c5_a_penalty_or_an_exclusion_in_guidance_is_refused(guidance: str) -> None:
    """0610_m22_ms_32 6a_iii, 0610_m26_ms_32 5b_i, 0610_s22_ms_41 6c."""
    rows = [["1", "idea one ;\nidea two ;", "2", guidance]]
    _refused_with(rows, "guidance_rule", head=HEAD_G)


def test_c5_a_penalty_on_a_continuation_row_is_refused_too() -> None:
    rows = [["1", "idea one ;", "1", ""], ["", "idea two ;", "1", "R each additional tick"]]
    _refused_with(rows, "guidance_rule", head=HEAD_G)


def test_c5_ordinary_guidance_still_parses_into_notes() -> None:
    rows = [["1", "idea one ;\nidea two ;", "2", "accept any order"]]
    questions, refusals = _parse(rows, strict=True, head=HEAD_G)
    assert refusals == []
    assert _leaf(questions, "1").notes == "accept any order"


# --- C8: a heading or label in the wrong idea ----------------------------------


def test_c8_an_idea_that_starts_with_a_slash_or_comma_is_refused() -> None:
    """0610_w25_ms_33 4b_i."""
    _refused_with([["1", "acrosome ;\n/ propulsion ;", "2"]], "label_slide")


def test_c8_a_note_that_became_its_own_mark_is_refused() -> None:
    """0610_w25_ms_33 4b_i: '(needed to penetrate egg)' scored as a mark."""
    _refused_with([["1", "contains enzymes ;\n(needed to penetrate egg) ;", "2"]], "label_slide")


def test_c8_a_heading_that_slid_into_the_previous_idea_is_refused() -> None:
    """5070_s22_ms_42 4b_ii: 'hydrogen' ended M2 instead of heading M3."""
    cell = (
        "oxygen\nM1 glowing splint (1)\nM2 relights (1)\n"
        "hydrogen\nM3 burning splint (1)\nM4 pop (1)"
    )
    _refused_with([["1", cell, "4"]], "label_slide")


def test_c8_a_clean_numbered_cell_is_unchanged() -> None:
    cell = "M1 glowing splint\nM2 relights\nM3 burning splint\nM4 pop"
    questions, refusals = _parse([["1", cell, "4"]], strict=True)
    assert refusals == []
    assert [p.marks for p in _leaf(questions, "1").answer_points] == [1, 1, 1, 1]


def test_c8_a_fraction_numerator_that_starts_an_idea_is_not_a_slid_label() -> None:
    """5070_w22_ms_22 4c: the 28 on top of "x 100" belongs to its idea."""
    cell = "relative molecular mass = 132 (1)\n28\n\u00d7 100 OR 21% (1)"
    questions, refusals = _parse([["1", cell, "2"]], strict=True)
    assert refusals == []
    assert [p.marks for p in _leaf(questions, "1").answer_points] == [1, 1]


def test_c8_a_denominator_that_slid_into_the_next_idea_is_refused() -> None:
    """5070_w22_ms_22 4c: the 132 under the fraction opens the idea of 21.2."""
    cell = "relative molecular mass = 132 (1)\n28\n\u00d7 100 OR 21% (1)\n132\n21.2 (1)"
    _refused_with([["1", cell, "3"]], "label_slide")


def test_c8_a_subscript_line_that_started_the_next_idea_is_refused() -> None:
    """5070_s24_ms_22 8e: 'E - CO (1)' lost its 2 to the start of the next idea."""
    cell = "E \u2013 CO (1)\n2\nF \u2013 H O (1)\n2"
    _refused_with([["1", cell, "2"]], "label_slide")


def test_c4_a_lower_case_or_line_between_pairs_is_a_bare_or() -> None:
    """0610_w20_ms_62 1d_i: 'hydrogencarbonate / yellow' OR 'limewater / cloudy', 2 marks."""
    cell = "hydrogencarbonate ;\nyellow ;\nor\nlimewater ;\ncloudy ;"
    _refused_with([["1", cell, "2"]], "bare_or")


# --- C1 and C2: ticks and grids --------------------------------------------------


@pytest.mark.parametrize("glyph", ["✓", "✗", "Π", "Ο", "�", ""])  # noqa: RUF001
def test_c1_a_tick_or_an_unreadable_glyph_in_an_answer_is_refused(glyph: str) -> None:
    """0610_w22_ms_32 2b and 8: ticks stored as a Greek capital Pi, a cross as an Omicron."""
    _refused_with([["1", f"diffusion {glyph}\nosmosis {glyph} {glyph}\n;;", "2"]], "table_cells")


def test_c2_an_answer_grid_read_as_extra_columns_is_refused() -> None:
    """0610_s19_ms_32 4a: name | letter | function became 'cervix D'."""
    rows = [
        ["1", "amniotic sac", "E", "1"],
        ["", "cervix", "D", "1"],
        ["", "umbilical cord", "F", "1"],
    ]
    _refused_with(rows, "table_cells", head=[*WIDE_HEAD[:1], "Answer", "", "Marks"])


def test_c2_a_row_label_in_the_question_column_is_kept_and_the_leaf_refused() -> None:
    """5070_w19_ms_31 2a: 'Test 1' .. 'Test 6' printed beside their observations were dropped."""
    rows = [
        ["2(a)", "", "16"],
        ["Test 1", "bubbles (1)\ngas pops with a lighted splint (1)", ""],
        ["Test 2", "white ppt (1)\ninsoluble in excess (1)", ""],
    ]
    _, refusals = _parse(rows, strict=True)
    [refusal] = refusals
    assert refusal.reason == "table_cells"
    assert "Test 1: bubbles (1)" in refusal.text
    assert "Test 2: white ppt (1)" in refusal.text


def test_c2_a_single_answer_cell_in_a_wide_table_is_not_a_grid() -> None:
    rows = [["1", "an ordinary answer ;", "", "1"], ["2", "another answer ;", "", "1"]]
    questions, refusals = _parse(rows, strict=True, head=["Question", "Answer", "", "Marks"])
    assert refusals == []
    assert len(questions) == 2


def test_c2_a_label_printed_one_slot_right_is_not_an_answer_cell() -> None:
    """0610_s21_ms_41 1a_i: a sparse table shifts a row's label right; that is not a grid."""
    rows = [
        ["1(a)(i)", "an ordinary answer ;", "", "", "2", ""],
        ["", "1(a)(ii)", "another answer ;", "", "", "1"],
    ]
    questions, refusals = _parse(
        rows, strict=True, head=["Question", "Answer", "", "", "Marks", ""]
    )
    assert refusals == []
    assert [p.point for p in _leaf(questions, "1a_ii").answer_points] == ["another answer ;"]


def test_c2_an_embedded_answer_table_refuses_the_leaf_it_sits_under() -> None:
    """0610_w25_ms_51: a headerless table under an answer row is the answer's table."""
    parser = DeterministicMarkSchemeParser()
    refusals: list[StructureRefusal] = []
    embedded = [["P", "meiosis"], ["Q", "mitosis"]]
    questions = parser._parse_theory_tables(
        [[HEAD, ["1", "complete the table", "2"]], embedded, [HEAD, ["2", "idea ;", "1"]]],
        refusals=refusals,
        strict_shapes=True,
    )
    assert [(r.question_id, r.reason) for r in refusals] == [("1", "table_cells")]
    assert [q.id for q in questions] == ["2"]


def test_the_grid_mark_never_reaches_a_refusal_or_a_point() -> None:
    rows = [["1", "amniotic sac", "E", "1"], ["", "cervix", "D", "1"]]
    _, refusals = _parse(rows, strict=True, head=["Question", "Answer", "", "Marks"])
    assert refusals
    assert all(GRID_MARK not in r.text and GRID_MARK not in (r.guidance or "") for r in refusals)


# --- flag off: unchanged ------------------------------------------------------


@pytest.mark.parametrize(
    "rows",
    [
        [["1", "process 1\nprocess 2\nprocess 3", "3"]],
        [["1", "Box 2: any one from:\nA ;\nB ;\nBox 3: any one from:\nC ;\nD ;", "2"]],
        [["1", "diffusion Π\nosmosis Π Π\n;;", "2"]],
        [["1", "acrosome ;\n/ propulsion ;", "2"]],
    ],
)
def test_without_the_flag_the_cells_parse_as_they_always_did(rows: list[list[str]]) -> None:
    questions, refusals = _parse(rows, strict=False)
    assert refusals == []
    assert _leaf(questions, "1").answer_points


# --- emphasis -> underlined_required ---------------------------------------------


def test_only_the_emphasised_words_of_an_answer_are_required() -> None:
    """Bold labels, numbers and "OR"/"and" are notation: only a word of the answer is required."""
    rows = [HEAD, ["1", "M1 binds to the active site and OR denatures it ;", "1"]]
    runs = ("M1", "active site", "and", "OR", "E", "3", "denatures")
    table = ExtractedTable(page=1, rows=rows, underlined=[[(), (), ()], [(), runs, ()]])
    questions = DeterministicMarkSchemeParser()._parse_theory_tables(
        [rows], strict_shapes=True, extracted=[table]
    )
    [point] = _leaf(questions, "1").answer_points
    assert point.underlined_required == ["active site", "denatures"]


def test_the_printed_mark_marker_is_not_part_of_the_point_text() -> None:
    """5070_w25_ms_22 4a_i: "M1 random (arrangement) (1)" reads "M1 random (arrangement)"."""
    cell = "M1 random (arrangement) (1)\nM2 (molecules are spread) far apart (1)"
    questions, refusals = _parse([["1", cell, "2"]], strict=True, strip_marks=True)
    assert refusals == []
    texts = [p.point for p in _leaf(questions, "1").answer_points]
    assert texts == ["M1 random (arrangement)", "M2 (molecules are spread) far apart"]
    plain, _ = _parse([["1", cell, "2"]], strict=False)
    assert _leaf(plain, "1").answer_points[0].point.endswith("(1)")


def test_a_trailing_figure_label_is_kept_unless_the_subject_prints_mark_markers() -> None:
    """0610_w22_ms_42 2d: "... of stomach (3)" names region 3 of the figure."""
    rows = [["1", "oesophagus (2)", "1"], ["", "small intestine (5)", "1"]]
    kept, _ = _parse(rows, strict=True)
    assert [p.point for p in _leaf(kept, "1").answer_points] == [
        "oesophagus (2)",
        "small intestine (5)",
    ]


def test_5070_and_0620_print_a_marker_after_each_mark() -> None:
    """0620_w23_ms_42 2b: "M1 (high) density (1)" (#559)."""
    assert get_profile("5070").strips_printed_mark_markers is True
    assert get_profile("0620").strips_printed_mark_markers is True
    assert get_profile("0610").strips_printed_mark_markers is False


@pytest.mark.parametrize(("code", "text"), [("0610", "stomach (3)"), ("5070", "stomach")])
def test_the_profile_decides_whether_a_trailing_number_is_a_marker(
    monkeypatch: pytest.MonkeyPatch, code: str, text: str
) -> None:
    rows = [["1", "stomach (3)", "1"]]
    pages = [_fake_page(), _fake_page(), _fake_page(tables=[_table(*rows)])]
    _, kept, refusals = parse_with_refusals(_scheme_pdf(monkeypatch, pages, code))
    assert refusals == []
    assert kept[0].answer_points[0].point == text


# --- a refused node that turns out to be a stem -----------------------------------

_PREAMBLE = (
    "In parts (i)\u2013(viii) correct answer always scores mark\n"
    "In parts (i)\u2013(vii) answers to 3 sf \u2013 penalise only once\nECF throughout"
)


def _stem_rows(first_part: str) -> list[list[str]]:
    return [
        ["5(d)", _PREAMBLE, ""],  # no mark is printed beside a stem's preamble
        ["5(d)(i)", first_part, "1"],
        ["5(d)(ii)", "24.4 / 1000 = 0.0244 (moles)", "1"],
        ["5(d)(iii)", "0.0976 (moles)", "1"],
        ["5(e)", "bleach", "1"],
    ]


def test_a_stem_whose_preamble_states_a_rule_keeps_every_part() -> None:
    """5070_s19_ms_41 5(d): the preamble was refused as a 1-mark leaf and its parts vanished."""
    questions, refusals = _parse(_stem_rows("titration"), strict=True)
    assert refusals == []
    stem = _leaf(questions, "5d")
    assert [part.id for part in stem.parts] == ["5d_i", "5d_ii", "5d_iii"]
    assert stem.answer_points == []
    assert stem.marks == 0
    assert "penalise only once" in (stem.notes or "")
    assert _leaf(questions, "5e").answer_points[0].point == "bleach"


def test_a_stem_keeps_the_parts_that_follow_a_refused_part() -> None:
    """5d_i is a grid and is refused on its own; 5d_ii and the rest are parsed and not lost."""
    questions, refusals = _parse(_stem_rows("titration ✓"), strict=True)
    assert [(r.question_id, r.reason) for r in refusals] == [("5d_i", "table_cells")]
    stem = _leaf(questions, "5d")
    assert [part.id for part in stem.parts] == ["5d_ii", "5d_iii"]
    assert stem.answer_points == []


def test_a_stem_with_a_preamble_is_unchanged_without_the_flag() -> None:
    questions, refusals = _parse(_stem_rows("titration"), strict=False)
    assert refusals == []
    stem = _leaf(questions, "5d")
    assert [part.id for part in stem.parts] == ["5d_i", "5d_ii", "5d_iii"]
    assert [p.point for p in stem.answer_points] == [_PREAMBLE]


def test_a_leaf_with_no_parts_is_still_refused_for_its_rule() -> None:
    """The rule still applies to a leaf: only a node that gains parts is a stem."""
    rows = [["5(d)", _PREAMBLE, ""], ["5(e)", "bleach", "1"]]
    questions, refusals = _parse(rows, strict=True)
    assert [(r.question_id, r.reason) for r in refusals] == [("5d", "guidance_rule")]
    assert _leaf(questions, "5e").marks == 1


def test_a_stem_that_gains_parts_does_not_raise_for_a_live_upload() -> None:
    """With ``refusals=None`` a refused leaf raises; a stem is not a refused leaf."""
    rows = [HEAD, *_stem_rows("titration")]
    questions = DeterministicMarkSchemeParser()._parse_theory_tables([rows], strict_shapes=True)
    assert [part.id for part in _leaf(questions, "5d").parts] == ["5d_i", "5d_ii", "5d_iii"]


def test_a_refused_leaf_that_prints_a_mark_keeps_the_parts_after_it() -> None:
    """0610_s19_ms_42 prints 4(a) for 4(a)(i): a 3-mark answer, refused, with 4(a)(ii) after it."""
    rows = [
        ["4(a)", "titration ✓", "3"],
        ["4(a)(ii)", "brain and spinal cord (only) ;", "1"],
        ["4(b)", "automatic", "1"],
    ]
    questions, refusals = _parse(rows, strict=True)
    assert [(r.question_id, r.parent_id, r.marks) for r in refusals] == [("4a", "4", 3)]
    assert [q.id for q in questions[0].parts] == ["4a_ii", "4b"]
    plain, plain_refusals = _parse(rows, strict=False)
    assert plain_refusals == []


def _leaf_ids(questions: list[Question]) -> set[str]:
    return {
        leaf for q in questions for leaf in ([q.id] if not q.parts else sorted(_leaf_ids(q.parts)))
    }


@pytest.mark.parametrize(
    "rows",
    [
        _stem_rows("titration"),
        _stem_rows("titration ✓"),
        [["4(a)", "titration ✓", "3"], ["4(a)(ii)", "brain ;", "1"], ["4(b)", "automatic", "1"]],
        [["1", "process 1\nprocess 2\nprocess 3", "3"], ["2", "x", "1"]],
        [["1(a)", "a ;", "1"], ["1(b)", "b ✓", "1"], ["2", "c", "1"]],
    ],
)
def test_every_leaf_read_without_the_flag_is_parsed_or_refused_with_it(
    rows: list[list[str]],
) -> None:
    """The replay invariant: the flag may refuse a leaf, never make one disappear."""
    plain, _ = _parse(rows, strict=False)
    strict, refusals = _parse(rows, strict=True)
    gone = _leaf_ids(plain) - _leaf_ids(strict) - {r.question_id for r in refusals}
    assert gone == set()


# --- a point with nothing to mark against ------------------------------------------


@pytest.mark.parametrize(
    ("cell", "marks", "guidance"),
    [
        (";;;", "3", "one mark for each correct label"),  # 0610_s25_ms_32 5a
        (";;", "2", "3 correct = 2 marks"),  # 0610_m25_ms_32 3b_i
    ],
)
def test_a_point_with_no_letter_or_digit_is_refused(cell: str, marks: str, guidance: str) -> None:
    """A labelled diagram prints only its mark separators: there is nothing to mark against."""
    _refused_with([["5(a)", cell, marks, guidance]], "other", head=HEAD_G)


def test_a_point_with_a_word_before_its_mark_separators_is_kept() -> None:
    questions, refusals = _parse([["1", "nucleus ;;", "2"]], strict=True)
    assert refusals == []
    assert _leaf(questions, "1").answer_points[0].point.startswith("nucleus")


def test_the_codes_this_flag_adds_are_listed_in_one_place() -> None:
    """Another module that words each reason (``REASON_PLAIN`` of the AI read) mirrors this set.

    A reason that exists here and has no wording there fails that module's own test, so a new
    code must be added to ``STRICT_SCIENCE_REASONS`` and ``REFUSAL_REASONS`` together.
    """
    from lemely.io.det.refusals import STRICT_SCIENCE_REASONS

    assert {
        "table_cells",
        "guidance_rule",
        "unmarked_rows",
        "label_slide",
    } == STRICT_SCIENCE_REASONS
    assert STRICT_SCIENCE_REASONS <= REFUSAL_REASONS
    for rows, head in [
        ([["1", "x ✓", "1"]], HEAD),
        ([["1", "process 1\nprocess 2\nprocess 3", "3"]], HEAD),
        ([["1", "acrosome ;\n/ propulsion ;", "2"]], HEAD),
        ([["1", "a", "1", "R each additional tick"]], HEAD_G),
        ([["1", ";;", "2"]], HEAD),
    ]:
        _, refusals = _parse(rows, strict=True, head=head)
        assert refusals
        assert {r.reason for r in refusals} <= REFUSAL_REASONS


# --- underlined_required: runs belong to the row they were printed in -----------------


def _required(rows: list[list[str]], runs_by_row: list[tuple[str, ...]]) -> list[list[list[str]]]:
    """The ``underlined_required`` of each point of each leaf, in order (rows have no head)."""
    full = [HEAD, *rows]
    underlined = [[(), (), ()], *[[(), runs, ()] for runs in runs_by_row]]
    table = ExtractedTable(page=1, rows=full, underlined=underlined)
    questions = DeterministicMarkSchemeParser()._parse_theory_tables(
        [full], strict_shapes=True, extracted=[table]
    )
    out: list[list[list[str]]] = []

    def walk(items: list[Question]) -> None:
        for q in items:
            if q.parts:
                walk(q.parts)
            else:
                out.append([p.underlined_required for p in q.answer_points])

    walk(questions)
    return out


@pytest.mark.parametrize(
    ("cell", "run"),
    [
        ("3 (physical digestion) increases surface area", "ase"),  # 0610_s24_ms_42 4c_ii
        ("3 walls one cell thick", "all"),  # 0610_m26_ms_42 3a_iii
        ("nitrate (ions)", "ate"),  # 0610_s20_ms_42 6b_i
    ],
)
def test_a_run_inside_a_word_is_not_a_required_word(cell: str, run: str) -> None:
    assert _required([["1", cell, "1"]], [(run,)]) == [[[]]]


def test_a_run_at_the_start_of_a_word_is_required() -> None:
    assert _required([["1", "the enzymes denature", "1"]], [("enzyme",)]) == [[["enzyme"]]]


def test_a_run_belongs_only_to_the_points_of_its_own_row() -> None:
    """0610_m26_ms_42 3a_iii: "all" was required in every point of the leaf."""
    rows = [["1", "cell wall ; permeable", "1"], ["", "walls thin ; permeable to gases", "1"]]
    assert _required(rows, [("permeable",), ()]) == [[["permeable"], []]]


def test_a_run_that_two_ideas_of_one_row_hold_is_not_attached_to_either() -> None:
    """The extraction cannot say which idea it was underlined in, so none is required."""
    cell = "enzyme binds substrate ;\nenzyme is denatured ;\nactive site ;"
    assert _required([["1", cell, "3"]], [("enzyme", "active site")]) == [[[], [], ["active site"]]]


def test_a_cell_text_printed_twice_with_different_underlines_gives_neither_its_runs() -> None:
    from lemely.io.det.parser import _rebuilt_cell_facts

    rows = [HEAD, ["1", "water ;", "1"], ["2", "water ;", "1"]]
    table = ExtractedTable(
        page=1, rows=rows, underlined=[[(), (), ()], [(), ("water",), ()], [(), (), ()]]
    )
    assert _rebuilt_cell_facts([table])[1] == {}
    same = ExtractedTable(
        page=1, rows=rows, underlined=[[(), (), ()], [(), ("water",), ()], [(), ("water",), ()]]
    )
    assert _rebuilt_cell_facts([same])[1] == {"water ;": ("water",)}


# --- a heading is a label that slid, not a cap ----------------------------------------


def test_c8_a_heading_printed_after_an_idea_is_a_label_slide_not_a_cap() -> None:
    """5070_s24_ms_32 2a_i: "conclusions:" ended M2 and the AI read rejects local_max for it."""
    cell = (
        "observations:\nM1 effervescence / fizzing / bubbles\nM2 (gas) turns limewater milky\n"
        "conclusions:\nM3 carbon dioxide formed\nM4 (contains) carbonate / CO3 (ions)"
    )
    _refused_with([["1", cell, "4"]], "label_slide")


def test_c8_a_mark_line_that_ends_in_a_colon_is_not_a_heading() -> None:
    """5070_s24_ms_42 2a_i: "M1 13.5°C at 120 seconds:" is an answer, read as before."""
    cell = (
        "M1 13.5°C at 120 seconds:\nM2 15.0°C at 300 seconds:\n"
        "M3 both values expressed to nearest 0.5"
    )
    questions, refusals = _parse([["1", cell, "3"]], strict=True)
    assert refusals == []
    assert [p.marks for p in _leaf(questions, "1").answer_points] == [1, 1, 1]


# --- one label printed on two cells -----------------------------------------------------


def test_a_label_printed_twice_gives_two_refusals_in_print_order() -> None:
    """5070_s19_ms_41 3a: a splice keys them by (id, position), as ``StructureRefusal`` says."""
    rows = [
        ["3(a)", "A = ethanol ✓", "2"],
        ["3(a)", "Reagent Observations ✓", "3"],
        ["3(b)", "x", "1"],
    ]
    _, refusals = _parse(rows, strict=True)
    assert [(r.question_id, r.marks) for r in refusals] == [("3a", 2), ("3a", 3)]


# --- a missing ";" must not merge two numbered points into one -------------------------------

_MS_IN = Path(os.environ.get("LEMELY_L8_MS_IN", "/home/sico/.cache/lemely-synth/scratch/l8/ms-in"))
_NUMBERED_POOL = "any two from:\n1 first idea ;\n2 second idea ;\n3 third idea ;\n4 fourth idea ;"


def test_numbered_points_that_each_end_in_a_semicolon_are_parsed_one_by_one() -> None:
    questions, refusals = _parse([["1", _NUMBERED_POOL, "2"]], strict=True)
    assert refusals == []
    assert [p.point for p in _leaf(questions, "1").answer_points] == [
        "1 first idea",
        "2 second idea",
        "3 third idea",
        "4 fourth idea",
    ]


def test_a_numbered_point_that_swallows_the_next_one_is_split_at_the_number_or_refused() -> None:
    """0610_s22_ms_43 4b: no ";" after point 6, so 6 and 7 were one point: a student who gives both
    ideas among the six was marked as if they had given one. A list the sections reader can prove
    (every line a numbered point, the cap printed) is read point by point under that cap."""
    cell = "any two from:\n1 first idea ;\n2 second idea\n3 third idea ;\n4 fourth idea ;"
    questions, refusals = _parse([["1", cell, "2"]], strict=True)
    assert refusals == []
    leaf = _leaf(questions, "1")
    assert [p.point for p in leaf.answer_points] == [
        "1 first idea",
        "2 second idea",
        "3 third idea",
        "4 fourth idea",
    ]
    assert leaf.scoring_rule is not None
    assert leaf.scoring_rule.root.cap == 2


def test_the_next_number_in_a_later_line_of_a_bracket_marked_list_is_refused_too() -> None:
    cell = "any two from:\n1 first idea (1)\n2 second idea\n3 third idea (1)\n4 fourth idea (1)"
    _refused_with([["1", cell, "2"]], "other")


@pytest.mark.parametrize(
    "cell",
    [
        # a number inside a line is not the next point's number
        "any two from:\n1 amount is 2 x 10 mol ;\n2 volume is 1 mole of gas ;\n3 third idea ;",
        "any two from:\n1 the ratio is 1 : 2\nand 3 times more ;\n2 second idea ;\n3 third idea ;",
        # a later line that starts with a number which is not the next one
        "any two from:\n1 mass of the sample is\n5 g ;\n2 second idea ;\n3 third idea ;",
        # points that are not numbered at all
        "any two from:\nfirst idea ;\n1 mole of gas ;\n2 moles of liquid ;\nfourth idea ;",
    ],
)
def test_a_number_that_is_not_the_next_point_opening_a_line_is_not_refused(cell: str) -> None:
    questions, refusals = _parse([["1", cell, "2"]], strict=True)
    assert refusals == []
    assert len(_leaf(questions, "1").answer_points) >= 3


def test_numbered_points_with_a_missing_semicolon_are_unchanged_without_the_flag() -> None:
    cell = "any two from:\n1 first idea ;\n2 second idea\n3 third idea ;\n4 fourth idea ;"
    questions, refusals = _parse([["1", cell, "2"]], strict=False)
    assert refusals == []
    assert len(_leaf(questions, "1").answer_points) == 3


def test_0610_s22_ms_43_question_4b_keeps_points_six_and_seven_apart() -> None:
    """The real scheme: "any six from:" over twelve numbered points, ";" omitted after the sixth."""
    pdf = _MS_IN / "0610_s22_ms_43.pdf"
    if not pdf.exists():
        pytest.skip(f"{pdf.name} is not staged in {_MS_IN}")
    _, questions, refusals = parse_with_refusals(pdf)
    if "4b" in {r.question_id for r in refusals}:  # a refusal is as safe: nothing is mis-marked
        return
    leaf = _leaf(questions, "4b")
    points = [p.point for p in leaf.answer_points]
    assert len(points) == 12
    assert not any("6 Q is one cell" in p and "7 Q is site" in p for p in points)
    assert leaf.scoring_rule is not None
    assert leaf.scoring_rule.root.cap == 6
