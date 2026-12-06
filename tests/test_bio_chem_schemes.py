"""Biology (0610) and Chemistry (5070) mark-scheme layouts, from real scheme pages.

Every table below is copied from what pdfplumber returns for the named scheme
page (text shortened, cell positions exact). CAIE science schemes mix table
widths inside one PDF, so the marks column sits at a different index from
table to table.
"""

from __future__ import annotations

from lemely.core.loose_schemas import Question
from lemely.io.det import DeterministicMarkSchemeParser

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
    ["1(b)", "diet has little fibre\nconstipation ;", "4", "A roughage"],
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

    text = leaves["2f_iii"].answer_points[0].point
    assert text.endswith("mass = 18 (g) (1)")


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
    assert leaves["1a"].answer_points[0].point.endswith("water ;")


def test_guidance_right_of_marks_is_kept_as_notes_not_answer_text() -> None:
    leaves = _parse(BIO_DENSE_4, BIO_SPARSE_12)

    assert leaves["1b"].notes == "A roughage"
    assert "roughage" not in leaves["1b"].answer_points[0].point
    assert leaves["3b_i"].notes == "2 correct = 1 mark"


def test_question_stack_continues_across_tables_of_different_width() -> None:
    continuation: Table = [
        ["", "", ""],
        ["Question", "Answer", "Marks"],
        ["3(b)", "alkene", "1"],
    ]
    questions = DeterministicMarkSchemeParser()._parse_theory_tables([CHEM_SPARSE_9, continuation])

    assert [q.id for q in questions] == ["3"]
    assert [p.id for p in questions[0].parts] == ["3a", "3b"]


def test_headerless_table_of_unshared_width_is_not_read_for_marks() -> None:
    # 0580_m21_ms_12: a 2-column answer table embedded between scheme tables.
    # Its numbers are answer data; reading them as marks would mint marks.
    embedded: Table = [["3", "7"], ["4", "9"]]

    leaves = _parse(CHEM_SPARSE_9, embedded)

    assert sum(q.marks for q in leaves.values()) == 4


def test_unmarked_text_rows_continue_the_point_instead_of_minting_marks() -> None:
    # 5070_s19_ms_31 pages 5-6: question 2 prints 21 beside its first row; the
    # following rows have an EMPTY marks cell and are part of the same answer.
    first: Table = [
        ["", "Question", "", "", "Answer", "", "", "Marks", ""],
        ["2", "", "", "R (test 1)\n(a) white ppt (1)", "", "", "21", "", ""],
        ["", "", "", "R (test 2)\n(a) white ppt (1)", "", "", "", "", ""],
        ["", "", "", "R (test 3)\n(a) no reaction (1)", "", "", "", "", ""],
    ]
    second: Table = [
        ["Question", "Answer", "Marks"],
        ["2", "S (test 2)\n(a) effervescence (1)", ""],
        ["", "Conclusions\nR is zinc sulfate (1)", "2"],
    ]

    leaves = _parse(first, second)

    assert leaves["2"].marks == 23
    assert _no_minted_marks(leaves)
    assert "R (test 3)" in leaves["2"].answer_points[0].point
    assert "S (test 2)" in leaves["2"].answer_points[0].point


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
        ["", "", "cell wall ;\ncytoplasm ;\nribosomes ;", "", "", "", "", ""],
    ]

    leaves = _parse(table)

    assert {key: leaf.marks for key, leaf in leaves.items()} == {"1b": 1, "1c": 6}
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
