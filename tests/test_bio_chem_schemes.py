"""Biology (0610) and Chemistry (5070) mark-scheme layouts, from real scheme pages.

Every table below is copied from what pdfplumber returns for the named scheme
page (text shortened, cell positions exact). CAIE science schemes mix table
widths inside one PDF, so the marks column sits at a different index from
table to table.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lemely.core.loose_schemas import (
    AnswerPoint,
    MarkScheme,
    MarkSchemeMetadata,
    PaperType,
    Question,
    QuestionType,
    SchemeFormat,
    SessionMonth,
)
from lemely.core.scoring_rules import evaluate_scoring_rule
from lemely.io.correction_ai import _group_capped_total
from lemely.io.det import DeterministicMarkSchemeParser, reconcile
from lemely.io.det.parser import _hoist_marks_printed_above_label
from lemely.runtime.config import DetParserSettings
from lemely.runtime.errors import ParseError

Table = list[list[str | None]]

# 5070_s21_ms_21 page 6: a 3-column table followed by a sparse 9-column table.
CHEM_DENSE_3: Table = [
    ["", "", ""],
    ["Question", "Answer", "Marks"],
    ["2(f)(i)", "volume increases\nAND\nparticles move faster", "1"],
    ["2(f)(ii)", "volume decreases\nAND\nparticles closer together", "1"],
    ["2(f)(iii)", "moles = 21 / 24 OR 0.875 (1)\nmass = 18 (g) (1)", "2"],
]
CHEM_SPARSE_9: Table = [
    ["", "", "", "", "", "", "", "", ""],
    ["", "Question", "", "", "Answer", "", "", "Marks", ""],
    ["", "", "", "", "", "", "", "", ""],
    ["3(a)(i)", None, None, "fractional distillation", None, None, "1", None, None],
    ["3(a)(ii)", None, None, "Any one from:\ndiesel - fuel", None, None, "1", None, None],
    [
        "3(a)(iii)",
        None,
        None,
        "cracking / heating strongly (1)\nlarge hydrocarbons broken down (1)",
        None,
        None,
        "2",
        None,
        None,
    ],
]
# 5070_s21_ms_21 page 7: a sparse 8-column table, marks one slot further left.
CHEM_SPARSE_8: Table = [
    ["", "", "", "", "", "", "", ""],
    ["", "Question", "", "Answer", "", "", "Marks", ""],
    ["4(a)", None, "Any two from:\nhigh melting point (1)\nhard (1)", None, None, "2", None, None],
]

# 0610_m19_ms_32 page 4: Question / Answer / Marks / Guidance, marks NOT last.
BIO_DENSE_4: Table = [
    ["", "", "", ""],
    ["Question", "Answer", "Marks", "Guidance"],
    ["1(a)", "protein ;\ncarbohydrate ;\nminerals (ions) ;\nwater ;", "3", ""],
    ["1(b)", "diet has little fibre\nconstipation diet high in protein\n;;;;", "4", "A roughage"],
]
# 0610_m19_ms_32 page 5: the same four columns spread over 12 sparse slots.
BIO_SPARSE_12: Table = [
    [""] * 12,
    ["", "Question", "", "", "Answer", "", "", "Marks", "", "", "Guidance", ""],
    [""] * 12,
    ["3(a)", None, None, "pupil drawn smaller ;", None, None, "1", None, None, "", None, None],
    [
        "3(b)(i)",
        None,
        None,
        "receptor\nrelay\nneurone ;;;",
        None,
        None,
        "3",
        None,
        None,
        "2 correct = 1 mark",
        None,
        None,
    ],
    ["3(b)(ii)", None, None, "synapse ;", None, None, "1", None, None, "", None, None],
]


def _leaves(questions: list[Question]) -> dict[str, Question]:
    out: dict[str, Question] = {}
    for q in questions:
        if q.parts:
            out.update(_leaves(q.parts))
        else:
            out[q.id] = q
    return out


def _parse(*tables: Table) -> dict[str, Question]:
    return _leaves(DeterministicMarkSchemeParser()._parse_theory_tables(list(tables)))


def _parse_without_rules(*tables: Table) -> dict[str, Question]:
    parser = DeterministicMarkSchemeParser(DetParserSettings(emit_scoring_rules=False))
    return _leaves(parser._parse_theory_tables(list(tables)))


def _no_minted_marks(leaves: dict[str, Question]) -> bool:
    return not any(p.marks_defaulted for q in leaves.values() for p in q.answer_points)


def test_chemistry_mixed_table_widths_read_each_tables_own_marks_column() -> None:
    leaves = _parse(CHEM_DENSE_3, CHEM_SPARSE_9, CHEM_SPARSE_8)

    assert {k: q.marks for k, q in leaves.items()} == {
        "2f_i": 1,
        "2f_ii": 1,
        "2f_iii": 2,
        "3a_i": 1,
        "3a_ii": 1,
        "3a_iii": 2,
        "4a": 2,
    }
    assert _no_minted_marks(leaves)


def test_printed_tariff_does_not_leak_into_answer_text() -> None:
    leaves = _parse(CHEM_DENSE_3, CHEM_SPARSE_9)

    assert [(p.point, p.marks) for p in leaves["2f_iii"].answer_points] == [
        ("moles = 21 / 24 OR 0.875", 1),
        ("mass = 18 (g)", 1),
    ]


def test_biology_marks_before_guidance_dense_and_sparse() -> None:
    leaves = _parse(BIO_DENSE_4, BIO_SPARSE_12)

    assert {k: q.marks for k, q in leaves.items()} == {
        "1a": 3,
        "1b": 4,
        "3a": 1,
        "3b_i": 3,
        "3b_ii": 1,
    }
    assert _no_minted_marks(leaves)
    assert [p.point for p in leaves["1a"].answer_points][-1] == "water"


def test_guidance_right_of_marks_is_kept_as_notes_not_answer_text() -> None:
    leaves = _parse(BIO_DENSE_4, BIO_SPARSE_12)

    assert leaves["1b"].notes == "A roughage"
    assert "roughage" not in leaves["1b"].answer_points[0].point
    assert leaves["3b_i"].notes == "2 correct = 1 mark"


def test_question_stack_continues_across_tables_of_different_width() -> None:
    # Characterisation: passes before the per-table layouts too; it pins a
    # behaviour a per-table rewrite can break (a draft of this one did).
    continuation: Table = [
        ["", "", ""],
        ["Question", "Answer", "Marks"],
        ["3(b)", "alkene", "1"],
    ]
    questions = DeterministicMarkSchemeParser()._parse_theory_tables([CHEM_SPARSE_9, continuation])

    assert [q.id for q in questions] == ["3"]
    assert [p.id for p in questions[0].parts] == ["3a", "3b"]


def test_headerless_table_of_unshared_width_is_not_read_for_marks() -> None:
    # Characterisation: passes before the per-table layouts too; it pins a
    # behaviour a per-table rewrite can break (a draft of this one did).
    # 0580_m21_ms_12: a 2-column answer table embedded between scheme tables.
    # Its numbers are answer data; reading them as marks would mint marks.
    embedded: Table = [["3", "7"], ["4", "9"]]

    scheme = CHEM_SPARSE_9[:5]  # ends on a one-mark answer
    with_table = _parse(scheme, embedded)
    without = _parse(scheme)

    assert {k: q.marks for k, q in with_table.items()} == {k: q.marks for k, q in without.items()}
    assert _no_minted_marks(with_table)


def test_unmarked_rows_under_a_whole_answer_tariff_become_one_mark_points() -> None:
    # 5070_s19_ms_31 pages 5-6: question 2 prints its tariff beside the first
    # row; the rows below have an EMPTY marks cell and print "(1)" beside each
    # creditable idea. Marking is all-or-nothing per point, so every idea must
    # be its own 1-mark point, never one point worth the whole tariff.
    first: Table = [
        ["", "Question", "", "", "Answer", "", "", "Marks", ""],
        [
            "2",
            "",
            "",
            "R (test 1)\n(a) white ppt (1)\n(b) soluble in excess (1)",
            "",
            "",
            "5",
            "",
            "",
        ],
        ["", "", "", "R (test 2)\n(a) white ppt (1)", "", "", "", "", ""],
        ["", "", "", "R (test 3)\n(a) no reaction (1)", "", "", "", "", ""],
    ]
    second: Table = [
        ["Question", "Answer", "Marks"],
        ["2", "S (test 2)\n(a) effervescence (1)", ""],
        ["", "Conclusions\nR is zinc sulfate (1)\nThe anion in S is chloride (1)", "2"],
    ]

    leaf = _parse(first, second)["2"]

    assert leaf.marks == 7
    assert [p.marks for p in leaf.answer_points] == [1] * 7
    assert not any(p.marks_defaulted or p.is_optional for p in leaf.answer_points)
    assert "no reaction" in leaf.answer_points[3].point
    assert "effervescence" in leaf.answer_points[4].point
    assert len({p.id for p in leaf.answer_points}) == 7


def test_whole_answer_tariff_that_cannot_be_split_rejects_the_scheme() -> None:
    # Same shape, but the folded rows carry no per-idea marker: the 4 marks
    # cannot be attributed to ideas, and one 0-or-4 point would mis-mark.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["1(a)", "white precipitate", "4"],
        ["", "dissolves in excess", ""],
        ["", "colourless solution", ""],
        ["1(b)", "blue", "1"],
    ]

    with pytest.raises(ParseError, match="1a"):
        _parse(table)


def test_graded_sub_tariffs_inside_one_cell_reject_the_scheme() -> None:
    # 5070_s19_ms_31 1(a): "Measurements (1) ... Accuracy (6) ... Concordance (3)".
    # The (6) is a graded scale, not six ideas; it cannot be a 0-or-6 point.
    table: Table = [
        ["Question", "Answer", "Marks"],
        [
            "1(a)",
            "Titration\nMeasurements (1)\nTitres (1)\nAccuracy (6)\n3 marks for a titre "
            "within 0.2 cm3\nConcordance (3)\nAverage (1)",
            "12",
        ],
    ]

    with pytest.raises(ParseError, match="1a"):
        _parse(table)


def test_row_shifted_one_slot_right_inside_a_table_keeps_its_label_and_mark() -> None:
    # 0610_s20_ms_41 page 9: pdfplumber puts some rows' question label and
    # mark one slot right of the rest of the SAME table.
    table: Table = [
        ["Question", "", "", "Answer", "", "", "Marks", "", ""],
        ["3(a)(i)", "", "", "", "any three from:\nglucose ;\nstarch ;\nprotein ;", "", "3", "", ""],
        ["", "3(a)(ii)", "", "", "idea that Benedict's is a test for sugar ;", "", "", "1", ""],
        ["", "3(c)(i)", "", "", "chloride ;", "", "", "1", ""],
    ]

    leaves = _parse(table)

    assert {key: leaf.marks for key, leaf in leaves.items()} == {
        "3a_i": 3,
        "3a_ii": 1,
        "3c_i": 1,
    }
    assert _no_minted_marks(leaves)


def test_header_spelled_mark_and_spaced_labels_are_read() -> None:
    # 0610_w19_ms_63: the header reads "Question | Mark scheme | Mark |
    # Guidance" and labels are printed "2 (a)(i)".
    table: Table = [
        ["Question", "Mark scheme", "Mark", "Guidance"],
        ["2 (a)(i)", "lines: single clear line ;\nsize ;\ndetail ;\nlabel ;", "4", ""],
        ["2 (a)(ii)", "31 (mm) ;\n0.08 ;\nunits ;", "3", "ecf from measurement"],
        ["2 (b)(i)", "5 ;", "1", ""],
    ]

    leaves = _parse(table)

    assert {key: leaf.marks for key, leaf in leaves.items()} == {
        "2a_i": 4,
        "2a_ii": 3,
        "2b_i": 1,
    }
    assert _no_minted_marks(leaves)
    assert leaves["2a_ii"].notes == "ecf from measurement"


def test_shifted_row_in_a_table_with_guidance_keeps_its_label_and_mark() -> None:
    # 0610_s21_ms_41 page 5: 17 slots, Marks header at 13, Guidance at 16.
    blank = [""] * 9
    table: Table = [
        ["Question", "", "", "Answer", *blank, "Marks", "", "", "Guidance"],
        ["1(a)", "", "", "", "any two from:\nnucleus ;\ncell wall ;", *blank[:8], "2", "", "", ""],
        ["", "1(b)(i)", "", "", "prokaryote ;", *blank[:8], "", "1", "", ""],
    ]

    leaves = _parse(table)

    assert {key: leaf.marks for key, leaf in leaves.items()} == {"1a": 2, "1b_i": 1}
    assert _no_minted_marks(leaves)


def test_mark_printed_on_the_row_above_its_label_belongs_to_that_question() -> None:
    # 0610_s21_ms_41 page 6: the tariff cell is extracted one row ABOVE the
    # question label it belongs to.
    table: Table = [
        ["Question", "Answer", "", "", "", "", "Marks", "Guidance"],
        ["1(b)", "", "ribosome ;", "", "", "", "1", ""],
        ["", "", "", "", "", "", "6", ""],
        ["1(c)", "", "total of six from:", "", "", "", "", ""],
        [
            "",
            "",
            "wall ;\ncytoplasm ;\nribosomes ;\nmembrane ;\nDNA ;\nplasmid ;\nno nucleus ;",
            "",
            "",
            "",
            "",
            "",
        ],
    ]

    leaves = _parse(table)

    assert {key: leaf.marks for key, leaf in leaves.items()} == {"1b": 1, "1c": 6}
    assert [p.is_optional for p in leaves["1c"].answer_points] == [True] * 7
    assert _no_minted_marks(leaves)


def test_embedded_numbered_table_is_answer_text_not_new_questions() -> None:
    # 0610_w25_ms_51: a headerless key table under 1(d)(ii) numbers its rows
    # 1, 2, 3; they were read as questions 1-3 and each minted a mark.
    scheme: Table = [
        ["", "Question", "", "", "Answer", "", "", "Marks", "", "", "Guidance", ""],
        ["1(d)(ii)", "", "", "any three differences ;;;", "", "", "3", "", "", "", "", ""],
    ]
    key: Table = [
        ["", "leaf miner fly", "", "black aphid"],
        ["1", "larger", "OR", "smaller"],
        ["2", "shorter antennae", "OR", "longer antennae"],
        ["3", "has wings", "AND", "no wings"],
    ]

    leaves = _parse(scheme, key)

    assert {key_: leaf.marks for key_, leaf in leaves.items()} == {"1d_ii": 3}
    assert _no_minted_marks(leaves)
    assert "longer antennae" in leaves["1d_ii"].answer_points[-1].point


def test_marks_only_rows_under_a_drawn_answer_add_to_the_leaf_tariff() -> None:
    # 0625_s23_ms_33 8(a): the answer is a ray diagram, so the question row and
    # two continuation rows carry "B1" in the printed Marks column and no text.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["8(a)", "", "B1"],
        ["", "", "B1"],
        ["", "", "B1"],
        ["8(b)", "virtual", "B1"],
    ]

    leaves = _parse(table)

    assert {key: leaf.marks for key, leaf in leaves.items()} == {"8a": 3, "8b": 1}


# --- multi-idea points (review C2) -------------------------------------------


def test_semicolon_ideas_matching_the_tariff_become_one_mark_points() -> None:
    # 0610_m19_ms_32 2(a): five ideas, each closed by ";", tariff 5.
    table: Table = [
        ["Question", "Answer", "Marks", "Guidance"],
        ["2(a)", "oxygen ;\nenergy ;\nmuscle ;\nlactic acid ;\ncarbon dioxide ;", "5", ""],
    ]

    leaf = _parse(table)["2a"]

    assert leaf.marks == 5
    assert [p.point for p in leaf.answer_points] == [
        "oxygen",
        "energy",
        "muscle",
        "lactic acid",
        "carbon dioxide",
    ]
    assert [p.marks for p in leaf.answer_points] == [1] * 5
    assert not any(p.is_optional for p in leaf.answer_points)


def test_any_n_from_becomes_a_pool_capped_at_the_tariff_when_marking() -> None:
    # 0610_s21_ms_41 3(a): "any three from:" over five ideas, tariff 3.
    table: Table = [
        ["Question", "Answer", "Marks", "Guidance"],
        ["3(a)", "any three from:\nidea A ;\nidea B ;\nidea C ;\nidea D ;\nidea E ;", "3", ""],
        ["3(b)", "auxin ;", "1", ""],
    ]

    leaves = _parse(table)
    leaf = leaves["3a"]

    assert leaf.marks == 3
    assert [p.marks for p in leaf.answer_points] == [1] * 5
    assert all(p.is_optional for p in leaf.answer_points)
    assert leaf.answer_points[0].point == "idea A"
    # The cap is applied by the existing group machinery the marker uses.
    ids = [p.id for p in leaf.answer_points]
    assert _group_capped_total(leaf, set(ids[:2]))[0] == 2
    assert _group_capped_total(leaf, set(ids))[0] == 3
    assert [p.marks for p in leaves["3b"].answer_points] == [1]


def test_fixed_ideas_before_an_any_n_from_pool_stay_independent() -> None:
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["4", "enzyme named ;\nany two from:\nidea A ;\nidea B ;\nidea C ;", "3"],
    ]

    leaf = _parse(table)["4"]

    assert [(p.marks, p.is_optional) for p in leaf.answer_points] == [
        (1, False),
        (1, True),
        (1, True),
        (1, True),
    ]
    ids = [p.id for p in leaf.answer_points]
    assert _group_capped_total(leaf, set(ids))[0] == 3
    assert _group_capped_total(leaf, set(ids[1:]))[0] == 2


def test_more_ideas_than_marks_are_a_pool_capped_at_the_printed_tariff() -> None:
    # 0610_m19_ms_32 1(a): four creditable answers listed beside a tariff of 3.
    table: Table = [
        ["Question", "Answer", "Marks", "Guidance"],
        ["1(a)", "protein ;\ncarbohydrate ;\nminerals (ions) ;\nwater ;", "3", ""],
    ]

    leaf = _parse(table)["1a"]

    assert leaf.marks == 3
    assert [(p.marks, p.is_optional) for p in leaf.answer_points] == [(1, True)] * 4
    ids = [p.id for p in leaf.answer_points]
    assert _group_capped_total(leaf, set(ids[:1]))[0] == 1
    assert _group_capped_total(leaf, set(ids))[0] == 3


def test_a_max_in_the_cell_that_disagrees_with_the_tariff_rejects_the_scheme() -> None:
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["5(a)", "max 2\nidea A ;\nidea B ;\nidea C ;\nidea D ;", "3"],
    ]

    with pytest.raises(ParseError, match="5a"):
        _parse(table)


def test_fewer_marked_ideas_than_the_tariff_rejects_the_scheme() -> None:
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["5(b)", "idea A ;\nidea B ;\nan idea whose semicolon was lost", "3"],
    ]

    with pytest.raises(ParseError, match="5b"):
        _parse(table)


def test_two_stated_caps_in_one_point_reject_the_scheme() -> None:
    # 0610_s21_ms_41 1(c): "total of six from: similarities, max 3 ...".
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["1(c)", "total of six from:\nmax 3 from:\nA ;\nB ;\nC ;\nD ;\nE ;\nF ;\nG ;", "6"],
    ]

    with pytest.raises(ParseError, match="1c"):
        _parse(table)


def test_numbered_marking_points_become_one_mark_points() -> None:
    # 5070_w24_ms_41 3(b)(iii).
    table: Table = [
        ["Question", "Answer", "Marks"],
        [
            "3(b)(iii)",
            "M1 add (dilute) nitric acid\nM2 add (aqueous) silver nitrate\nM3 observe if white "
            "precipitate produced",
            "3",
        ],
    ]

    leaf = _parse(table)["3b_iii"]

    assert [p.marks for p in leaf.answer_points] == [1, 1, 1]
    assert leaf.answer_points[1].point == "M2 add (aqueous) silver nitrate"


def test_a_single_idea_worth_several_marks_is_left_alone() -> None:
    # 0610_w19_ms_33 6(b)(i): "24 (:1) ;;" is one answer worth 2.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["6(b)(i)", "24 (:1) ;;", "2"],
    ]

    leaf = _parse(table)["6b_i"]

    assert [p.marks for p in leaf.answer_points] == [2]


# --- reconcile gates and the hoist guard (review I1-I3) ----------------------


def _meta(maximum_mark: int) -> MarkSchemeMetadata:
    return MarkSchemeMetadata(
        subject="Chemistry",
        subject_code="5070",
        paper_number=3,
        paper_variant=1,
        session_month=SessionMonth.MAY_JUNE,
        session_year=2021,
        paper_type=PaperType.THEORY_EXTENDED,
        maximum_mark=maximum_mark,
        scheme_format=SchemeFormat.POINT_BASED,
        source_document="5070_s21_ms_31.pdf",
    )


def test_duplicate_leaf_ids_are_rejected_by_default_settings() -> None:
    # 5070_s21_ms_31 prints "2(b)(iii)" twice; the two leaves collapse under
    # (paper_id, question_id) identity.
    assert DetParserSettings().escalate_on_duplicate_leaf_ids is True


def test_a_minted_mark_rejects_the_scheme() -> None:
    minted = Question(
        id="1",
        marks=1,
        type=QuestionType.RECALL,
        answer_points=[AnswerPoint(id="p1", point="x", marks=1, marks_defaulted=True)],
    )

    with pytest.raises(ParseError, match="minted"):
        reconcile.check([minted], _meta(1), source="5070_s21_ms_31")
    reconcile.check([minted], _meta(1), escalate_on_defaulted_marks=False)


def test_a_mark_below_an_unmarked_answer_is_not_moved_to_the_next_question() -> None:
    # The marks-only row sits under 1(b), which has NO mark of its own: it is
    # 1(b)'s tariff printed low in a tall cell, not 1(c)'s printed early.
    rows: Table = [
        ["1(a)", "ribosome", "", "1"],
        ["1(b)", "a long answer", "", ""],
        ["", "", "", "2"],
        ["1(c)", "nucleus", "", ""],
        ["", "", "", "1"],
    ]

    assert _hoist_marks_printed_above_label(rows) == rows


def test_a_mark_above_a_label_whose_block_has_its_own_mark_is_not_moved() -> None:
    table: Table = [
        ["Question", "Answer", "", "", "", "", "Marks", "Guidance"],
        ["1(a)", "", "ribosome", "", "", "", "1", ""],
        ["", "", "", "", "", "", "1", ""],
        ["1(b)", "", "first idea", "", "", "", "", ""],
        ["", "", "second idea", "", "", "", "1", ""],
    ]

    leaves = _parse(table)

    assert leaves["1a"].marks == 2


def test_multiline_marks_cell_preserves_individual_physics_criteria() -> None:
    # 0625_w24_ms_33, pp. 8-9: separate printed criteria share one extracted cell.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["2(b)(i)", "1.6 (cm)\nany indication of correct attempt on graph", "A2\n(C1)"],
        [
            "2(a)",
            "measure the diameter of n loops\nn = 5 or more loops\nmeasurement ÷ n",
            "B1\nB1\nB1",
        ],
    ]

    leaves = _parse(table)
    final_answer = leaves["2b_i"]
    measurement = leaves["2a"]
    assert [(p.marks, p.is_alternative) for p in final_answer.answer_points] == [
        (2, False),
        (1, True),
    ]
    assert [p.marks for p in measurement.answer_points] == [1, 1, 1]
    assert _group_capped_total(final_answer, {final_answer.answer_points[1].id})[0] == 1
    assert _group_capped_total(measurement, {measurement.answer_points[1].id})[0] == 1
    assert _no_minted_marks(leaves)


def test_unmarked_graph_heading_does_not_add_a_point() -> None:
    # 0625_s19_ms_51: the Graph: heading has no tariff; four rows below it do.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["1(b)", "Graph:", ""],
        ["", "Axes correctly labelled with quantity and unit and right way round", "1"],
        ["", "Suitable scales", "1"],
        ["", "All plots correct to ½ small square", "1"],
        ["", "Good line judgement, thin, continuous line", "1"],
    ]

    leaf = _parse(table)["1b"]
    assert leaf.marks == 4
    assert [p.marks for p in leaf.answer_points] == [1, 1, 1, 1]
    assert not any(p.marks_defaulted for p in leaf.answer_points)


def test_either_or_examples_under_a_criterion_share_its_one_mark() -> None:
    # 0625_m20_ms_52 2(e)(i), question paper [2]: the second criterion's cell
    # names it, then lists EITHER one wording OR another. One mark, not two.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["2(e)(i)", "suggestion matching results", "1"],
        [
            "",
            "explanation matching suggestion:\nEITHER:\nSUGGESTION: smaller cooling rates\n"
            "EXPLANATION: cooling rate smaller at lower temperatures\nOR\n"
            "SUGGESTION: smaller differences in cooling rates\n"
            "EXPLANATION: (x2 - x3) smaller than (x1 - x2)",
            "1",
        ],
        ["2(e)(ii)", "suitable control: (same) volume of water", "1"],
    ]

    leaves = _parse(table)
    assert leaves["2e_i"].marks == 2
    assert leaves["2e_ii"].marks == 1


def test_unmarked_model_answer_above_its_criteria_is_guidance_not_a_point() -> None:
    # 0625_m21_ms_42 10(b): the decay equation is printed with no mark, then
    # three B1 criteria describe it. 0625_s19_ms_41 9(a)(i): a marking
    # instruction sits on the labelled row above two B1 answers.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["10(b)", "90 90 0\nSr → Y + β\n38 39 -1", ""],
        ["", "nucleon numbers 90 on both sides of equation", "B1"],
        ["", "Sr and proton number 38 on left AND Y and proton number 39 on right", "B1"],
        ["", "0\nβ (to right of arrow)\n-1", "B1"],
        ["11(a)(i)", "mark both explanation and deduction together", ""],
        ["", "nucleus is very small", "B1"],
        ["", "very few alpha-particles hit or pass near to a nucleus", "B1"],
    ]

    leaves = _parse(table)
    assert {k: q.marks for k, q in leaves.items()} == {"10b": 3, "11a_i": 2}
    assert _no_minted_marks(leaves)
    first = leaves["10b"].answer_points[0]
    assert first.point == "nucleon numbers 90 on both sides of equation"
    assert "Sr → Y + β" in (leaves["10b"].notes or "")
    assert [p.point for p in leaves["11a_i"].answer_points] == [
        "nucleus is very small",
        "very few alpha-particles hit or pass near to a nucleus",
    ]


def test_without_rules_a_route_heading_above_bracketed_marks_is_not_a_point() -> None:
    # 0625_s21_ms_42 5(b): three B1 rows, then an unmarked heading row, then
    # two bracketed (B1) rows that replace the last two marking points.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["5(b)", "(put a) lid / cover (on cup)", "B1"],
        ["", "mention of convection", "B1"],
        ["", "less / no convection (from surface)", "B1"],
        ["", "alternative route for last 2 m.p.s", ""],
        ["", "mention of evaporation", "(B1)"],
        ["", "less / no evaporation (from surface / container)", "(B1)"],
    ]

    leaf = _parse_without_rules(table)["5b"]
    assert leaf.marks == 3
    assert [(p.marks, p.is_alternative) for p in leaf.answer_points] == [
        (1, False),
        (1, False),
        (1, False),
        (1, True),
        (1, True),
    ]
    assert not any(p.marks_defaulted for p in leaf.answer_points)
    assert leaf.answer_points[3].point.startswith("alternative route for last 2 m.p.s")


def test_without_rules_a_route_heading_above_unbracketed_marks_still_rejects() -> None:
    # 0625_w25_ms_43 4(a)(ii): the second route repeats A4 C1 C1 C1 unbracketed,
    # so reading it would count the tariff twice. The heading stays a minted
    # point and the minted-marks gate rejects the scheme.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["4(a)(ii)", "1400 N", "A4"],
        ["", "(F=) p x A OR 10 000 x 0.14", "C1"],
        ["", "Alternative method:", ""],
        ["", "1400 N", "A4"],
        ["", "(F =) mg OR 140 x 9.8", "C1"],
    ]

    leaf = _parse_without_rules(table)["4a_ii"]
    assert any(p.marks_defaulted for p in leaf.answer_points)


def test_one_bare_mark_per_line_becomes_one_criterion_per_line() -> None:
    # 0625_w24_ms_52 1(b)(ii) and 1(c)(i). The second cell has three text
    # lines against two marks, so it is left for the minted-marks gate.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["1(b)(ii)", "density calculation correct\nunit correct", "1\n1"],
        ["1(c)(i)", "N correctly calculated\n1\nanswer rounded to the nearest integer", "1\n1"],
    ]

    leaves = _parse(table)
    assert [(p.point, p.marks) for p in leaves["1b_ii"].answer_points] == [
        ("density calculation correct", 1),
        ("unit correct", 1),
    ]
    assert any(p.marks_defaulted for p in leaves["1c_i"].answer_points)


def test_method_marks_before_each_one_mark_answer_all_count() -> None:
    # 0625_m19_ms_42 1(b)(ii), [4] on the question paper: two answers, each a
    # C1 method mark then an A1. The second C1 is not compensation for the
    # first A1: a one-mark answer has nothing to compensate.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["1(b)(ii)", "1 Total distance / total time OR 300/40", "C1"],
        ["", "7.5 m/s", "A1"],
        ["", "2 Change of distance / change of time OR 180/15", "C1"],
        ["", "12 m/s", "A1"],
    ]

    leaf = _parse(table)["1b_ii"]
    assert leaf.marks == 4
    assert [p.is_alternative for p in leaf.answer_points] == [False] * 4


def test_compensation_mark_holding_an_or_line_stays_compensation() -> None:
    # 0625_s23_ms_41 1(a)(i), [4] on the question paper: A2 then a C1 whose
    # cell has "OR" on a line of its own, twice over.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["1(a)(i)", "(magnitude of velocity =) 0.90 m / s", "A2"],
        ["", "use of Pythagoras' theorem\nOR\ncorrect vector triangle", "C1"],
        ["", "(direction of velocity =) 53 degrees (to riverbank)", "A2"],
        ["", "use of trigonometry to find angle\nOR\nangle identified on the diagram", "C1"],
    ]

    leaf = _parse(table)["1a_i"]
    assert leaf.marks == 4
    assert sum(p.marks for p in leaf.answer_points if not p.is_alternative) == 4


def test_the_answer_or_with_its_own_mark_is_an_answer_not_a_marker() -> None:
    # 0625_s21_ms_43 8(c)(i), [2] on the question paper: the two logic gates
    # are named AND and OR, one B1 each.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["8(c)(i)", "AND", "B1"],
        ["", "OR", "B1"],
        ["8(c)(ii)", "rows 1, 2, 5, 6 all 1", "B1"],
    ]

    leaf = _parse(table)["8c_i"]
    assert leaf.marks == 2
    assert [p.point for p in leaf.answer_points] == ["AND", "OR"]


def test_any_n_from_a_slash_list_closed_by_n_semicolons_is_a_pool() -> None:
    # 0610_w20_ms_31: "any two from:" then one line of "/"-separated answers
    # closed by two semicolons, tariff 2. 0610_m22_ms_52: the same list wraps
    # at a "/".
    table: Table = [
        ["Question", "Answer", "Marks", "Guidance"],
        ["1(a)", "any two from:\nlipase / amylase / protease / AVP ;;", "2", ""],
        [
            "1(b)",
            "any two from:\nbeaker / balance / Bunsen (burner) or water-bath\n/ gauze / tripod ;;",
            "2",
            "",
        ],
    ]

    leaves = _parse(table)
    first = leaves["1a"]
    assert first.marks == 2
    assert [(p.point, p.marks, p.is_optional) for p in first.answer_points] == [
        ("lipase", 1, True),
        ("amylase", 1, True),
        ("protease", 1, True),
        ("AVP", 1, True),
    ]
    assert _group_capped_total(first, {p.id for p in first.answer_points})[0] == 2
    assert [p.point for p in leaves["1b"].answer_points] == [
        "beaker",
        "balance",
        "Bunsen (burner) or water-bath",
        "gauze",
        "tripod",
    ]


def test_any_n_from_a_slash_list_that_wraps_inside_an_answer_rejects() -> None:
    # 0610_w19_ms_32: the line break falls inside "excretion through / kidney",
    # so lines and answers cannot be told apart. 0610_s21_ms_31: numbered rows
    # of a two-column table with "/" inside the rows.
    wrapped: Table = [
        ["Question", "Answer", "Marks", "Guidance"],
        ["1(a)", "any two from:\nurine or excretion through\nkidney / sweat / tears ;;", "2", ""],
    ]
    numbered: Table = [
        ["Question", "Answer", "Marks", "Guidance"],
        ["1(a)", "any two from:\n1 one parent two parents\n2 fast / slow\n;;", "2", ""],
    ]
    for table in (wrapped, numbered):
        with pytest.raises(ParseError):
            _parse(table)


def test_open_leaf_reprinted_without_a_mark_continues_instead_of_duplicating() -> None:
    # 0580_s22_ms_41: 5(b)(ii) is reprinted at the top of the next page beside
    # the rest of its Partial Marks text, with no answer and no mark.
    first: Table = [
        ["Question", "Answer", "Marks", "Partial Marks"],
        ["5(b)(i)", "15", "1", ""],
        ["5(b)(ii)", "33.9 or 33.91 to 33.92", "4", "M3 for 0.5 x 15 x 15 x sin 0.452"],
    ]
    second: Table = [
        ["Question", "Answer", "Marks", "Partial Marks"],
        ["5(b)(ii)", "", "", "or M1 for 0.5 x 15 x 15 x sin(..)"],
        ["5(c)", "7.5", "2", "M1 for 15 / 2"],
    ]

    questions = DeterministicMarkSchemeParser()._parse_theory_tables([first, second])
    ids = [q.id for q in _walk(questions) if not q.parts]
    assert ids == ["5b_i", "5b_ii", "5c"]
    assert _leaves(questions)["5b_ii"].marks == 4


def test_open_leaf_reprinted_with_a_mark_of_its_own_stays_a_duplicate() -> None:
    # 0625_s20_ms_61 prints 3(b)(iii) twice, one mark each, for two different
    # measurements: a misprinted label, not a continuation.
    table: Table = [
        ["Question", "Answer", "Marks"],
        ["3(b)(iii)", "Correct a to within 2 mm", "1"],
        ["3(b)(iii)", "Correct b to within 2 mm", "1"],
    ]

    questions = DeterministicMarkSchemeParser()._parse_theory_tables([table])
    assert [q.id for q in _walk(questions) if not q.parts] == ["3b_iii", "3b_iii"]


def _walk(questions: list[Question]) -> list[Question]:
    out: list[Question] = []
    for q in questions:
        out.append(q)
        out.extend(_walk(q.parts))
    return out


# 0625_s20_ms_61 prints "3(b)(iii)" twice. 0625_s20_qp_61 asks for length a in
# (b)(ii) and length b in (b)(iii), so the first is a misprint of 3(b)(ii).
PHYSICS_MISPRINTED_LABEL: Table = [
    ["Question", "Answer", "Marks"],
    ["3(b)(i)", "Correct line and correct position of Y labelled", "1"],
    ["3(b)(iii)", "Correct a to within +/- 2 mm", "1"],
    ["3(b)(iii)", "Correct b to within +/- 2 mm", "1"],
    ["3(c)(i)", "Correct x measured and correct unit seen", "1"],
]

# 5070_s20_ms_42 prints "2(a)(ii)" twice. 5070_s20_qp_42 has test (ii) limewater
# [2] and test (iii) barium nitrate, so the second is a misprint of 2(a)(iii).
CHEM_MISPRINTED_LABEL: Table = [
    ["Question", "Answer", "Marks"],
    ["2(a)(i)", "green precipitate / ppt", "1"],
    ["2(a)(ii)", "carbon dioxide (1)\ncarbonate (1)", "2"],
    ["2(a)(ii)", "(solution contains) SO 2- / sulfate ions\n4", "1"],
    ["2(b)", "white ppt", "1"],
]


def _parse_as(source: str, *tables: Table) -> list[Question]:
    return DeterministicMarkSchemeParser()._parse_theory_tables(list(tables), source=source)


def test_misprinted_label_in_0625_s20_ms_61_is_read_as_the_question_paper_numbers_it() -> None:
    leaves = _leaves(_parse_as("0625_s20_ms_61.pdf", PHYSICS_MISPRINTED_LABEL))
    assert [(k, q.marks) for k, q in leaves.items()] == [
        ("3b_i", 1),
        ("3b_ii", 1),
        ("3b_iii", 1),
        ("3c_i", 1),
    ]
    assert "Correct a" in leaves["3b_ii"].answer_points[0].point
    assert "Correct b" in leaves["3b_iii"].answer_points[0].point


def test_misprinted_label_in_5070_s20_ms_42_is_read_as_the_question_paper_numbers_it() -> None:
    leaves = _leaves(_parse_as("5070_s20_ms_42.pdf", CHEM_MISPRINTED_LABEL))
    assert [(k, q.marks) for k, q in leaves.items()] == [
        ("2a_i", 1),
        ("2a_ii", 2),
        ("2a_iii", 1),
        ("2b", 1),
    ]
    assert "sulfate" in leaves["2a_iii"].answer_points[0].point


def test_a_repeated_label_in_any_other_scheme_is_still_a_duplicate() -> None:
    questions = _parse_as("0625_s20_ms_62.pdf", PHYSICS_MISPRINTED_LABEL)
    ids = [q.id for q in _walk(questions) if not q.parts]
    assert ids.count("3b_iii") == 2


def test_a_label_erratum_is_not_applied_when_the_page_no_longer_matches_it() -> None:
    # A corrected reprint: the label appears once, so nothing is renamed.
    table = [row for row in PHYSICS_MISPRINTED_LABEL if "Correct b" not in row[1]]
    ids = [q.id for q in _walk(_parse_as("0625_s20_ms_61.pdf", table)) if not q.parts]
    assert ids == ["3b_i", "3b_iii", "3c_i"]


# 0625_m21_ms_42 prints no mark beside the 9(c)(i) truth-table column;
# 0625_m21_qp_42 gives 9(c)(i) [1].
PHYSICS_MISSING_TARIFF: Table = [
    ["Question", "Answer", "Marks"],
    ["9(c)(i)", "1\n0\n1\n0", ""],
    ["9(c)(ii)", "AND", "B1"],
]


def test_a_tariff_missing_from_0625_m21_ms_42_is_read_from_the_question_paper() -> None:
    leaves = _leaves(_parse_as("0625_m21_ms_42.pdf", PHYSICS_MISSING_TARIFF))
    assert (leaves["9c_i"].marks, leaves["9c_ii"].marks) == (1, 1)
    assert _no_minted_marks(leaves)


# 0625_s20_ms_42 5(b): the substitution row is printed "OR (f =) 1.2 / 0.36"
# beside its own C1. 0625_s20_qp_42 5(b) "Calculate the frequency" is [3]:
# formula C1, substitution C1, answer A1, so the "OR" is a misprint.
PHYSICS_MISPRINTED_OR: Table = [
    ["Question", "Answer", "Marks"],
    ["5(b)", "v = f\u03bb in any form OR (f =) v/\u03bb", "C1"],
    ["", "OR (f =) 1.2 / 0.36", "C1"],
    ["", "(f =) 3.3 Hz", "A1"],
    ["5(c)", "sound OR ultrasound", "B1"],
]


def test_a_misprinted_or_in_0625_s20_ms_42_is_read_as_the_question_paper_totals_it() -> None:
    leaves = _leaves(_parse_as("0625_s20_ms_42.pdf", PHYSICS_MISPRINTED_OR))
    assert leaves["5b"].marks == 3
    assert not any(p.is_alternative for p in leaves["5b"].answer_points)


def test_the_same_or_row_in_any_other_scheme_stays_an_alternative() -> None:
    leaves = _leaves(_parse_as("0625_s20_ms_43.pdf", PHYSICS_MISPRINTED_OR))
    assert leaves["5b"].marks == 2


# 0625_s26_ms_42 11(c)(ii): the answer's A2 ends one page and the next page
# reprints the label beside the C1 that compensates for it.
PHYSICS_REPRINT_WITH_COMPENSATION: Table = [
    ["Question", "Answer", "Marks"],
    ["11(c)(i)", "distance travelled by light in one year", "B1"],
    ["11(c)(ii)", "3.3 x 106 (m / s)", "A2"],
    ["Question", "Answer", "Marks"],
    ["11(c)(ii)", "(v =) H0d", "C1"],
]


def test_a_label_reprinted_beside_the_compensation_mark_continues_its_answer() -> None:
    leaves = _leaves(_parse_as("0625_s26_ms_42.pdf", PHYSICS_REPRINT_WITH_COMPENSATION))
    assert list(leaves) == ["11c_i", "11c_ii"]
    assert leaves["11c_ii"].marks == 2


# 0625_w25_ms_41 5(d): "5(d)" printed on two of its three B1 rows;
# 0625_w25_qp_41 5(d) is one question worth [3].
PHYSICS_REPRINTED_B_LABEL: Table = [
    ["Question", "Answer", "Marks"],
    ["5(c)", "one mark for each column correct", "B2"],
    ["5(d)", "Particles", "B1"],
    ["5(d)", "high pressure\nAND\nlow pressure", "B1"],
    ["", "Parallel", "B1"],
]


def test_a_reprinted_label_in_0625_w25_ms_41_continues_as_the_question_paper_shows() -> None:
    leaves = _leaves(_parse_as("0625_w25_ms_41.pdf", PHYSICS_REPRINTED_B_LABEL))
    assert list(leaves) == ["5c", "5d"]
    assert leaves["5d"].marks == 3


# 0580_s26_ms_21 25(b): three B1 rows, "25(b)" on the first and the last;
# 0580_s26_qp_21 25(b) is one question worth [3].
MATHS_REPRINTED_B_LABEL: Table = [
    ["Question", "Answer", "Marks"],
    ["25(a)(ii)", "2n - m/5", "3"],
    ["25(b)", "QD = 6n - 3m/5 or PD = 8n - 4m/5", "B1"],
    ["", "any two of QD, PD and PQ share a common factor", "B1"],
    ["25(b)", "a correct conclusion: parallel with a common point", "B1"],
]


def test_a_reprinted_label_in_0580_s26_ms_21_continues_as_the_question_paper_shows() -> None:
    leaves = _leaves(_parse_as("0580_s26_ms_21.pdf", MATHS_REPRINTED_B_LABEL))
    assert list(leaves) == ["25a_ii", "25b"]
    assert leaves["25b"].marks == 3


def test_the_same_reprinted_label_in_any_other_scheme_stays_a_duplicate() -> None:
    ids = [q.id for q in _walk(_parse_as("0625_w25_ms_42.pdf", PHYSICS_REPRINTED_B_LABEL))]
    assert ids.count("5d") == 2


# 0625_w19_ms_61 prints "1(a)(i)" twice; 0625_w19_qp_61 1(a)(i) is the distance
# b [1] and 1(a)(ii) is a / b [1].
PHYSICS_MISPRINTED_LABEL_W19: Table = [
    ["Question", "Answer", "Marks"],
    ["1(a)(i)", "b 16.9", "1"],
    ["1(a)(i)", "a / b 1.37 (ecf allowed)", "1"],
    ["1(b)", "Axes correctly labelled and right way round", "1"],
]


def test_misprinted_label_in_0625_w19_ms_61_is_read_as_the_question_paper_numbers_it() -> None:
    leaves = _leaves(_parse_as("0625_w19_ms_61.pdf", PHYSICS_MISPRINTED_LABEL_W19))
    assert {k: q.marks for k, q in leaves.items()} == {"1a_i": 1, "1a_ii": 1, "1b": 1}


# 0625_w25_ms_41 8(b)(iii): the PDF prints M1 level with "Any one from:", but
# extraction leaves the text row unmarked and the M1 on an empty row below.
PHYSICS_MARK_BELOW_TEXT: Table = [
    ["Question", "Answer", "Marks"],
    ["8(b)(ii)", "attraction between solenoid and the iron", "B1"],
    ["8(b)(iii)", "Any one from:\n- contacts are broken\n- circuit is broken", ""],
    ["", "", "M1"],
    ["", "", ""],
    ["", "Any one from:\n- solenoid stops being a magnet\n- soft iron loses magnetism", "A1"],
    ["8(c)", "bell rings continuously", "B1"],
]


def test_a_mark_extracted_below_its_text_belongs_to_that_text() -> None:
    leaves = _parse(PHYSICS_MARK_BELOW_TEXT)
    assert leaves["8b_iii"].marks == 2
    assert [p.marks for p in leaves["8b_iii"].answer_points] == [1, 1]
    assert _no_minted_marks(leaves)


# 0625_w25_ms_41 7(b)(i): the M1 is extracted alone, one cell right of Marks.
PHYSICS_MARK_RIGHT_OF_COLUMN: Table = [
    ["Question", "Answer", "Marks", ""],
    ["7(b)(i)", "Current in lower branch is 0.16(0) A", "B1", ""],
    ["", "ammeter reading is sum of currents in each branch", "", ""],
    ["", "", "", "M1"],
    ["", "", "", ""],
    ["", "(ammeter reading =) 0.24 A", "A1", ""],
    ["7(b)(ii)", "less than", "B1", ""],
]


def test_a_lone_mark_one_cell_right_of_the_marks_column_is_read() -> None:
    leaves = _parse(PHYSICS_MARK_RIGHT_OF_COLUMN)
    assert leaves["7b_i"].marks == 3
    assert _no_minted_marks(leaves)


def test_a_missing_tariff_in_any_other_scheme_is_still_minted() -> None:
    leaves = _leaves(_parse_as("0625_m21_ms_43.pdf", PHYSICS_MISSING_TARIFF))
    assert not _no_minted_marks(leaves)


def test_a_tariff_erratum_does_not_overwrite_a_printed_mark() -> None:
    table = [
        row if row[0] != "9(c)(i)" else [row[0], row[1], "B2"] for row in PHYSICS_MISSING_TARIFF
    ]
    leaves = _leaves(_parse_as("0625_m21_ms_42.pdf", table))
    assert leaves["9c_i"].marks == 2


def test_tariffs_missing_from_0625_s24_ms_43_and_0625_s20_ms_52_are_read_from_their_papers() -> (
    None
):
    # 0625_s24_qp_43 10(c)(i) [1] and 10(c)(ii) [1].
    leaves = _leaves(
        _parse_as(
            "0625_s24_ms_43.pdf",
            [
                ["Question", "Answer", "Marks"],
                ["10(b)", "gamma", "B1"],
                ["10(c)(i)", "(very short half-life) doesn't allow time for detection", ""],
                ["10(c)(ii)", "(very long half-life) contaminates water supply", ""],
            ],
        )
    )
    assert (leaves["10c_i"].marks, leaves["10c_ii"].marks) == (1, 1)
    assert _no_minted_marks(leaves)
    # 0625_s20_qp_52 question 4 is [7]; the scheme lists MP1 to MP7, one mark each.
    leaves = _leaves(
        _parse_as(
            "0625_s20_ms_52.pdf",
            [
                ["Question", "Answer", "Marks"],
                ["4", "MP1 apparatus: weights and rule", "1"],
                ["", "MP6 table with columns for material, load and depression", "1"],
                ["", "MP7 strip that bends most with same load is most bendy", ""],
            ],
        )
    )
    assert leaves["4"].marks == 3
    assert _no_minted_marks(leaves)


def test_marks_stacked_beside_the_first_of_several_rows_go_one_to_each_row() -> None:
    # 0625_w24_ms_32 2(a): three B1 printed down a cell that spans three rows.
    leaves = _leaves(
        _parse_as(
            "0625_w24_ms_32.pdf",
            [
                ["Question", "Answer", "Marks"],
                ["2(a)", "measure the width of n loops with rule", "B1\nB1\nB1"],
                ["", "n =10 or more loops", ""],
                ["", "(diameter of one loop) = total width / n if n > 1", ""],
                ["2(b)(i)", "45 (g)", "B1"],
            ],
        )
    )
    assert [(p.point, p.marks) for p in leaves["2a"].answer_points] == [
        ("measure the width of n loops with rule", 1),
        ("n =10 or more loops", 1),
        ("(diameter of one loop) = total width / n if n > 1", 1),
    ]
    assert _no_minted_marks(leaves)


def test_stacked_marks_that_outnumber_the_rows_below_still_reject() -> None:
    leaves = _leaves(
        _parse_as(
            "0625_w24_ms_32.pdf",
            [
                ["Question", "Answer", "Marks"],
                ["2(a)", "measure the width of n loops with rule", "B1\nB1\nB1"],
                ["", "n =10 or more loops", ""],
                ["2(b)(i)", "45 (g)", "B1"],
            ],
        )
    )
    assert not _no_minted_marks(leaves) or leaves["2a"].marks != 3


def test_an_unmarked_instruction_separated_by_blank_rows_from_its_criterion_is_guidance() -> None:
    # 0625_w20_ms_31 1(d): "(student Q)" carries M0; the A1 is two blank rows down.
    # 0625_w20_qp_31 question 1 totals 6 with (a) 1, (b) 1, (c) 3, so (d) is 1.
    leaves = _leaves(
        _parse_as(
            "0625_w20_ms_31.pdf",
            [
                ["Question", "Answer", "Marks"],
                ["1(c)", "(av. speed =) 8.3 (m / s)", "A1"],
                ["1(d)", "(student Q)", ""],
                ["", "", ""],
                ["", "", ""],
                ["", "the steeper the line the faster(the runner) ORA", "A1"],
            ],
        )
    )
    assert leaves["1d"].marks == 1
    assert [p.marks for p in leaves["1d"].answer_points] == [1]
    assert _no_minted_marks(leaves)


def test_a_mark_omitted_beside_the_second_criterion_of_0625_w19_ms_33_is_restored() -> None:
    # 8(c) prints one B1 beside two criteria; 0625_w19_qp_33 8(c) is [2].
    leaves = _leaves(
        _parse_as(
            "0625_w19_ms_33.pdf",
            [
                ["Question", "Answer", "Marks"],
                ["8(b)", "angle of refraction: P", "B1"],
                ["8(c)", "refraction\nchange in speed OR different refractive indices", "B1"],
            ],
        )
    )
    assert [(p.point, p.marks) for p in leaves["8c"].answer_points] == [
        ("refraction", 1),
        ("change in speed OR different refractive indices", 1),
    ]


def test_method_marks_printed_above_a_centred_label_belong_to_that_question() -> None:
    # 0625_w23_ms_43: the label 2(b)(i) is centred beside its two rows, so it is
    # extracted between them. A question cannot end on a method mark, so the M1
    # row above the label is the first row of 2(b)(i). 0625_w23_qp_43 gives
    # 2(a)(ii) [1] and 2(b)(i) [2].
    leaves = _parse(
        [
            ["Question", "Answer", "Marks"],
            ["2(a)(ii)", "mark at end of straight-line portion", "B1"],
            ["", "arrow below the horizontal and to the left of vertically down", "M1"],
            ["2(b)(i)", "", ""],
            ["", "arrow radial", "A1"],
            ["2(b)(ii)", "(force) increases", "B1"],
        ]
    )
    assert {k: q.marks for k, q in leaves.items()} == {"2a_ii": 1, "2b_i": 2, "2b_ii": 1}
    assert [p.marks for p in leaves["2b_i"].answer_points] == [1, 1]


def test_an_answer_mark_above_a_centred_label_stays_with_the_question_above() -> None:
    leaves = _parse(
        [
            ["Question", "Answer", "Marks"],
            ["2(a)(ii)", "F = ma seen", "M1"],
            ["", "6900 N", "A1"],
            ["2(b)(i)", "", ""],
            ["", "arrow radial", "B1"],
        ]
    )
    assert {k: q.marks for k, q in leaves.items()} == {"2a_ii": 2, "2b_i": 1}


# --- explicit scoring rules (``emit_scoring_rules``, on by default) -------------


def _parse_rules(*tables: Table) -> dict[str, Question]:
    parser = DeterministicMarkSchemeParser(DetParserSettings(emit_scoring_rules=True))
    return _leaves(parser._parse_theory_tables(list(tables)))


def _rule(question: Question) -> object:
    """The rule as nested lists: a point id, ``("sum", cap, [...])`` or ``("best", [...])``."""

    def shape(node: dict[str, object]) -> object:
        if node["kind"] == "point":
            return node["point_id"]
        children = [shape(child) for child in node["children"]]  # type: ignore[attr-defined]
        return ("best", children) if node["kind"] == "best" else ("sum", node["cap"], children)

    assert question.scoring_rule is not None
    return shape(question.scoring_rule.model_dump()["root"])


def _score(question: Question, *awarded: str) -> int:
    assert question.scoring_rule is not None
    marks = {point.id: point.marks for point in question.answer_points}
    return evaluate_scoring_rule(
        question.scoring_rule, marks, set(awarded), maximum_marks=question.marks
    )


# 0625_w24_ms_33 1(a)(ii) and 8(c). The notes page: "If a final numerical answer,
# eligible for A marks, is correct ... all the marks for that question are awarded."
PHYSICS_LADDER: Table = [
    ["Question", "Answer", "Marks"],
    [
        "1(a)(ii)",
        "18 (m)\n4.5 x 4(.0)\n(distance =) area under graph OR (distance=) speed x time",
        "A3\n(C2)\n(C1)",
    ],
    ["8(c)", "3.2\n0.53 x 6(.0)\n(P =) I x V\nW", "A3\n(C2)\n(C1)\nB1"],
]


def test_a_compensation_ladder_scores_its_best_step_only() -> None:
    leaves = _parse_rules(PHYSICS_LADDER)
    ladder = leaves["1a_ii"]
    assert [p.marks for p in ladder.answer_points] == [3, 2, 1]
    assert ladder.marks == 3
    assert _rule(ladder) == ("best", ["p1", "p2", "p3"])
    assert _score(ladder, "p2", "p3") == 2
    assert _score(ladder, "p1", "p2", "p3") == 3

    with_unit = leaves["8c"]
    assert with_unit.marks == 4
    assert _rule(with_unit) == ("sum", None, [("best", ["p1", "p2", "p3"]), "p4"])
    assert _score(with_unit, "p3", "p4") == 2


def test_a_compensation_ladder_is_rejected_while_rules_are_switched_off() -> None:
    with pytest.raises(ParseError, match="minted"):
        reconcile.check(
            DeterministicMarkSchemeParser(
                DetParserSettings(emit_scoring_rules=False)
            )._parse_theory_tables([PHYSICS_LADDER]),
            _meta(7),
            escalate_on_duplicate_leaf_ids=True,
        )


# 0625_s19_ms_41 6(b)(ii): the whole method printed twice, [4] on the question paper.
PHYSICS_WHOLE_ROUTE: Table = [
    ["Question", "Answer", "Marks"],
    ["6(b)(ii)", "v = c / n in any form", "C1"],
    ["", "2.3 x 108 OR 3.0 x 108 / 1.3", "C1"],
    ["", "wavelength = v / f in any form", "C1"],
    ["", "4.0 x 10-7 m", "A1"],
    ["", "OR (alternative approach)", ""],
    ["", "wavelength = v / f in any form OR 3.0 x 108 / 5.7 x 1014", "C1"],
    ["", "5.3 x 10-7 OR 3.0 x 108 / 5.7 x 1014", "C1"],
    ["", "wavelength in glass = wavelength in air / n in any form", "C1"],
    ["", "4.0 x 10-7 m", "A1"],
]


def test_a_whole_alternative_route_scores_the_better_route() -> None:
    leaf = _parse_rules(PHYSICS_WHOLE_ROUTE)["6b_ii"]
    assert leaf.marks == 4
    assert [p.marks for p in leaf.answer_points] == [1] * 8
    assert _rule(leaf) == (
        "best",
        [("sum", None, ["p1", "p2", "p3", "p4"]), ("sum", None, ["p5", "p6", "p7", "p8"])],
    )
    assert _score(leaf, "p1", "p2", "p5", "p6", "p7") == 3
    assert not any(p.is_alternative for p in leaf.answer_points)


def test_an_alternative_route_with_different_marks_rejects_the_scheme() -> None:
    table = [row for row in PHYSICS_WHOLE_ROUTE if "5.3 x 10-7" not in (row[1] or "")]
    with pytest.raises(ParseError, match="alternative route"):
        _parse_rules(table)


# 0625_w20_ms_42 10(a)(iii): one route replaces the first three marking points,
# another the whole method. [4] on the question paper.
PHYSICS_PARTIAL_ROUTES: Table = [
    ["Question", "Answer", "Marks"],
    ["10(a)(iii)", "V = IR in any form", "C1"],
    ["", "(V = 2 x 2.5 =) 5 V", "C1"],
    ["", "(I = 5 / 4 =) 1.3 A", "C1"],
    ["", "(I = 2.5 + 1.3 =) 3.8 A", "A1"],
    ["", "Alternative route for first 3 mps", ""],
    ["", "I proportional to 1 / R", "C1"],
    ["", "I in 4 ohm = I in 2 ohm / 2", "C1"],
    ["", "(I = 2.5 / 2 =) 1.3 A", "C1"],
    ["", "Alternative route by potential divider", ""],
    ["", "V = IR in any form", "C1"],
    ["", "(V = 2 x 2.5 =) 5 V", "C1"],
    ["", "V = 7.33 x 5 / 1.33 (= 27.51 V)", "C1"],
    ["", "(I = 27.51 / 7.33 =) 3.8 A", "A1"],
]


def test_a_route_for_the_first_marking_points_replaces_only_those() -> None:
    leaf = _parse_rules(PHYSICS_PARTIAL_ROUTES)["10a_iii"]
    assert leaf.marks == 4
    first_three = ("best", [("sum", None, ["p1", "p2", "p3"]), ("sum", None, ["p5", "p6", "p7"])])
    assert _rule(leaf) == (
        "best",
        [("sum", None, [first_three, "p4"]), ("sum", None, ["p8", "p9", "p10", "p11"])],
    )
    assert _score(leaf, "p1", "p5", "p6", "p4") == 3


# 0625_s21_ms_42 3(a) and 5(b): bracketed routes for the first and last two
# marking points; the unbracketed rows after them carry on the main method.
PHYSICS_BRACKETED_ROUTES: Table = [
    ["Question", "Answer", "Marks"],
    ["3(a)", "(PE loss =) mgh AND (KE gain =) 1/2 mv2", "B1"],
    ["", "PE (loss) = KE (gain)", "B1"],
    ["", "alternative route 1 for 1st two m.p.s\nv2 = u2 + 2as", "(B1)"],
    ["", "u = 0", "(B1)"],
    ["", "alternative route 2 for 1st two m.p.s\ns = ut + 0.5at2 OR h = 0.5gt2", "(B1)"],
    ["", "u = 0 AND t = 1.73", "(B1)"],
    ["", "v2 (= 2gh) = 2 x 10 x 15 OR v2 = 300", "B1"],
    ["", "v = 17.3(2) m / s", "B1"],
    ["5(b)", "(put a) lid / cover (on cup)", "B1"],
    ["", "mention of convection", "B1"],
    ["", "less / no convection (from surface)", "B1"],
    ["", "alternative route for last 2 m.p.s\nmention of evaporation", "(B1)"],
    ["", "less / no evaporation (from surface / container)", "(B1)"],
]


def test_bracketed_routes_replace_the_marking_points_they_name() -> None:
    leaves = _parse_rules(PHYSICS_BRACKETED_ROUTES)
    first = leaves["3a"]
    assert first.marks == 4
    assert _rule(first) == (
        "sum",
        None,
        [
            (
                "best",
                [
                    ("sum", None, ["p1", "p2"]),
                    ("sum", None, ["p3", "p4"]),
                    ("sum", None, ["p5", "p6"]),
                ],
            ),
            "p7",
            "p8",
        ],
    )
    assert _score(first, "p1", "p3", "p5", "p7") == 2
    assert first.answer_points[2].point == "v2 = u2 + 2as"

    last = leaves["5b"]
    assert last.marks == 3
    assert _rule(last) == (
        "sum",
        None,
        ["p1", ("best", [("sum", None, ["p2", "p3"]), ("sum", None, ["p4", "p5"])])],
    )
    assert _score(last, "p1", "p2", "p4") == 2


# 0625_s20_ms_43 5(a)(iii), [2] on the question paper.
PHYSICS_EITHER_OR: Table = [
    ["Question", "Answer", "Marks"],
    ["5(a)(iii)", "EITHER some of energy supplied by the heater goes to surroundings", "M1"],
    ["", "specific heat capacity is lower than value in (ii)", "A1"],
    ["", "OR\nsome energy may be absorbed from surroundings", "M1"],
    ["", "specific heat capacity is higher than value in (ii)", "A1"],
]


def test_either_or_routes_of_equal_marks_score_the_better_route() -> None:
    leaf = _parse_rules(PHYSICS_EITHER_OR)["5a_iii"]
    assert leaf.marks == 2
    assert _rule(leaf) == ("best", [("sum", None, ["p1", "p2"]), ("sum", None, ["p3", "p4"])])
    assert _score(leaf, "p1", "p4") == 1


# 0625_w25_ms_43 4(a)(ii): each route is an answer mark with its compensation marks.
PHYSICS_ROUTES_WITH_COMPENSATION: Table = [
    ["Question", "Answer", "Marks"],
    ["4(a)(ii)", "1400 N", "A4"],
    ["", "p = density x g x h OR 930 x 9.8 x 1.1", "C1"],
    ["", "area = length x width OR 0.45 x 0.30", "C1"],
    ["", "(F=) p x A OR 10 000 x 0.14", "C1"],
    ["", "Alternative method:", ""],
    ["", "1400 N", "A4"],
    ["", "volume = length x width x height", "C1"],
    ["", "mass = density x v OR 930 x 0.15", "C1"],
    ["", "(F =) mg OR 140 x 9.8", "C1"],
]


def test_routes_made_of_an_answer_mark_and_its_compensation_marks() -> None:
    leaf = _parse_rules(PHYSICS_ROUTES_WITH_COMPENSATION)["4a_ii"]
    assert leaf.marks == 4
    assert _rule(leaf) == (
        "best",
        [
            ("best", ["p1", ("sum", None, ["p2", "p3", "p4"])]),
            ("best", ["p5", ("sum", None, ["p6", "p7", "p8"])]),
        ],
    )
    assert _score(leaf, "p2", "p3", "p7") == 2
    assert _score(leaf, "p5") == 4


def test_a_method_then_or_then_a_shared_answer_keeps_its_plain_alternative() -> None:
    # The OR covers one row; the answer mark below belongs to both methods, so
    # the two sides differ and no rule is claimed.
    leaf = _parse_rules(
        [
            ["Question", "Answer", "Marks"],
            ["3(a)", "F = ma seen", "M1"],
            ["", "OR\nuse of impulse = change in momentum", "M1"],
            ["", "6900 N", "A1"],
        ]
    )["3a"]
    assert leaf.scoring_rule is None
    assert leaf.marks == 2


# 0610_m22_ms_42 4(a)(i) [4]: two headed sections, each capped at two.
BIO_SECTIONED_CAPS: Table = [
    ["Question", "Answer", "Marks", "Guidance"],
    [
        "4(a)(i)",
        "similarities max two from:\n(presence of) cell wall ;\n(presence of) cell membrane ;\n"
        "(presence of) DNA / genetic material ;\n(presence of) ribosomes ;\n"
        "differences max two from:\nno plasmids ;\nno flagella ;\npresence of nucleus ;\nAVP ;",
        "4",
        "",
    ],
    ["4(a)(ii)", "cellulose ;", "1", ""],
]


def test_headed_sections_each_with_a_cap_become_a_capped_rule() -> None:
    leaf = _parse_rules(BIO_SECTIONED_CAPS)["4a_i"]
    assert leaf.marks == 4
    assert [p.marks for p in leaf.answer_points] == [1] * 8
    assert leaf.answer_points[0].point == "(presence of) cell wall"
    assert _rule(leaf) == (
        "sum",
        4,
        [("sum", 2, ["p1", "p2", "p3", "p4"]), ("sum", 2, ["p5", "p6", "p7", "p8"])],
    )
    assert _score(leaf, "p1", "p2", "p3") == 2
    assert _score(leaf, "p1", "p2", "p5", "p6") == 4


def test_headed_sections_are_still_rejected_without_rules() -> None:
    with pytest.raises(ParseError, match="more than one stated cap"):
        _parse_without_rules(BIO_SECTIONED_CAPS)


# 0610_s21_ms_41 3(d) [3]: "total of three from:", a capped section, then a
# second heading with no colon or cap, which a wrapped idea line could also be.
BIO_SECTIONS_WITH_UNPROVEN_HEADING: Table = [
    ["Question", "Answer", "Marks", "Guidance"],
    [
        "3(d)",
        "total of three from:\nimportance of iron to max 2\nto make / for, haemoglobin ;\n"
        "for transport of oxygen ;\nAVP ;\neffects of iron deficiency\n"
        "(iron-deficiency) anaemia ;\nany symptom of anaemia ;",
        "3",
        "",
    ],
]


def test_a_section_heading_that_could_be_a_wrapped_idea_still_rejects() -> None:
    with pytest.raises(ParseError, match="more than one stated cap"):
        _parse_rules(BIO_SECTIONS_WITH_UNPROVEN_HEADING)


def test_an_overall_cap_over_a_capped_and_an_uncapped_section_is_one_rule() -> None:
    table = [
        row
        if row[0] != "3(d)"
        else [row[0], row[1].replace("deficiency\n", "deficiency:\n"), *row[2:]]
        for row in BIO_SECTIONS_WITH_UNPROVEN_HEADING
    ]
    leaf = _parse_rules(table)["3d"]
    assert leaf.marks == 3
    assert _rule(leaf) == ("sum", 3, [("sum", 2, ["p1", "p2", "p3"]), "p4", "p5"])
    assert _score(leaf, "p1", "p2", "p3") == 2
    assert _score(leaf, "p1", "p4", "p5") == 3


def test_section_caps_that_cannot_reach_the_tariff_reject() -> None:
    table = [
        row if row[0] != "4(a)(i)" else [row[0], row[1], "5", ""] for row in BIO_SECTIONED_CAPS
    ]
    with pytest.raises(ParseError):
        _parse_rules(table)


def test_a_rule_scored_leaf_is_not_reported_as_a_primary_sum_breach() -> None:
    # Question.validate_mark_point_sum leaves a ruled leaf to its rule; so must reconcile.
    leaf = _parse_rules(BIO_SECTIONED_CAPS)["4a_i"]
    assert reconcile._primary_sum_breaches([leaf]) == []


# 0610_s22_ms_41 2(a)(ii) [3]: an idea before the first heading stands on its own.
BIO_IDEA_BEFORE_CAPPED_SECTION: Table = [
    ["Question", "Answer", "Marks", "Guidance"],
    [
        "2(a)(ii)",
        "total of three from:\nvena cava ;\nmax. two from:\nhas valves ;\nwide, lumen / AW ;\n"
        "thin wall ;\n(wall) contains muscle (fibres) ;",
        "3",
        "",
    ],
]


def test_an_idea_before_the_first_capped_section_is_scored_on_its_own() -> None:
    leaf = _parse_rules(BIO_IDEA_BEFORE_CAPPED_SECTION)["2a_ii"]
    assert leaf.marks == 3
    assert _rule(leaf) == ("sum", 3, ["p1", ("sum", 2, ["p2", "p3", "p4", "p5"])])
    assert _score(leaf, "p2", "p3", "p4") == 2
    assert _score(leaf, "p1", "p2", "p3") == 3


def _cell(label: str, text: str, marks: str) -> Table:
    return [["Question", "Answer", "Marks"], [label, text, marks]]


def test_a_bracketed_digit_glued_to_a_number_is_a_significant_figure_not_a_mark() -> None:
    # 5070_s19_ms_22 7(b) [3]: "0.04(0)" is 0.040, the marks are the three (1)s.
    text = (
        "2.9\nmoles of ammonium iodide OR 0.02(00) (1)\n145\n"
        "moles of gas = 2 x 0.02 OR 0.04(0) (1)\n"
        "volume of gas = (0.04 x 24) = 0.96 dm3 OR 960 cm3 (1)"
    )
    leaf = _parse(_cell("7(b)", text, "3"))["7b"]
    assert [p.marks for p in leaf.answer_points] == [1, 1, 1]
    assert "0.04(0)" in leaf.answer_points[1].point


def test_a_bracketed_mark_glued_to_a_number_at_the_line_end_is_still_a_mark() -> None:
    # 5070_w22_ms_41 5(e): "Average = 22.4(1)" closes the idea with its mark.
    leaf = _parse(_cell("5(e)", "readings recorded (1)\nAverage = 22.4(1)", "2"))["5e"]
    assert [p.marks for p in leaf.answer_points] == [1, 1]


def test_a_graded_ladder_scores_its_best_step() -> None:
    # 5070_w19_ms_22 5(d) [2].
    text = "x = 5 (2)\nif 2 marks not scored 1 mark for:\nmolar mass of NaIO = 198 (1)\n3"
    leaf = _parse_rules(_cell("5(d)", text, "2"))["5d"]
    assert leaf.marks == 2
    assert [p.marks for p in leaf.answer_points] == [2, 1]
    assert _rule(leaf) == ("best", ["p1", "p2"])
    assert _score(leaf, "p1", "p2") == 2


def test_a_graded_ladder_beside_an_independent_mark() -> None:
    # 5070_s20_ms_41 2(a) [3].
    text = "all readings correct (2)\n1 row or one column incorrect (1)\nall volumes correct (1)"
    leaf = _parse_rules(_cell("2(a)", text, "3"))["2a"]
    assert _rule(leaf) == ("sum", None, [("best", ["p1", "p2"]), "p3"])
    assert _score(leaf, "p2", "p3") == 2


def test_a_zero_step_of_a_ladder_is_guidance_on_the_step_above() -> None:
    # 5070_w20_ms_42 2(d)(i) [2].
    text = "All 4 correct (2) 3 or 2 correct (1) 1 or 0 correct (0)"
    leaf = _parse_rules(_cell("2(d)(i)", text, "2"))["2d_i"]
    assert [p.marks for p in leaf.answer_points] == [2, 1]
    assert leaf.answer_points[1].point.endswith("1 or 0 correct (0)")
    assert _rule(leaf) == ("best", ["p1", "p2"])


def test_a_sub_tariff_with_no_ladder_below_it_still_rejects() -> None:
    # 5070_w21_ms_41 4(g) [4]: the (3) for the table has no printed partial steps.
    text = "1 2 3\n23.8 34.6 36.1\n0.0 10.4 12.3\n(3)\naverage = 23.8 (cm3) (1)"
    with pytest.raises(ParseError, match="sub-tariff"):
        _parse_rules(_cell("4(g)", text, "4"))


def test_a_graded_ladder_is_rejected_without_rules() -> None:
    text = "all points plotted (2)\n4 points plotted (1)"
    with pytest.raises(ParseError, match="sub-tariff"):
        _parse_without_rules(_cell("1(d)(ii)", text, "2"))


# 0610_s24_ms_61 question 2 [6]: a numbered planning scheme. "3 and 4" is a
# two-mark pool over the bullets below it; lines wrap inside ideas and bullets.
BIO_PLAN = (
    "independent variable\n1 (at least) idea of two / different, light intensities ;\n"
    "dependent variable\n2 (measuring) volume of, gas / oxygen, produced\n"
    "OR counting (number of) bubbles ;\n3 and 4 detail of method ;;\nmax two from:\n"
    "• method of changing light intensity\ne.g. different lamp distances / dimmer switch\n"
    "altered / different bulbs\n• method of, collecting gas / measuring volume of gas\n"
    "• method to avoid heating effect of light e.g. heat\nshield / use LED bulbs\n"
    "5 and 6 constant variables ;;\nmax two from:\n• colour / wavelength, of light\n"
    "• temperature\n• same, type / species / (named) plant / age\n"
    "7 two or more repeats ;\n8 relevant safety ;"
)


def test_a_numbered_planning_scheme_becomes_points_and_capped_pools() -> None:
    leaf = _parse_rules(_cell("2", BIO_PLAN, "6"))["2"]
    assert leaf.marks == 6
    texts = [p.point for p in leaf.answer_points]
    assert (
        texts[0] == "independent variable\n1 (at least) idea of two / different, light intensities"
    )
    assert texts[1].endswith("OR counting (number of) bubbles")
    assert texts[3] == "method of, collecting gas / measuring volume of gas"
    assert texts[4].endswith("shield / use LED bulbs")
    assert [p.marks for p in leaf.answer_points] == [1] * 10
    assert _rule(leaf) == (
        "sum",
        6,
        ["p1", "p2", ("sum", 2, ["p3", "p4", "p5"]), ("sum", 2, ["p6", "p7", "p8"]), "p9", "p10"],
    )
    assert _score(leaf, "p3", "p4", "p5", "p6", "p7", "p8") == 4
    assert _score(leaf, *[f"p{n}" for n in range(1, 11)]) == 6


# 0610_s20_ms_61 1(e) shape: a heading caps the numbered points under it.
BIO_PLAN_SECTION = (
    "independent variable:\n1 at least two temperatures ;\n2 at least two repeats ;\n"
    "variables kept constant - max two from mp 3-5:\n3 same type of enzyme ;\n"
    "4 concentration of starch ;\n5 same pH ;\n6 safety ;"
)


def test_a_capped_heading_over_numbered_points_is_a_capped_section() -> None:
    leaf = _parse_rules(_cell("1(e)", BIO_PLAN_SECTION, "4"))["1e"]
    assert _rule(leaf) == ("sum", 4, ["p1", "p2", ("sum", 2, ["p3", "p4", "p5"]), "p6"])


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (
            (
                "max two from:\n• method of changing light intensity\n"
                "e.g. different lamp distances / dimmer switch\naltered / different bulbs\n"
                "• method of, collecting gas / measuring volume of gas\n"
                "• method to avoid heating effect of light e.g. heat\nshield / use LED bulbs\n",
                "",
            ),
            "no bullets",
        ),
        (("max two from:\n• method of changing", "max three from:\n• method of changing"), "cap"),
        (("7 two or more repeats", "9 two or more repeats"), "numbering gap"),
        (("dependent variable\n", "keep the plant in water ;\n"), "unnumbered idea"),
    ],
)
def test_a_planning_scheme_that_is_not_provable_still_rejects(
    change: tuple[str, str], why: str
) -> None:
    text = BIO_PLAN.replace(*change, 1)
    assert text != BIO_PLAN, why
    with pytest.raises(ParseError):
        _parse_rules(_cell("2", text, "6"))


def test_a_capped_heading_with_no_range_caps_the_points_to_the_end_of_the_cell() -> None:
    # 0610_w24_ms_41 4(c) [5].
    text = (
        "total of five from:\n1 only the first neurone releases neurotransmitters ;\n"
        "2 only the second neurone has (complementary) receptors ;\nmax four from:\n"
        "3 ref. to neurotransmitter (molecules) ;\n"
        "4 (neurotransmitter is released) from vesicles ;\n"
        "5 into the synaptic gap ;\n6 the junction between the neurones is the synapse ;\n"
        "7 (neurotransmitter molecules) diffuse (across the gap) ;"
    )
    leaf = _parse_rules(_cell("4(c)", text, "5"))["4c"]
    assert _rule(leaf) == ("sum", 5, ["p1", "p2", ("sum", 4, ["p3", "p4", "p5", "p6", "p7"])])


def test_numbered_ideas_that_split_cleanly_carry_no_rule() -> None:
    # 0610_m20_ms_62 1(a)(i) [3]: three numbered ideas, three marks.
    text = (
        "1 table drawn with header lines and at least 2 columns ;\n"
        "2 headings with unit for temperature ;\n3 recording of two correct temperatures ;"
    )
    leaf = _parse_rules(_cell("1(a)(i)", text, "3"))["1a_i"]
    assert [p.marks for p in leaf.answer_points] == [1, 1, 1]
    assert leaf.scoring_rule is None


def test_a_stem_and_leaf_diagram_is_not_read_as_numbered_ideas() -> None:
    # 0580_m20_ms_12 11(a) [2]: the rows of the diagram are its answer.
    leaf = _parse_rules(_cell("11(a)", "1 3 5 8\n2 1 4 6 8\n3 6 8 8\n4 5 8", "2"))["11a"]
    assert leaf.scoring_rule is None
    assert len(leaf.answer_points) == 1


def test_whole_numbered_routes_separated_by_or_score_the_better_route() -> None:
    # 5070_s24_ms_41 3(f) [2].
    text = (
        "M1 add excess (aqueous) sodium hydroxide\nM2 white precipitate\nOR\n"
        "M1 add (aqueous) ammonia\nM2 no (white) precipitate or very slight white precipitate"
    )
    leaf = _parse_rules(_cell("3(f)", text, "2"))["3f"]
    assert leaf.marks == 2
    assert _rule(leaf) == ("best", [("sum", None, ["p1", "p2"]), ("sum", None, ["p3", "p4"])])
    assert _score(leaf, "p1", "p4") == 1


def test_routes_worth_different_marks_reject() -> None:
    text = "M1 add excess sodium hydroxide\nM2 white precipitate\nOR\nM1 add ammonia"
    with pytest.raises(ParseError):
        _parse_rules(_cell("3(f)", text, "2"))


# 5070_w25_ms_41 question 4 [6].
CHEM_PLAN = (
    "Apparatus\nany two from\nM1 measuring cylinder / burette / volumetric pipette\n"
    "M2 thermometer\nM3 balance\nM4 suitable container for water to be heated in\n"
    "Method and measurements\nany three from\nM5 heat a sample of water using an alcohol burner\n"
    "M6 use same volume/mass of water for both alcohols\n"
    "M7 measure the mass of the spirit burner with alcohol before and after burning\n"
    "M8 measure the temperature of water before and after burning\nDetermination\nOne from\n"
    "M9 temperature change / mass change = temperature change per gram\n"
    "M10 greater temperature change per gram indicates more thermal energy per gram"
)


def test_numbered_points_under_capped_headings_become_capped_sections() -> None:
    leaf = _parse_rules(_cell("4", CHEM_PLAN, "6"))["4"]
    assert leaf.answer_points[0].point.startswith("Apparatus")
    assert _rule(leaf) == (
        "sum",
        6,
        [
            ("sum", 2, ["p1", "p2", "p3", "p4"]),
            ("sum", 3, ["p5", "p6", "p7", "p8"]),
            ("sum", 1, ["p9", "p10"]),
        ],
    )


@pytest.mark.parametrize(
    "text",
    [
        CHEM_PLAN.replace("M2 thermometer\n", "M2 thermometer\nwith a range to 100 C\n"),
        CHEM_PLAN.replace("One from", "any two from"),
        CHEM_PLAN.replace("M6 use", "M7 use"),
    ],
    ids=["unheaded line", "caps miss the tariff", "numbering gap"],
)
def test_numbered_sections_that_are_not_provable_reject(text: str) -> None:
    with pytest.raises(ParseError):
        _parse_rules(_cell("4", text, "6"))


def test_or_between_wordings_of_one_open_numbered_idea_stays_in_that_idea() -> None:
    # 0610_w24_ms_51 question 2 [6].
    text = (
        "independent variable:\n1 at least two different temperatures ;\n"
        "dependent variable:\n2 time for dye to reach the leaves or a set distance\nor\n"
        "distance moved by dye in a set time\nor\nnumber of cut sections containing dye ;\n"
        "3 and 4 detail of method - max two from ;;\n"
        "• method of maintaining (at least one) air temperature\n"
        "• idea of slicing the end off the celery before immersion\n"
        "• cutting sections (with a, knife / scalpel)\n"
        "5 two or more replicates at each temperature\n"
        "/ repeat the investigation at least two more times ;\n6 suitable safety precaution ;"
    )
    leaf = _parse_rules(_cell("2", text, "6"))["2"]
    assert leaf.answer_points[1].point.endswith("or\nnumber of cut sections containing dye")
    assert _rule(leaf) == ("sum", 6, ["p1", "p2", ("sum", 2, ["p3", "p4", "p5"]), "p6", "p7"])


def test_bullets_with_no_marker_of_their_own_are_not_glued_onto_the_next_idea() -> None:
    # Same scheme without rules: the bullets under "3 and 4" have no ";" each.
    text = (
        "1 at least two different temperatures ;\n2 time for dye to reach the leaves ;\n"
        "3 and 4 detail of method - max two from ;;\n• slicing the end off the celery\n"
        "• cutting sections\n• maintaining air temperature\n5 two or more replicates ;\n"
        "6 suitable safety precaution ;"
    )
    with pytest.raises(ParseError, match="bullet"):
        _parse_without_rules(_cell("2", text, "6"))


def test_bullets_inside_a_one_mark_idea_are_wordings_of_that_idea() -> None:
    # 0610_s24_ms_52 2(a)(iii): "one similarity from:" then bullets, one ";".
    text = (
        "one similarity from:\n• root / radicle / AW, present\n• seed coat / testa, present\n;\n"
        "difference in seed coat colour ;\ndifference in size ;"
    )
    leaf = _parse_without_rules(_cell("2(a)(iii)", text, "3"))["2a_iii"]
    assert [p.marks for p in leaf.answer_points] == [1, 1, 1]
    assert leaf.answer_points[0].point.startswith("one similarity from:")


def test_an_e_g_line_between_a_span_and_its_bullets_labels_the_pool() -> None:
    # 0610_m20_ms_62 2(c) [6].
    text = (
        "1 at least 2 different volumes of beetroot juice ;\n"
        "2 details of when juice is consumed ;\n"
        "3 details of method to measure running time ;\n4 rest breaks between measurements ;\n"
        "5, 6 and 7 named constant variables ;;;\ne.g.\n• concentration of beetroot juice\n"
        "• correct detail of consistency in running\n• age / stature / sex, of athletes\n"
        "• same (named) environment conditions of exercise\n8 many participants in each group\n"
        "OR\nrepeat (whole experiment) with same individual(s) for many\ntrials ;\n"
        "9 safety precaution ;"
    )
    leaf = _parse_rules(_cell("2(c)", text, "6"))["2c"]
    assert _rule(leaf) == (
        "sum",
        6,
        ["p1", "p2", "p3", "p4", ("sum", 3, ["p5", "p6", "p7", "p8"]), "p9", "p10"],
    )
    assert leaf.answer_points[8].point.endswith("for many\ntrials")


@pytest.mark.parametrize(
    ("source", "instruction", "sections"),
    [
        (
            "5070_s24_ms_41",
            "One mark from each section and any other two marks:",
            [
                "apparatus\nM1 uses a suitable named container",
                "method & measurements\nM2 weighs the container\nM3 adds a sample of B\n"
                "M4 heats the sample\nM5 reweighs",
                "accuracy\nM6 heats to constant mass\nM7 repeats and takes an average",
                "calculation\nM8 calculates percentage mass loss",
            ],
        ),
        (
            "5070_s25_ms_41",
            "1 from each section and any one other mark.",
            [
                "apparatus\nM1 filter funnel and paper and container\nM2 Bunsen burner",
                "prepare magnesium chloride\nM3 add hydrochloric acid\nM4 use excess acid",
                "obtain magnesium chloride crystals\nM5 evaporate the filtrate\nM6 leave to cool",
                "obtain barium sulfate solid\nM7 filter\nM8 wash and dry residue",
                "test barium sulfate purity\nM9 measures the melting point",
            ],
        ),
    ],
)
def test_shared_extra_marks_cannot_be_flattened(
    source: str, instruction: str, sections: list[str]
) -> None:
    # Q4: one credit for each occupied section plus a shared bonus. On s24,
    # M2-M7 occupy two sections and earn four marks, even though six ticks match.
    with pytest.raises(ParseError, match="each section"):
        _parse_as(source, _cell("4", "\n".join([instruction, *sections]), "6"))


def test_unmarked_planning_spans_cannot_turn_into_heading_points() -> None:
    # 0610_m22_ms_52/62 1(e): the printed 7,8 list has no per-idea markers.
    text = (
        "1 two different temperatures ;\n2 method of maintaining temperature ;\n"
        "3 measuring time for film to become clear ;\n4 use of a buffer ;\n"
        "5 equilibration to correct temperature ;\n6 shaking ;\nconstant variables ;;\n"
        "7,8 concentration of protease / volume of protease / type of\n"
        "protease / type of film / pH / volume of buffer\n"
        "9 two or more replicates or repeat investigation twice ;\n10 valid safety precaution ;"
    )
    with pytest.raises(ParseError, match="planning"):
        _parse_rules(_cell("1(e)", text, "6"))


def test_unmarked_planning_routes_cannot_mix() -> None:
    # 0610_s23_ms_52/62 1(b): each method has unmarked lists under points 3-5 and 6-8.
    def method(name: str, measurement: str, test: str) -> str:
        return (
            f"{name}\n1 three temperature values ;\n2 {measurement} ;\n"
            "3, 4 and 5 variables kept constant ;;;\nconcentration of amylase\n"
            "volume of amylase\npH\nconcentration of starch\n6, 7 and 8 method ;;;\n"
            f"equilibration\ntake samples\n{test}\nuse of buffer\n"
            "9 repeat investigation twice or at least two replicates ;\n"
            "10 relevant safety precaution ;"
        )

    first = method(
        "either \u2013 reducing sugar method", "time to colour change", "Benedict's solution"
    )
    second = method(
        "OR disappearance of starch method", "time for iodine colour", "iodine solution"
    )
    table = _cell("1(b)", first, "6")
    table.append(["1(b)", second, ""])
    with pytest.raises(ParseError, match="planning"):
        _parse_rules(table)


def test_paired_or_answers_score_the_better_pair() -> None:
    # 0610_w21_ms_52 1(b)(ii).
    text = "limewater ;\nmilky / white / cloudy / AW ;\nOR\nhydrogencarbonate ;\nyellow ;"
    leaf = _parse_rules(_cell("1(b)(ii)", text, "2"))["1b_ii"]
    assert [p.point for p in leaf.answer_points] == [
        "limewater",
        "milky / white / cloudy / AW",
        "hydrogencarbonate",
        "yellow",
    ]
    assert _score(leaf, "p1", "p4") == 1
    assert _score(leaf, "p1", "p2") == _score(leaf, "p3", "p4") == 2


def test_an_or_with_unproven_pairing_rejects_the_scheme() -> None:
    with pytest.raises(ParseError, match="OR"):
        _parse_rules(_cell("1", "limewater ;\nmilky ;\nOR\nhydrogencarbonate ;", "2"))


def test_an_or_inside_a_bracketed_chemistry_criterion_keeps_one_point() -> None:
    # 5070_s21_ms_21 2(e): calculation or result earns the same middle mark.
    text = (
        "percentage of xenon = 60.4 (1)\n"
        "mole ratio Xe : O : F is 60.4 / 130 : 22.1 / 16 : 17.5 / 19\n"
        "OR\n0.46 : 1.38 : 0.92 (1)\nempirical formula XeO F (1)\n3 2"
    )
    leaf = _parse_rules(_cell("2(e)", text, "3"))["2e"]
    assert leaf.scoring_rule is None
    assert [p.marks for p in leaf.answer_points] == [1, 1, 1]
    assert " or 0.46" in leaf.answer_points[1].point


def test_physics_labelled_statements_and_explanations_cannot_mix() -> None:
    # 0625_s23_ms_52/62 2(e): statement/explanation pairs worth two marks.
    text = (
        "statement: view thermometer at eye level\nexplanation: avoid parallax error\n"
        "OR\nstatement: stir\nexplanation: distribute water evenly"
    )
    leaf = _parse_rules(_cell("2(e)", text, "2"))["2e"]
    assert [p.point for p in leaf.answer_points] == [
        "view thermometer at eye level",
        "avoid parallax error",
        "stir",
        "distribute water evenly",
    ]
    assert _score(leaf, "p1", "p4") == 1
    assert _score(leaf, "p1", "p2") == _score(leaf, "p3", "p4") == 2


def test_maximum_of_two_reasons_is_separate_from_the_species() -> None:
    # 0610_w21_ms_31 2(b)(ii).
    text = (
        "species:\nmayfly / nymph ;\nreasons \u2013 maximum of two from:\n"
        "there are no mayfly nymphs after location 3 ;\n"
        "sewage enters the river before location 3 ;\nsewage is a source of pollution ;"
    )
    leaf = _parse_rules(_cell("2(b)(ii)", text, "3"))["2b_ii"]
    assert _score(leaf, "p2", "p3", "p4") == 2
    assert _score(leaf, "p1", "p2", "p3") == 3
    assert all("maximum" not in p.point for p in leaf.answer_points)


def test_flat_pool_cannot_spend_multiple_marks_on_one_unproven_idea() -> None:
    with pytest.raises(ParseError, match="multi-mark"):
        _parse_rules(_cell("1", "any two from:\nfirst ;;\nsecond ;\nthird ;", "2"))


def _blank_point_scheme(text: str) -> dict[str, object]:
    return {
        "metadata": {
            "subject": "Biology",
            "subject_code": "0610",
            "paper_number": 4,
            "paper_variant": 1,
            "session_month": "May/June",
            "session_year": 2021,
            "paper_type": "theory_extended",
            "scheme_format": "point_based",
            "maximum_mark": 1,
        },
        "questions": [
            {
                "id": "1a",
                "type": "recall",
                "marks": 1,
                "answer_points": [{"id": "p1", "point": text, "marks": 1}],
            }
        ],
    }


@pytest.mark.parametrize("text", ["", " \n\t"])
def test_a_stored_scheme_with_a_blank_point_still_loads(text: str) -> None:
    """The required-text rule is a parse-time check: loading never refuses a stored scheme."""
    scheme = MarkScheme.model_validate(_blank_point_scheme(text))
    assert scheme.blank_answer_point_ids() == ["1a/p1"]
    assert MarkScheme.model_validate_json(scheme.model_dump_json()) == scheme


def test_a_parse_that_leaves_a_point_without_text_is_refused(tmp_path: Path) -> None:
    from unittest.mock import MagicMock, patch

    from lemely.io.det import parser as det_parser

    blank = Question.model_validate(_blank_point_scheme(" ")["questions"][0])  # type: ignore[index]
    metadata = MarkScheme.model_validate(_blank_point_scheme(" ")).metadata
    pdf = MagicMock()
    pdf.__enter__ = MagicMock(return_value=pdf)
    pdf.__exit__ = MagicMock(return_value=None)
    parser = DeterministicMarkSchemeParser()
    with (
        patch("pdfplumber.open", return_value=pdf),
        patch.object(det_parser._meta, "extract_metadata", return_value=metadata),
        patch.object(det_parser._gmp, "extract_gmp"),
        patch.object(parser, "_extract_questions", return_value=[blank]),
        pytest.raises(ParseError, match=r"without answer text in 0610_x\.pdf: 1a/p1"),
    ):
        parser(tmp_path / "0610_x.pdf")


@pytest.mark.parametrize(
    ("source", "label", "text"),
    [
        (
            "0610_m26_ms_62",
            "3",
            "1 independent variable ;\ntwo different wind speeds\n2 dependent variable ;;\n"
            "• measure mass of leaves before and after\n• measure movement of a bubble\n"
            "3 wait for a fixed period of time\ndetail of method ;;\n"
            "4 method for maintaining two wind speeds\n"
            "5 description of suspending leaves\n6,7 constant variables ;;\n"
            "• temperature\n• humidity\n8 investigation carried out at least 3 times ;\n"
            "9 name appropriate safety equipment ;",
        ),
        *[
            (
                f"0610_s19_ms_{variant}",
                "1(d)",
                "at least two different concentrations of ethanol ;\n"
                "measuring time for methylene blue to decolourise ;\nconstant variables:\n"
                "two from ;;\n• same temperature\n• same pH\n• same volume of ethanol\n"
                "one from ;\n• same amount of yeast\n• same concentration of methylene blue\n"
                "leave to equilibrate at set temperature ;\nuse of a water-bath ;\n"
                "test with no ethanol ;\ntwo or more repeats ;\ngloves / goggles ;",
            )
            for variant in (52, 62)
        ],
        *[
            (
                f"0610_s19_ms_{variant}",
                "2(d)",
                "description of method of exercise ;\ndifferent speeds indicated ;\n"
                "measure pulse during / immediately after ;\nmethod for measuring pulse rate ;\n"
                "named constant variables ;;;\n• distance run / time taken\n"
                "• age / gender / health of participants / same person\n"
                "• same environment conditions\n• rest breaks between measurements\n"
                "at least three participants sampled ;\nrelevant safety precaution ;",
            )
            for variant in (53, 63)
        ],
        (
            "0610_s19_ms_61",
            "1(c)",
            "any two from given method ;;\n• agar plates used\n• indicator (in agar)\n"
            "• holes made in agar\nany three from novel method ;;;\n"
            "• using range of at least 2 temperatures\n• temperatures all less than 70\n"
            "• idea of keeping temperature constant\n• measure time to reach specified diameter\n"
            "any additional points:\nsame concentration of citric acid ;\nwear gloves ;\n"
            "repeating the investigation at least twice ;\nAVP ;",
        ),
    ],
)
def test_known_unresolved_planning_cells_still_reject(source: str, label: str, text: str) -> None:
    with pytest.raises(ParseError, match="bullet"):
        _parse_as(source, _cell(label, text, "6"))


def test_ora_after_a_marker_belongs_to_the_idea_before_it() -> None:
    # 0610_s24_ms_31 2(c)(i): "4 ... than B ; ora" and "5 ... than B ;" then "ora" on the next
    # line. Each "ora" qualifies the idea it follows, never the idea that starts after it.
    text = (
        "any four from:\n"
        "1 the (rate of) activity of (both) enzymes increases then\n"
        "decreases (with increasing temperature) ;\n"
        "2 both enzymes are active between 40 and 45 / 46 °C ;\n"
        "3 enzyme A is active at lower temperatures / enzyme B is\n"
        "active at higher temperatures ;\n"
        "4 the optimum temperature of A is lower than B ; ora\n"
        "5 (enzyme) A is denatured at a lower temperature than B ;\nora\n"
        "6 correct data quote for either enzyme (to support any\nmarking point) ;\n"
        "7 correct temperature ranges for where enzyme A and\nenzyme B are active ;"
    )
    leaf = _parse(_cell("2(c)(i)", text, "4"))["2c_i"]
    points = [p.point for p in leaf.answer_points]
    assert [p.marks for p in leaf.answer_points] == [1] * 7
    assert points[3] == "4 the optimum temperature of A is lower than B\nora"
    assert points[4] == "5 (enzyme) A is denatured at a lower temperature than B\nora"
    assert points[5].startswith("6 correct data quote")
    assert points[6].startswith("7 correct temperature ranges")
    assert not any(p.startswith("ora") for p in points)
