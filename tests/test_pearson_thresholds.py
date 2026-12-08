"""Pearson Edexcel grade boundaries: reading the tables, mapping 9-1 to A*-G, the files (L9d).

The PDFs themselves are not in the repo, so the readers run on synthetic word positions laid
out like Pearson's tables (header columns 9 8 7 6 5 4 3 2 1 U, marks centred under them). The
committed import file is checked against the raw boundaries committed beside it, which carry
the source URL and SHA-256 of each PDF they were read from.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from lemely.db.pearson_paper import paper_code_to_columns, parse_paper_label
from lemely.reference_admin.datasets.boundaries import ComponentKind, ComponentPayload
from lemely.reference_admin.sources import pearson_thresholds as pt
from lemely.reference_admin.sources.pearson_thresholds import Word

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sqlalchemy.orm import Session

IMPORTS = Path(__file__).resolve().parents[1] / "reference-imports" / "pearson"

#: x-centres of the grade columns in Pearson's 2023 table; later tables shift them by a few points.
COLUMNS = {
    "9": 328.0,
    "8": 350.5,
    "7": 372.5,
    "6": 394.5,
    "5": 416.5,
    "4": 439.0,
    "3": 461.5,
    "2": 483.5,
    "1": 505.5,
    "U": 528.0,
}
FOUNDATION = {"5": 71, "4": 60, "3": 44, "2": 28, "1": 12, "U": 0}
HIGHER = {"9": 75, "8": 61, "7": 47, "6": 36, "5": 26, "4": 16, "3": 11, "U": 0}


def _word(text: str, centre: float, top: float, page: int = 0) -> Word:
    half = 2.5 * len(text)
    return Word(page, centre - half, centre + half, top, text)


def _header(top: float) -> list[Word]:
    return [
        _word("Max", 282, top),
        _word("Mark", 303, top),
        *(_word(label, centre, top) for label, centre in COLUMNS.items()),
    ]


def _cells(marks: Mapping[str, int | str], top: float, shift: float = 0.0) -> list[Word]:
    return [_word(str(mark), COLUMNS[col] + shift, top) for col, mark in marks.items()]


def linear(
    label: str, marks: Mapping[str, int | str], top: float, *, max_mark: int = 100
) -> list[Word]:
    """A 4MA1 row: the data line, then the ``Paper <label>`` line under it."""
    tier = "Foundation" if "F" in label else "Higher"
    return [
        _word("4MA1", 65, top),
        _word("Mathematics", 115, top),
        _word("A", 144, top),
        _word(f"({tier})", 170, top),
        _word("Raw", 257, top),
        _word(str(max_mark), 293, top),
        *_cells(marks, top),
        _word("Paper", 100, top + 10),
        _word(label, 120, top + 10),
    ]


def modular(
    code: str,
    label: str,
    marks: Mapping[str, int | str],
    top: float,
    *,
    scale: str = "Raw",
    max_mark: int = 100,
) -> list[Word]:
    return [
        _word(code, 62, top),
        _word("Unit", 84, top),
        _word(f"{label}:", 100, top),
        _word("Foundation" if "F" in label else "Higher", 125, top),
        _word("Tier", 150, top),
        _word(scale, 257, top),
        _word(str(max_mark), 293, top),
        *_cells(marks, top),
    ]


def title(series: str = "June", year: int = 2023, page: int = 0) -> list[Word]:
    return [
        _word("Grade", 60, 20, page),
        _word("Boundaries", 100, 20, page),
        _word(series, 60, 40, page),
        _word(str(year), 90, 40, page),
    ]


def document(*rows: Sequence[Word], series: str = "June", year: int = 2023) -> list[Word]:
    words = [*title(series, year), *_header(100)]
    for row in rows:
        words.extend(row)
    return words


def read(*rows: Sequence[Word], series: str = "June", year: int = 2023) -> pt.BoundaryDocument:
    return pt.parse_document(document(*rows, series=series, year=year))


# --- the mapping (decision 87) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("grade", "letter"),
    [(9, "A*"), (8, "A*"), (7, "A"), (6, "B"), (5, "B"), (4, "C"), (3, "D"), (2, "E"), (1, "G")],
)
def test_each_pearson_grade_maps_to_the_letter_the_owner_chose(grade: int, letter: str) -> None:
    assert pt.map_to_caie({grade: 40}) == {letter: 40}


def test_two_grades_on_one_letter_take_the_lower_mark_rounding_up() -> None:
    higher = pt.map_to_caie({9: 75, 8: 61, 7: 47, 6: 36, 5: 26, 4: 16, 3: 11})
    assert higher == {"A*": 61, "A": 47, "B": 26, "C": 16, "D": 11}
    assert list(higher) == ["A*", "A", "B", "C", "D"]


def test_a_foundation_paper_tops_out_at_b_and_never_has_an_f() -> None:
    foundation = pt.map_to_caie({5: 71, 4: 60, 3: 44, 2: 28, 1: 12})
    assert foundation == {"B": 71, "C": 60, "D": 44, "E": 28, "G": 12}
    assert "F" not in foundation


def test_the_columns_are_the_ones_l9a_defines_for_each_paper_label() -> None:
    labels = ["1F", "1H", "1FR", "1HR", "2F", "2H", "2FR", "2HR"]
    columns = set()
    for label in labels:
        code = parse_paper_label(label)
        row = pt.RawBoundaries("4MA1", code, 100, {})
        assert (row.paper_number, row.paper_variant) == paper_code_to_columns(code)
        assert row.label == label
        columns.add((row.paper_number, row.paper_variant))
    assert len(columns) == 8


# --- reading a table ------------------------------------------------------------------------


def test_a_linear_row_is_read_under_its_own_columns() -> None:
    parsed = read(linear("1F", FOUNDATION, 120), linear("2HR", HIGHER, 140))
    assert parsed.problems == ()
    first, second = parsed.rows
    assert (first.subject_code, first.paper_number, first.code.tier, first.code.regional) == (
        "4MA1",
        1,
        "F",
        False,
    )
    assert dict(first.grades) == {5: 71, 4: 60, 3: 44, 2: 28, 1: 12}
    assert (second.label, second.paper_variant, second.max_mark) == ("2HR", 4, 100)
    assert dict(second.grades) == {9: 75, 8: 61, 7: 47, 6: 36, 5: 26, 4: 16, 3: 11}


def test_a_modular_unit_takes_its_paper_from_the_unit_label_not_the_code() -> None:
    parsed = read(
        modular("4WM1F", "1F", FOUNDATION, 120),
        modular("4WM1H", "1HR", HIGHER, 140),
    )
    assert parsed.problems == ()
    plain, regional = parsed.rows
    assert (plain.subject_code, plain.paper_number, plain.paper_variant) == ("4XMA1", 1, 1)
    assert (regional.label, regional.code.regional, regional.paper_variant) == ("1HR", True, 4)


def test_a_unit_with_only_a_ums_line_gives_no_row_and_is_listed() -> None:
    ums = {"5": 60, "4": 48, "3": 36, "2": 24, "1": 12, "U": 0}
    parsed = read(modular("4WM1F", "1F", ums, 120, scale="UMS", max_mark=120))
    assert parsed.rows == ()
    assert parsed.problems == ()
    assert parsed.ums_only == ("4WM1F 1F",)


def test_a_ums_line_beside_its_raw_line_is_not_a_second_row() -> None:
    ums = {"5": 60, "4": 48, "3": 36, "2": 24, "1": 12, "U": 0}
    parsed = read(
        modular("4WM1F", "1F", FOUNDATION, 120),
        modular("4WM1F", "1F", ums, 130, scale="UMS", max_mark=120),
    )
    assert [row.label for row in parsed.rows] == ["1F"]
    assert parsed.ums_only == ()


def test_other_subjects_rows_are_skipped_not_judged() -> None:
    other = [_word("4MB1", 65, 120), _word("Raw", 257, 120), _word("oops", 400, 120)]
    parsed = read(other, linear("1F", FOUNDATION, 140))
    assert [row.label for row in parsed.rows] == ["1F"]


def test_a_table_split_over_pages_reads_each_page_under_its_own_header() -> None:
    second = [
        *_header(100),
        *linear("1H", HIGHER, 120),
    ]
    moved = [replace(w, page=1) for w in second]
    parsed = pt.parse_document([*document(linear("1F", FOUNDATION, 120)), *moved])
    assert [row.label for row in parsed.rows] == ["1F", "1H"]


# --- what is refused ------------------------------------------------------------------------


def _refused(parsed: pt.BoundaryDocument, fragment: str) -> None:
    assert parsed.rows == ()
    assert any(fragment in problem for problem in parsed.problems), parsed.problems


def test_a_u_column_that_is_not_zero_is_refused() -> None:
    _refused(read(linear("1F", {**FOUNDATION, "U": 3}, 120)), "U column")


def test_a_foundation_row_with_a_mark_under_grade_6_is_refused() -> None:
    shifted = {"6": 71, "5": 60, "4": 44, "3": 28, "2": 12, "U": 0}
    _refused(read(linear("1F", shifted, 120)), "a F paper prints")


def test_a_higher_row_missing_a_grade_is_refused() -> None:
    short = {k: v for k, v in HIGHER.items() if k != "7"}
    _refused(read(linear("1H", short, 120)), "a H paper prints")


def test_boundaries_that_do_not_rise_with_the_grade_are_refused() -> None:
    _refused(read(linear("1F", {**FOUNDATION, "4": 71}, 120)), "do not rise")


def test_a_boundary_above_the_max_mark_is_refused() -> None:
    _refused(read(linear("1F", {**FOUNDATION, "5": 101}, 120)), "outside 1..100")


def test_a_cell_that_is_not_a_number_is_refused() -> None:
    _refused(read(linear("1F", {**FOUNDATION, "3": "n/a"}, 120)), "sits under no single column")


def test_a_mark_between_two_columns_is_refused_not_rounded_to_one() -> None:
    off = [*linear("1F", {k: v for k, v in FOUNDATION.items() if k != "3"}, 120)]
    off.append(_word("44", 450.0, 120))  # between the 4 (439) and 3 (461.5) columns
    _refused(pt.parse_document(document(off)), "sits under no single column")


def test_a_mark_that_is_far_from_every_column_is_not_pulled_into_the_nearest() -> None:
    no_nine = {k: v for k, v in HIGHER.items() if k != "9"}
    row = [*linear("1H", no_nine, 120), _word("75", 300.0, 120)]  # left of the 9 column (328)
    _refused(pt.parse_document(document(row)), "sits under no single column")


def test_two_marks_in_one_column_are_refused() -> None:
    row = linear("1F", FOUNDATION, 120)
    row.append(_word("99", COLUMNS["4"], 120))
    _refused(read(row), "sits under no single column")


def test_a_row_with_no_paper_label_is_refused() -> None:
    row = [w for w in linear("1F", FOUNDATION, 120) if w.top < 125]
    _refused(read(row), "no readable paper label")


def test_a_row_whose_label_and_tier_words_disagree_is_refused() -> None:
    row = linear("1F", FOUNDATION, 120)
    swapped = [replace(w, text="(Higher)") if w.text == "(Foundation)" else w for w in row]
    _refused(read(swapped), "its label is a F")


def test_a_unit_filed_under_another_units_code_is_refused() -> None:
    _refused(read(modular("4WM2F", "1F", FOUNDATION, 120)), "filed under 4WM2F")
    _refused(read(modular("4WM1H", "1F", FOUNDATION, 120)), "filed under 4WM1H")


def test_a_paper_printed_twice_is_refused() -> None:
    _refused(read(linear("1F", FOUNDATION, 120), linear("1F", FOUNDATION, 140)), "printed twice")


def test_a_row_before_any_header_is_refused() -> None:
    parsed = pt.parse_document([*title(), *linear("1F", FOUNDATION, 120)])
    _refused(parsed, "before any grade header")


def test_one_bad_row_refuses_the_whole_document() -> None:
    parsed = read(linear("1F", FOUNDATION, 120), linear("1H", {**HIGHER, "U": 9}, 140))
    _refused(parsed, "U column")


# --- planning a session ---------------------------------------------------------------------

URL = "https://qualifications.pearson.com/content/dam/pdf/Support/Grade-boundaries/x.pdf"


def test_a_session_plan_has_verified_a_star_to_g_rows_in_the_console_format() -> None:
    plan = pt.plan_document(
        "may_june", 2023, URL, read(linear("1F", FOUNDATION, 120), linear("1H", HIGHER, 140))
    )
    assert plan.problems == ()
    foundation, higher = plan.rows
    assert foundation == {
        "kind": "component",
        "board": "edexcel",
        "subjectCode": "4MA1",
        "sessionMonth": "may_june",
        "sessionYear": 2023,
        "paperNumber": 1,
        "paperVariant": 1,
        "maxMark": 100,
        "thresholds": {"B": 71, "C": 60, "D": 44, "E": 28, "G": 12},
        "verified": True,
        "sourceUrl": URL,
    }
    assert higher["thresholds"] == {"A*": 61, "A": 47, "B": 26, "C": 16, "D": 11}
    assert higher["paperVariant"] == 2


def test_a_document_that_names_another_session_is_refused() -> None:
    parsed = read(linear("1F", FOUNDATION, 120), series="June", year=2023)
    plan = pt.plan_document("oct_nov", 2023, URL, parsed)
    assert plan.rows == ()
    assert plan.problems == ("the title does not name oct_nov 2023",)
    wrong_year = pt.plan_document("may_june", 2024, URL, parsed)
    assert wrong_year.rows == ()


def test_a_document_that_names_two_sessions_is_refused() -> None:
    words = [
        *document(linear("1F", FOUNDATION, 120)),
        _word("November", 60, 60),
        _word("2022", 95, 60),
    ]
    plan = pt.plan_document("may_june", 2023, URL, pt.parse_document(words))
    assert plan.rows == ()
    assert any("several sessions" in problem for problem in plan.problems)


def test_a_documents_own_problems_carry_into_its_plan() -> None:
    plan = pt.plan_document("may_june", 2023, URL, read(linear("1F", {**FOUNDATION, "U": 1}, 120)))
    assert plan.rows == ()
    assert any("U column" in problem for problem in plan.problems)


def test_january_rows_are_planned_like_any_other_series() -> None:
    parsed = read(linear("1F", FOUNDATION, 120), series="January", year=2021)
    plan = pt.plan_document("january", 2021, URL, parsed)
    assert plan.problems == ()
    assert [row["sessionMonth"] for row in plan.rows] == ["january"]
    assert plan.rows[0]["sessionYear"] == 2021


def test_the_ums_only_units_travel_with_the_plan() -> None:
    ums = {"5": 60, "4": 48, "3": 36, "2": 24, "1": 12, "U": 0}
    plan = pt.plan_document(
        "may_june", 2023, URL, read(modular("4WM1F", "1F", ums, 120, scale="UMS", max_mark=120))
    )
    assert plan.rows == ()
    assert plan.ums_only == ("4WM1F 1F",)


# --- the committed files --------------------------------------------------------------------


def _load(name: str) -> Any:
    return json.loads((IMPORTS / name).read_text(encoding="utf-8"))


def _main_rows() -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", _load("grade-boundaries-4ma1-4xma1.json"))


def _january_rows() -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", _load("grade-boundaries-4ma1-january.json"))


def _raw_documents() -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", _load("raw-boundaries-9-1.json")["documents"])


def _rows_of(documents: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What an import file must hold for ``documents``: their rows, mapped to A*-G."""
    rows = []
    for doc in documents:
        for paper in doc["papers"]:
            number, variant = paper_code_to_columns(parse_paper_label(paper["paper"]))
            grades = {int(g): v for g, v in paper["grades"].items()}
            rows.append(
                {
                    **pt.component_key(
                        doc["series"], doc["year"], paper["subjectCode"], number, variant
                    ),
                    "maxMark": paper["maxMark"],
                    "thresholds": pt.map_to_caie(grades),
                    "verified": True,
                    "sourceUrl": doc["sourceUrl"],
                }
            )
    return rows


def _order(row: Mapping[str, Any]) -> tuple[Any, ...]:
    keys = ("sessionYear", "sessionMonth", "subjectCode", "paperNumber", "paperVariant")
    return tuple(row[k] for k in keys)


def test_the_import_files_are_the_decision_87_mapping_of_the_raw_boundaries() -> None:
    documents = _raw_documents()
    main = _rows_of([d for d in documents if d["series"] != "january"])
    january = _rows_of([d for d in documents if d["series"] == "january"])
    assert sorted(_main_rows(), key=_order) == sorted(main, key=_order)
    assert sorted(_january_rows(), key=_order) == sorted(january, key=_order)


def test_january_rows_are_in_their_own_file_and_the_main_file_has_none() -> None:
    assert {r["sessionMonth"] for r in _main_rows()} == {"may_june", "oct_nov"}
    assert {r["sessionMonth"] for r in _january_rows()} == {"january"}
    assert {r["sessionYear"] for r in _january_rows()} == {2019, 2020, 2021, 2022, 2023}
    assert {r["subjectCode"] for r in _january_rows()} == {"4MA1"}
    assert len(_january_rows()) == 40


def test_the_raw_file_names_each_pdf_by_url_and_hash() -> None:
    for doc in _raw_documents():
        assert doc["sourceUrl"].startswith("https://qualifications.pearson.com/content/dam/pdf/")
        assert len(doc["sha256"]) == 64
        assert doc["year"] >= 2019


def test_the_raw_boundaries_obey_the_reading_rules() -> None:
    for doc in _raw_documents():
        for paper in doc["papers"]:
            grades = {int(g): v for g, v in paper["grades"].items()}
            tier = parse_paper_label(paper["paper"]).tier
            assert set(grades) == pt.TIER_GRADES[tier]
            marks = [grades[g] for g in sorted(grades)]
            assert marks == sorted(set(marks))
            assert marks[0] > 0
            assert marks[-1] <= paper["maxMark"]


def test_every_import_row_is_a_valid_console_component_row_with_no_finding_at_all() -> None:
    rows = [*_main_rows(), *_january_rows()]
    assert len(rows) == len({_order(r) for r in rows}) == 132
    kind = ComponentKind()
    for row in rows:
        model = ComponentPayload.model_validate(row)
        assert kind.rules(cast("Session", None), model, None) == [], row
        assert row["verified"] is True
        assert row["board"] == "edexcel"
        assert row["subjectCode"] in {"4MA1", "4XMA1"}


def test_foundation_rows_stop_at_b_and_higher_rows_reach_a_star() -> None:
    for row in [*_main_rows(), *_january_rows()]:
        letters = set(row["thresholds"])
        assert "F" not in letters
        if row["paperVariant"] in {1, 3}:  # Foundation, Foundation R
            assert letters == {"B", "C", "D", "E", "G"}
        else:
            assert letters == {"A*", "A", "B", "C", "D"}
