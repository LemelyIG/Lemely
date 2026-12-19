"""Extraction of the 0610 / 5070 mark-scheme cells: glyphs, sub/superscripts, grids, markers.

The pure-function tests run everywhere. The ``real PDF`` tests read Cambridge schemes: first
``tests/fixtures`` (0610_w22_ms_32, 0610_s24_ms_42 and 5070_w25_ms_21 are committed, so their
tests run in CI), then the staged corpus under ``LEMELY_L8_MS_IN`` (default: the L8 scratch
directory). A test whose PDF is in neither place skips; they are the red cases of the L8 repair
plan.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pdfplumber
import pytest
from pdfplumber.pdf import PDF

from lemely.io.det import tables as det_tables
from lemely.io.det.symbols import (
    CROSS,
    TICK,
    UNMAPPED_GLYPH,
    contains_unmapped_glyph,
    desymbolize,
    desymbolize_char,
)
from lemely.io.det.tables import (
    _carries_emphasis,
    _cell_text,
    _emphasised_runs,
    _nested_in_cells,
    render_answer_grid,
    required_words_in,
    select_tables_with_emphasis,
    select_tables_with_pages,
    strip_trailing_mark_marker,
)

MS_IN = Path(os.environ.get("LEMELY_L8_MS_IN", "/home/sico/.cache/lemely-synth/scratch/l8/ms-in"))
FIXTURES = Path(__file__).parent / "fixtures"


def _pdf(stem: str) -> PDF:
    for directory in (FIXTURES, MS_IN):
        path = directory / f"{stem}.pdf"
        if path.exists():
            return pdfplumber.open(path)
    pytest.skip(f"{stem}.pdf is neither committed under tests/fixtures nor staged in {MS_IN}")


def _cells(stem: str, page_start: int = 2, rebuild: bool = True) -> list[tuple[int, str]]:
    """Every non-empty cell of every selected table: ``(page, text)``."""
    with _pdf(stem) as pdf:
        tables = select_tables_with_pages(pdf, page_start, rebuild_cells=rebuild)
    return [(page, cell) for page, table in tables for row in table for cell in row if cell]


# --- C1: font-aware glyphs --------------------------------------------------------------------


def test_current_desymbolize_reads_a_wingdings2_tick_as_greek_pi() -> None:
    # Documents the defect the font-aware path replaces: no font is consulted.
    assert desymbolize("\uf050") == ("Π", False)


@pytest.mark.parametrize(
    ("glyph", "font", "expected"),
    [
        ("\uf050", "ABCDEF+Wingdings2", TICK),
        ("\uf0fc", "ABCDEF+Wingdings", TICK),
        ("\uf0fb", "ABCDEF+Wingdings", CROSS),
        ("\uf04f", "ABCDEF+Wingdings2", CROSS),
        ("\uf053", "ABCDEF+Wingdings2", CROSS),
        ("\uf0b7", "ABCDEF+Symbol", "•"),
        ("\uf044", "ABCDEF+SymbolMT", "Δ"),
        ("\uf020", "ABCDEF+Wingdings2", " "),
        ("\uf0e0", "ABCDEF+Wingdings", "\u2192"),
        ("\uf8f7", "ABCDEF+Symbol", "\u00f7"),
        ("A", "ABCDEF+Arial", "A"),
    ],
)
def test_desymbolize_char_reads_the_glyph_in_its_own_font(
    glyph: str, font: str, expected: str
) -> None:
    assert desymbolize_char(glyph, font) == expected


@pytest.mark.parametrize(
    ("glyph", "font"),
    [
        ("\uf0fe", "ABCDEF+Wingdings"),  # a Wingdings glyph the schemes never print
        ("\uf050", "ABCDEF+Arial"),  # a PUA glyph in a font with no table
        ("\uf8ff", "ABCDEF+Symbol"),  # outside 0xF0xx and not a listed assembly glyph
    ],
)
def test_desymbolize_char_marks_an_unreadable_glyph_instead_of_dropping_it(
    glyph: str, font: str
) -> None:
    out = desymbolize_char(glyph, font)
    assert out == UNMAPPED_GLYPH
    assert contains_unmapped_glyph(f"a {out} b")


def test_a_wingdings_tick_is_never_dropped_in_the_default_path() -> None:
    # Pins the byte-identical default: the string-level path still drops 0xF0FC and flags it.
    assert desymbolize("a\uf0fc") == ("a", True)


# --- C2: render_answer_grid -------------------------------------------------------------------


def test_render_answer_grid_names_each_ticked_column_on_its_row() -> None:
    header = [None, "meiosis", "mitosis"]
    rows = [["P", TICK, ""], ["Q", "", TICK], ["R", "", TICK]]
    assert render_answer_grid(rows, header) == "P: meiosis\nQ: mitosis\nR: mitosis"


def test_render_answer_grid_joins_multi_line_labels_and_headers() -> None:
    header = ["example", "requires\nenergy", "substances\ncan cross"]
    rows = [["active\ntransport", TICK, TICK], ["osmosis", "", TICK], ["", "", ""]]
    assert render_answer_grid(rows, header) == (
        "active transport: requires energy, substances can cross\nosmosis: substances can cross"
    )


def test_render_answer_grid_keeps_text_cells_with_their_column_header() -> None:
    header = ["ion", "reagent", "observation"]
    rows = [["Fe2+", "NaOH", "green ppt"], ["Cu2+", "NaOH", "blue ppt"]]
    assert render_answer_grid(rows, header) == (
        "Fe2+: reagent NaOH, observation green ppt\nCu2+: reagent NaOH, observation blue ppt"
    )


def test_render_answer_grid_marks_a_cross_and_never_emits_the_scheme_semicolon() -> None:
    out = render_answer_grid([["P", CROSS, TICK]], [None, "meiosis", "mitosis"])
    assert out == f"P: {CROSS} meiosis, mitosis"
    assert ";" not in out


# --- C11: marker strip and emphasis ----------------------------------------------------------


def test_strip_trailing_mark_marker_drops_only_a_final_bracketed_mark() -> None:
    text = "all have 2 electrons in their outer shell (1)\n(1)\nuse excess (magnesium) (1)\n2.8 (1)"
    assert strip_trailing_mark_marker(text) == (
        "all have 2 electrons in their outer shell\n(1)\nuse excess (magnesium)\n2.8"
    )


def test_strip_trailing_mark_marker_leaves_text_without_a_marker_alone() -> None:
    assert strip_trailing_mark_marker("Ca(OH)2 (1) is used") == "Ca(OH)2 (1) is used"


def test_required_words_in_returns_the_emphasised_runs_the_point_holds() -> None:
    emphasis = ("excess", "kinetic", "particles")
    assert required_words_in("use excess magnesium", emphasis) == ["excess"]
    assert required_words_in("none here", emphasis) == []


# --- synthetic characters: scripts, glyphs, emphasis (no PDF needed) ----------------------------


def _char(
    text: str, x0: float, *, top: float = 100.0, size: float = 11.0, font: str = "Arial"
) -> dict:
    """A pdfplumber-style character: width 0.55 of its size, height equal to its size."""
    return {
        "text": text,
        "x0": x0,
        "x1": x0 + 0.55 * size,
        "top": top,
        "bottom": top + size,
        "doctop": top,
        "size": size,
        "fontname": font,
        "upright": True,
    }


def _line(spec: list[tuple[str, str]]) -> list[dict]:
    """Characters laid out left to right; kind is "n" (body), "sub" or "sup"."""
    out: list[dict] = []
    x = 50.0
    for text, kind in spec:
        if kind == "n":
            c = _char(text, x)
        elif kind == "sub":
            c = _char(text, x, top=104.2, size=7.0)
        else:
            c = _char(text, x, top=100.0, size=7.0)  # bottom well above the base's bottom
        out.append(c)
        x = c["x1"]
    return out


def _text(spec: list[tuple[str, str]]) -> str:
    return _cell_text(_line(spec))[0]


def test_subscript_digits_stay_inline_as_plain_digits() -> None:
    spec = [
        ("C", "n"),
        ("O", "n"),
        ("2", "sub"),
        (" ", "n"),
        ("+", "n"),
        (" ", "n"),
        ("H", "n"),
        ("2", "sub"),
        ("O", "n"),
    ]
    assert _text(spec) == "CO2 + H2O"


def test_superscript_digits_and_charges_become_unicode() -> None:
    assert _text([("1", "n"), ("0", "n"), ("2", "sup"), ("1", "sup")]) == "10²¹"
    assert _text([("F", "n"), ("e", "n"), ("3", "sup"), ("+", "sup")]) == "Fe³⁺"
    assert _text([("c", "n"), ("m", "n"), ("-", "sup"), ("3", "sup")]) == "cm⁻³"


def test_superscript_letters_use_modifier_letters_and_fall_back_to_a_caret() -> None:
    assert _text([("I", "n"), ("A", "sup")]) == "Iᴬ"
    assert _text([("X", "n"), ("C", "sup")]) == "X^C"  # no Unicode form for a raised capital C


def test_a_lone_raised_o_is_the_degree_sign() -> None:
    assert _text([("3", "n"), ("0", "n"), ("o", "sup"), ("C", "n")]) == "30°C"


def test_text_that_is_merely_small_is_left_alone() -> None:
    small = [_char("a", 50.0, size=7.0), _char("b", 54.0, size=7.0)]
    assert _cell_text(small)[0] == "ab"
    level = [_char("x", 50.0), _char("2", 56.0, top=102.0, size=7.0)]  # centre within 0.1 x size
    assert _cell_text(level)[0] == "x2"


def test_a_script_with_nothing_to_its_left_is_not_attached() -> None:
    chars = [_char("2", 50.0, top=104.2, size=7.0), _char("C", 55.0), _char("a", 61.0)]
    assert "2" not in _cell_text(chars)[0].splitlines()[0]


def test_a_small_space_does_not_open_a_line_or_add_a_gap() -> None:
    chars = _line([("3", "n"), ("0", "n")])
    thin = _char("\u2009", chars[-1]["x1"], top=104.0, size=2.0)
    degree = _char("°", thin["x1"])
    assert _cell_text([*chars, thin, degree])[0] == "30°"


def test_a_wingdings_tick_is_read_in_its_font_and_an_unknown_glyph_is_marked() -> None:
    tick = _char("", 50.0, font="ABCDEF+Wingdings2")
    odd = _char("", 60.0, font="ABCDEF+Wingdings")
    assert _cell_text([tick])[0] == TICK
    assert contains_unmapped_glyph(_cell_text([odd])[0])


def test_bold_and_underlined_words_are_emphasised_but_a_wholly_bold_cell_is_not() -> None:
    bbox = (0.0, 90.0, 400.0, 130.0)
    words = []
    x = 50.0
    for word in ["use", "excess", "magnesium"]:
        for ch in word:
            font = "Arial-BoldMT" if word == "excess" else "ArialMT"
            c = _char(ch, x, font=font)
            words.append(c)
            x = c["x1"]
        space = _char(" ", x)
        words.append(space)
        x = space["x1"]
    assert _emphasised_runs(words, bbox, []) == ("excess",)
    all_bold = [{**c, "fontname": "Arial-BoldMT"} for c in words]
    assert _emphasised_runs(all_bold, bbox, []) == ()
    magnesium = [c for c in words if c["x0"] >= words[11]["x0"]]
    rule = {
        "x0": magnesium[0]["x0"],
        "x1": magnesium[-1]["x1"],
        "top": 110.2,
        "bottom": 110.8,
        "height": 0.6,
        "width": 40.0,
    }
    assert _emphasised_runs(words, bbox, [rule]) == ("excess magnesium",)
    border = {"x0": 0.0, "x1": 399.0, "top": 110.2, "bottom": 110.8, "height": 0.6, "width": 399.0}
    assert _emphasised_runs(words, bbox, [border]) == ("excess",)


class _Cells:
    def __init__(
        self,
        bbox: tuple[float, float, float, float],
        cells: list[tuple[float, float, float, float] | None],
    ):
        self.bbox = bbox
        self.rows = [type("Row", (), {"cells": cells})()]


def test_a_table_inside_another_tables_cell_is_nested_but_a_sibling_is_not() -> None:
    outer = _Cells((0, 0, 400, 300), [(0, 0, 100, 300), (100, 0, 400, 300)])
    grid = _Cells((150, 50, 350, 150), [(150, 50, 350, 150)])
    sibling = _Cells((0, 400, 400, 500), [(0, 400, 400, 500)])
    assert _nested_in_cells([outer, grid, sibling]) == {1: (0, 0, 1)}
    # A table that is the whole of the outer table's only cell is not nested in it.
    wrapper = _Cells((0, 0, 400, 300), [(0, 0, 400, 300)])
    assert _nested_in_cells([wrapper, _Cells((10, 10, 390, 290), [(10, 10, 390, 290)])]) == {}


# --- real PDFs: the red cases of the L8 repair plan --------------------------------------------


def test_real_pdf_wingdings2_tick_grid_is_one_line_per_row() -> None:
    # 0610_w22_ms_32 p6 2(b): "diffusion \uf050" (flattened, glyph soup) before the fix.
    cells = [text for page, text in _cells("0610_w22_ms_32") if page == 6]
    joined = "\n".join(cells)
    assert "Π" not in joined
    assert "\uf050" not in joined
    assert "diffusion: substances can cross the cell membrane" in joined
    assert "active transport: requires energy from respiration" in joined


def test_real_pdf_wingdings2_tick_grid_page_12() -> None:
    # 0610_w22_ms_32 p12 Q8: five rows, one tick each.
    joined = "\n".join(text for page, text in _cells("0610_w22_ms_32") if page == 12)
    assert "circulatory: organ system" in joined
    assert "sperm: cell" in joined
    assert "tree: organism" in joined


def test_real_pdf_wingdings_tick_is_kept_and_its_column_named() -> None:
    # 0610_s24_ms_42 p8 3(a)(i): ticks (Wingdings 0xF0FC) were silently dropped.
    joined = "\n".join(text for page, text in _cells("0610_s24_ms_42") if page == 8)
    assert "P: meiosis" in joined
    assert "Q: mitosis" in joined
    assert "\uf0fc" not in joined


def test_real_pdf_equation_subscripts_stay_inline() -> None:
    # 0610_m23_ms_42 4c: "6CO + 6H O → C H O + 6O ;;" with the digits on the next line.
    joined = "\n".join(text for _, text in _cells("0610_m23_ms_42"))
    assert "6CO2 + 6H2O" in joined.replace("  ", " ")


def test_real_pdf_formula_subscript_in_5070_answer() -> None:
    # 5070_s24_ms_22 8e: "E, CO" with the 2 pushed into the next point.
    joined = "\n".join(text for _, text in _cells("5070_s24_ms_22"))
    assert "CO2" in joined


def test_real_pdf_power_of_ten_is_a_superscript() -> None:
    # 5070_w25_ms_21 6b: "3.01 x 1021" is 3.01 x 10^21.
    joined = "\n".join(text for _, text in _cells("5070_w25_ms_21"))
    assert "10²¹" in joined


def test_default_path_is_untouched_by_the_new_keyword() -> None:
    with _pdf("0610_w22_ms_32") as pdf:
        a = select_tables_with_pages(pdf, 2)
        b = select_tables_with_pages(pdf, 2, rebuild_cells=False)
    assert a == b
    assert "Π" in "".join(c or "" for _, t in a for r in t for c in r)


def test_emphasis_is_parallel_to_the_rows() -> None:
    with _pdf("5070_s19_ms_21") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    for table in tables:
        assert len(table.emphasis) == len(table.rows)
        for row, runs in zip(table.rows, table.emphasis, strict=True):
            assert len(row) == len(runs)
            for text, cell_runs in zip(row, runs, strict=True):
                assert all(run in (text or "") for run in cell_runs)


def test_real_pdf_rebuilt_path_reads_a_plain_scheme_exactly_as_the_default_does() -> None:
    # No glyph or script in these two: rebuilding changes nothing outside a cell that held an
    # inner answer grid (0610_w21_ms_33 4(b) has one, now read as a grid instead of flattened).
    for stem in ("0610_w21_ms_33", "0610_w23_ms_51"):
        with _pdf(stem) as pdf:
            default = select_tables_with_pages(pdf, 2)
            rebuilt = select_tables_with_emphasis(pdf, 2)
        assert [page for page, _ in default] == [t.page for t in rebuilt], stem
        for (_, rows), table in zip(default, rebuilt, strict=True):
            assert len(rows) == len(table.rows), stem
            for r, (old_row, new_row) in enumerate(zip(rows, table.rows, strict=True)):
                for c, (old_cell, new_cell) in enumerate(zip(old_row, new_row, strict=True)):
                    if (r, c) not in table.grid_cells:
                        assert old_cell == new_cell, (stem, table.page, r, c)


def test_real_pdf_cid_tick_glyphs_read_as_ticks() -> None:
    # 0610_m19_ms_32 p11: Wingdings 2 ticks that pdfminer prints as "(cid:51)".
    joined = "\n".join(text for page, text in _cells("0610_m19_ms_32") if page == 11)
    assert "(cid:" not in joined
    assert "absorption: in animals, in plants" in joined
    assert "egestion: in animals" in joined


def test_real_pdf_text_grid_keeps_each_row_with_its_columns() -> None:
    # 0610_s19_ms_42 p6: a feature/adaptation grid whose rows run together without blank space.
    joined = "\n".join(text for page, text in _cells("0610_s19_ms_42") if page == 6)
    assert (
        "transparent / clear / no chloroplasts: adaptation allows light to pass through" in joined
    )
    assert "thin / flat: adaptation so less cytoplasm" in joined


def test_real_pdf_inner_grid_table_is_not_a_table_of_its_own() -> None:
    # 0610_w22_ms_32 p12: the grid is in the answer cell, so only the scheme table is selected.
    with _pdf("0610_w22_ms_32") as pdf:
        rebuilt = select_tables_with_emphasis(pdf, 2)
    on_page = [t for t in rebuilt if t.page == 12]
    assert all(row[0] != "example" for t in on_page for row in t.rows)
    assert any(t.grid_cells for t in on_page)
    (row, col) = next(iter(next(t.grid_cells for t in on_page if t.grid_cells)))
    cell = next(t.rows[row][col] for t in on_page if t.grid_cells)
    assert cell is not None
    assert "circulatory: organ system" in cell
    assert cell.rstrip().endswith(";;;;;")  # the scheme's own marks stay below the grid


def test_real_pdf_underlined_word_is_reported_as_emphasis() -> None:
    # 0610_s22_ms_41 p5 6(?): "denatur" is underlined in the scheme.
    with _pdf("0610_s22_ms_41") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    runs = [run for t in tables for row in t.emphasis for cell in row for run in cell]
    assert "denatur" in runs
    # Column headings and marks are printed wholly in bold: no word is singled out there.
    assert "Question" not in runs
    assert "Marks" not in runs


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ("excess", True),
        ("butyl ethanoate", True),
        ("kinetic energy", True),
        ("AND", False),
        ("OR", False),
        ("M1 AND", False),
        ("MP2", False),
        ("Any two marking points from", False),
        ("total of six from:", False),
        ("ALLOW", False),
        ("E", False),
    ],
)
def test_bold_scheme_structure_is_not_an_answer_word_to_require(run: str, expected: bool) -> None:
    assert _carries_emphasis(run) is expected


# --- review fixes: emphasis channels -------------------------------------------------------------


def _bold_words(spec: list[tuple[str, bool]]) -> list[dict]:
    """A printed line of words, each bold or plain, separated by plain spaces."""
    chars: list[dict] = []
    x = 50.0
    for word, bold in spec:
        for ch in word:
            c = _char(ch, x, font="Arial-BoldMT" if bold else "ArialMT")
            chars.append(c)
            x = c["x1"]
        space = _char(" ", x)
        chars.append(space)
        x = space["x1"]
    return chars


_CELL_BOX = (0.0, 90.0, 400.0, 130.0)


def test_a_bold_scheme_marker_is_never_an_underlined_required_word() -> None:
    # "8 AVP ;" printed with a bold "8 AVP": the old combined field offers "8 AVP" as a word the
    # student must write; the underline channel must stay empty.
    chars = _bold_words([("kinetic", False), ("energy", False), ("8", True), ("AVP", True)])
    channels = det_tables._emphasis_channels(chars, _CELL_BOX, [])
    assert channels.underlined == ()
    assert channels.bold == ()
    assert required_words_in("8 AVP ;", channels.underlined) == []
    assert _emphasised_runs(chars, _CELL_BOX, []) == ("8 AVP",)  # the deprecated combined field


def test_underline_and_bold_are_reported_in_separate_channels() -> None:
    chars = _bold_words([("use", False), ("excess", True), ("magnesium", False)])
    magnesium = [c for c in chars if c["x0"] >= chars[11]["x0"]]
    rule = {
        "x0": magnesium[0]["x0"],
        "x1": magnesium[-1]["x1"],
        "top": 110.2,
        "bottom": 110.8,
        "height": 0.6,
        "width": 40.0,
    }
    channels = det_tables._emphasis_channels(chars, _CELL_BOX, [rule])
    assert channels.underlined == ("magnesium",)
    assert channels.bold == ("excess",)
    assert channels.combined == ("excess magnesium",)
    assert channels.combined == _emphasised_runs(chars, _CELL_BOX, [rule])


def test_an_underlined_bold_word_is_in_both_channels() -> None:
    chars = _bold_words([("use", False), ("excess", True)])
    word = [c for c in chars if c["x0"] >= chars[4]["x0"] and c["text"].strip()]
    rule = {
        "x0": word[0]["x0"],
        "x1": word[-1]["x1"],
        "top": 110.2,
        "bottom": 110.8,
        "height": 0.6,
        "width": 40.0,
    }
    channels = det_tables._emphasis_channels(chars, _CELL_BOX, [rule])
    assert channels.underlined == ("excess",)
    assert channels.bold == ("excess",)


@pytest.mark.parametrize(
    "run",
    [
        "NOTE",
        "AVP",
        "8 AVP",
        "MARKS",
        "2 MARKS",
        "max",
        "max 2",
        "owtte",
        "ora",
        "ecf",
        "dep",
        "cao",
        "ii",
        "iv",
        "10",
        "6 and 7",
        "PQ",
        "AB",
        "CD",
        "XY",
        "DNA RNA",
        "S1",
        "AND",
        "M1",
    ],
)
def test_bold_scheme_structure_is_dropped_from_the_bold_channel(run: str) -> None:
    assert det_tables._carries_bold(run) is False


@pytest.mark.parametrize("run", ["excess", "butyl ethanoate", "kinetic energy", "Accuracy"])
def test_bold_answer_words_stay_in_the_bold_channel(run: str) -> None:
    assert det_tables._carries_bold(run) is True


def test_extracted_table_carries_the_two_channels_beside_the_deprecated_field() -> None:
    table = det_tables.ExtractedTable(page=1, rows=[])
    assert table.underlined == []
    assert table.bold == []
    assert "deprecated" in (det_tables.ExtractedTable.__doc__ or "").lower()


def test_real_pdf_bold_avp_is_in_the_deprecated_field_only() -> None:
    # 0610_w22_ms_32: a bold "AVP" marker. The merged field offers it as an emphasised word, the
    # bold channel filters it, and the underline channel holds only the underlined "recycling".
    with _pdf("0610_w22_ms_32") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    merged = [run for t in tables for row in t.emphasis for cell in row for run in cell]
    underlined = [run for t in tables for row in t.underlined for cell in row for run in cell]
    bold = [run for t in tables for row in t.bold for cell in row for run in cell]
    assert "AVP" in merged
    assert "AVP" not in bold
    assert underlined == ["recycling"]


def test_real_pdf_5070_bold_words_never_reach_the_underline_channel() -> None:
    # 5070_w25_ms_21 prints "gas", "burning", "pink solid" in bold and underlines nothing.
    with _pdf("5070_w25_ms_21") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    underlined = [run for t in tables for row in t.underlined for cell in row for run in cell]
    bold = [run for t in tables for row in t.bold for cell in row for run in cell]
    assert underlined == []
    assert "pink solid" in bold


def test_real_pdf_underlined_stems_are_in_the_underline_channel() -> None:
    # 0610_s24_ms_42: CAIE underlines the required words and stems ("denatur", "active site").
    with _pdf("0610_s24_ms_42") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    underlined = {run for t in tables for row in t.underlined for cell in row for run in cell}
    assert {"denatur", "active site", "hepatic portal vein"} <= underlined


def test_real_pdf_all_three_channels_are_parallel_to_the_rows() -> None:
    with _pdf("0610_s24_ms_42") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    for table in tables:
        for channel in (table.emphasis, table.underlined, table.bold):
            assert len(channel) == len(table.rows)
            for row, runs in zip(table.rows, channel, strict=True):
                assert len(row) == len(runs)
                for text, cell_runs in zip(row, runs, strict=True):
                    assert all(run in (text or "") for run in cell_runs)


# --- review fixes: rows with nothing ticked ------------------------------------------------------


def test_render_answer_grid_keeps_a_row_with_nothing_ticked_as_none() -> None:
    header = [None, "meiosis", "mitosis"]
    rows = [["P", TICK, ""], ["Q", "", ""], ["R", "", TICK]]
    assert render_answer_grid(rows, header) == "P: meiosis\nQ: (none)\nR: mitosis"


def test_render_answer_grid_still_skips_a_row_without_a_label_or_content() -> None:
    header = [None, "meiosis", "mitosis"]
    assert render_answer_grid([["", "", ""], ["P", TICK, ""]], header) == "P: meiosis"


def test_render_answer_grid_keeps_a_single_column_row_as_its_label() -> None:
    assert render_answer_grid([["P"], ["Q"]], ["x"]) == "P\nQ"


class _GridPage:
    """Just enough of a pdfplumber page for the grid readers: the ruled vertical edges."""

    def __init__(self, xs: list[float], top: float, bottom: float) -> None:
        self.edges = [
            {"orientation": "v", "x0": x, "x1": x, "top": top, "bottom": bottom} for x in xs
        ]


def _word_chars(text: str, x0: float, top: float, font: str = "ArialMT") -> list[dict]:
    chars: list[dict] = []
    x = x0
    for ch in text:
        c = _char(ch, x, top=top, font=font)
        chars.append(c)
        x = c["x1"]
    return chars


def _tick_grid(
    labels: list[tuple[str, float]],
    ticks: list[tuple[int, float]],
    heads: dict[int, str] | None = None,
    extra: list[dict] | None = None,
) -> str | None:
    """Render a synthetic two-tick-column grid: labels in column 0, ticks in columns 1 and 2."""
    bbox = (40.0, 90.0, 260.0, 260.0)
    page = _GridPage([40.0, 110.0, 180.0, 260.0], 90.0, 260.0)
    chars: list[dict] = []
    for text, top in labels:
        chars += _word_chars(text, 45.0, top)
    for col, top in ticks:
        chars.append(_char(TICK, (115.0, 185.0)[col - 1], top=top))
    for col, text in (heads or {}).items():
        chars += _word_chars(text, (115.0, 185.0)[col - 1], 92.0)
    chars += extra or []
    glyphs = [c for c in chars if not c["text"].isspace()]
    return det_tables._render_tick_grid(page, bbox, chars, glyphs)


def test_a_tick_grid_keeps_unticked_rows_above_the_first_tick_when_it_has_no_headings() -> None:
    labels = [("alpha", 100.0), ("beta", 130.0), ("gamma", 160.0), ("delta", 190.0)]
    out = _tick_grid(labels, [(1, 160.0), (2, 190.0)])
    assert out == "alpha: (none)\nbeta: (none)\ngamma: ✓\ndelta: ✓"


def test_a_tick_grid_with_column_headings_still_reads_them_as_headings() -> None:
    labels = [("alpha", 130.0), ("beta", 160.0)]
    out = _tick_grid(labels, [(1, 130.0), (2, 160.0)], heads={1: "yes", 2: "no"})
    assert out == "alpha: yes\nbeta: no"


def test_a_tick_grid_names_a_row_with_nothing_ticked_at_the_end() -> None:
    labels = [("alpha", 130.0), ("beta", 160.0), ("gamma", 190.0)]
    out = _tick_grid(labels, [(1, 130.0)], heads={1: "yes", 2: "no"})
    assert out == "alpha: yes\nbeta: (none)\ngamma: (none)"


def test_real_pdf_unticked_statements_of_a_tick_grid_are_kept() -> None:
    # 0610_m22_ms_32 p8: four statements, one ticked; the unticked ones used to vanish.
    # 0610_s19_ms_31 p11 ("valves"), 0610_m26_ms_42 p8 ("they are vertebrates"): same defect.
    cases = {
        "0610_m22_ms_32": [
            "Water is needed for respiration.: (none)",
            "Water is used to keep the temperature constant.: ✓",
            "Water is used to keep the pH constant.: (none)",
        ],
        "0610_s19_ms_31": ["blood towards heart: (none)", "valves: (none)"],
        "0610_m26_ms_42": ["they have lungs: (none)", "they are vertebrates: (none)"],
    }
    for stem, wanted in cases.items():
        joined = "\n".join(text for _, text in _cells(stem))
        for line in wanted:
            assert line in joined, (stem, line)


# --- review fixes: grid cells follow the stacked-marks split ----------------------------------


def _grid_row_fixture() -> tuple[SimpleNamespace, SimpleNamespace, dict]:
    """One table row: a label, an answer cell holding an inner grid and text, two stacked marks.

    The answer cell has the grid (printed 92-120) and "extra text" below it (printed at 130); the
    marks cell prints a mark at 92 and one at 130, so the row splits into two.
    """
    cells = [(0.0, 90.0, 50.0, 200.0), (50.0, 90.0, 250.0, 200.0), (250.0, 90.0, 300.0, 200.0)]
    chars = (
        _word_chars("Q1", 5.0, 92.0)
        + _word_chars("extra text", 70.0, 130.0)
        + _word_chars("1", 260.0, 92.0)
        + _word_chars("1", 260.0, 130.0)
    )
    row = SimpleNamespace(bbox=(0.0, 90.0, 300.0, 200.0), cells=cells)
    page = SimpleNamespace(chars=chars, rects=[], lines=[], edges=[])
    grid = SimpleNamespace(bbox=(60.0, 92.0, 240.0, 120.0))
    return page, SimpleNamespace(rows=[row]), {(0, 1): [grid]}


def test_grid_cells_follow_the_stacked_marks_split(monkeypatch: pytest.MonkeyPatch) -> None:
    page, table, grids = _grid_row_fixture()
    monkeypatch.setattr(det_tables, "_render_inner_grid", lambda _page, _grid: "P: x\nQ: y")
    built = det_tables._rebuilt_rows(page, table, grids, 40)
    assert built.rows == [["Q1", "P: x\nQ: y", "1"], [None, "extra text", "1"]]
    # Both parts hold text in the grid's column: the grid's lines may be in either of them.
    assert set(built.grid_cells) == {(0, 1), (1, 1)}


def test_a_split_part_with_nothing_in_the_grid_column_is_not_flagged() -> None:
    parts: list[list[str | None]] = [["Q1", "P: x", "1"], [None, None, "1"]]
    assert det_tables._grid_cell_positions(3, parts, [1], split=True) == [(3, 1)]
    assert det_tables._grid_cell_positions(3, parts[:1], [1], split=False) == [(3, 1)]


def test_a_text_grid_row_with_only_a_label_is_kept_bare_not_called_none() -> None:
    header = ["in Fig.", "name", "function"]
    rows = [["1.1", "", ""], ["A", "nucleus", "stores DNA"]]
    out = render_answer_grid(rows, header, empty_as_none=False)
    assert out == "1.1\nA: name nucleus, function stores DNA"


# --- review fixes: rendered and fallback grid cells are told apart ---------------------------


def test_a_rendered_grid_cell_is_not_a_fallback_cell(monkeypatch: pytest.MonkeyPatch) -> None:
    page, table, grids = _grid_row_fixture()
    monkeypatch.setattr(det_tables, "_render_inner_grid", lambda _page, _grid: "P: x\nQ: y")
    built = det_tables._rebuilt_rows(page, table, grids, 40)
    assert set(built.grid_cells) == {(0, 1), (1, 1)}
    assert built.grid_fallback_cells == []


def test_an_unreadable_grid_makes_its_cell_a_fallback_cell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page, table, grids = _grid_row_fixture()
    monkeypatch.setattr(det_tables, "_render_inner_grid", lambda _page, _grid: None)
    built = det_tables._rebuilt_rows(page, table, grids, 40)
    assert set(built.grid_cells) == set(built.grid_fallback_cells) != set()


def test_the_whole_cell_fallback_is_visible_not_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    # The grid reads, but the text beside it cannot be placed line by line: the cell is flattened
    # (the rendered grid is thrown away), so the caller must be told the cell is a fallback.
    page, _, _ = _grid_row_fixture()
    grid = SimpleNamespace(bbox=(60.0, 92.0, 240.0, 120.0))
    chars = [c for c in page.chars if 50.0 <= c["x0"] < 250.0]
    monkeypatch.setattr(det_tables, "_render_inner_grid", lambda _page, _grid: "P: x\nQ: y")
    monkeypatch.setattr(det_tables, "_cell_text", lambda cs: ("flat" if cs else "", []))
    cell = det_tables._cell_with_grids(page, chars, [grid])
    assert cell.text == "flat"
    assert cell.rendered is False
    ok = det_tables._cell_with_grids(page, [], [grid])
    assert ok.rendered is True


def test_extracted_table_has_a_grid_fallback_field() -> None:
    table = det_tables.ExtractedTable(page=1, rows=[])
    assert table.grid_fallback_cells == frozenset()


def test_real_pdf_rendered_grids_are_not_fallback_cells() -> None:
    with _pdf("0610_w22_ms_32") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    assert any(t.grid_cells for t in tables)
    assert all(not t.grid_fallback_cells for t in tables)


def test_real_pdf_an_unrenderable_grid_is_a_fallback_cell() -> None:
    # 0610_s19_ms_31 p10 holds the 6(c) method/example grid; the grid on p11 is rendered. The
    # copy on papers.xtremepape.rs draws the p10 grid so its layout cannot be read (it stays
    # flattened text). The papacambridge copy is ruled differently (more columns, blank rows) and
    # its p10 grid renders, one method per line; either way nothing is lost silently.
    with _pdf("0610_s19_ms_31") as pdf:
        tables = select_tables_with_emphasis(pdf, 2)
    fallback = {(t.page, rc) for t in tables for rc in t.grid_fallback_cells}
    grids = {(t.page, rc) for t in tables for rc in t.grid_cells}
    rendered = [
        t.rows[row][col]
        for t in tables
        if t.page == 10
        for row, col in t.grid_cells - t.grid_fallback_cells
    ]
    assert (10, (7, 3)) in fallback or any(
        (cell or "").startswith("natural: example abstinence / monitoring body temperature")
        for cell in rendered
    )
    assert fallback < grids
    assert any(page == 11 for page, _ in grids - fallback)


# --- review fixes: punctuation is never a superscript ------------------------------------------


@pytest.mark.parametrize("mark", [",", ".", ";", ":", "!", "?", "/", "*", "\u201d"])
def test_small_raised_punctuation_stays_punctuation_and_never_gets_a_caret(mark: str) -> None:
    out = _text([("v", "n"), ("o", "n"), ("l", "n"), (mark, "sup"), (" ", "n"), ("o", "n")])
    assert "^" not in out
    assert out == f"vol{mark} o"


def test_a_raised_digit_letter_or_sign_after_punctuation_is_still_a_superscript() -> None:
    assert _text([("F", "n"), ("e", "n"), ("3", "sup"), ("+", "sup")]) == "Fe³⁺"
    assert _text([("H", "n"), ("b", "n"), ("S", "sup")]) == "Hb^S"


def test_real_pdf_a_comma_after_a_word_is_not_a_caret() -> None:
    # 0610_w20_ms_51 and _61 print "total volume, of (enzyme) solution".
    for stem in ("0610_w20_ms_51", "0610_w20_ms_61"):
        joined = "\n".join(text for _, text in _cells(stem))
        assert "total volume, of" in joined, stem
        assert "volume^" not in joined, stem


# --- review fixes: a tick or word far from every row label is not given to the nearest one -----


def test_a_tick_far_from_every_label_makes_the_grid_unreadable_not_misassigned() -> None:
    labels = [("alpha", 100.0), ("beta", 130.0)]
    assert _tick_grid(labels, [(1, 235.0)]) is None


def test_a_word_far_from_every_label_makes_the_grid_unreadable() -> None:
    labels = [("alpha", 100.0), ("beta", 130.0)]
    stray = _word_chars("stray", 115.0, 235.0)
    assert _tick_grid(labels, [(1, 100.0)], extra=stray) is None


def test_a_tick_a_little_off_its_label_line_still_belongs_to_it() -> None:
    labels = [("alpha", 100.0), ("beta", 130.0)]
    assert _tick_grid(labels, [(1, 112.0)]) == "alpha: ✓\nbeta: (none)"


def test_a_tick_beside_any_line_of_a_wrapped_label_belongs_to_that_label() -> None:
    labels = [("line one", 100.0), ("line two", 112.0), ("line three", 124.0), ("beta", 190.0)]
    assert (
        _tick_grid(labels, [(1, 124.0), (2, 190.0)]) == "line one line two line three: ✓\nbeta: ✓"
    )


def test_punctuation_inside_a_run_of_subscripts_stays_on_the_line() -> None:
    sub = "sub"
    formula = [("H", "n"), ("2", sub), ("S", "n"), ("O", "n"), ("4", sub), ("/", sub)]
    formula += [("H", "n"), ("3", sub), ("P", "n"), ("O", "n"), ("4", sub)]
    assert _text(formula) == "H2SO4/H3PO4"
    expression = [(ch, "n") for ch in "it is CH"]
    expression += [("(", sub), ("1", sub), ("1", sub), ("\u00d7", sub), ("2", sub), (")", sub)]
    assert _text(expression) == "it is CH(11\u00d72)"


def test_real_pdf_subscripted_punctuation_stays_inline() -> None:
    # 5070_s21_ms_22 "C11H(11 x 2) + 2" and 5070_s26_ms_21 "H2SO4/H3PO4/(concentrated)".
    joined = "\n".join(text for _, text in _cells("5070_s21_ms_22"))
    assert "it is C11H(11 \u00d7 2) + 2" in joined
    joined = "\n".join(text for _, text in _cells("5070_s26_ms_21"))
    assert "ALLOW H2SO4/H3PO4/(concentrated)" in joined


# --- review fixes: dingbat fonts with a simple encoding ----------------------------------------


@pytest.mark.parametrize(
    ("glyph", "font", "expected"),
    [
        ("\u00fc", "ABCDEF+Wingdings", TICK),  # 0xFC as WinAnsi "u with diaeresis"
        ("\u00fb", "ABCDEF+Wingdings", CROSS),
        ("\u00e0", "ABCDEF+Wingdings", "\u2192"),
        ("P", "ABCDEF+Wingdings2", TICK),
        ("O", "ABCDEF+Wingdings2", CROSS),
        ("S", "ABCDEF+Wingdings-2", CROSS),
        ("3", "ABCDEF+ZapfDingbats", TICK),
        ("\u2713", "ABCDEF+Wingdings-Regular", "\u2713"),  # a real Unicode tick is left alone
        ("\u2192", "ABCDEF+Wingdings-Regular", "\u2192"),
        ("\u00fc", "ABCDEF+Arial", "\u00fc"),  # the same code in an ordinary font is a letter
        ("P", "ABCDEF+Arial", "P"),
        (" ", "ABCDEF+Wingdings", " "),
    ],
)
def test_a_dingbat_font_with_a_simple_encoding_is_read_by_code(
    glyph: str, font: str, expected: str
) -> None:
    assert desymbolize_char(glyph, font) == expected


@pytest.mark.parametrize(
    ("glyph", "font"),
    [
        ("A", "ABCDEF+Wingdings"),  # a Wingdings code the schemes never print
        ("a", "ABCDEF+Wingdings2"),
        ("1", "ABCDEF+Wingdings3"),  # a dingbat font with no table at all
        ("A", "ABCDEF+Wingdings-Regular"),
    ],
)
def test_an_unlisted_code_in_a_dingbat_font_is_marked_not_passed_through(
    glyph: str, font: str
) -> None:
    assert desymbolize_char(glyph, font) == UNMAPPED_GLYPH


def test_a_font_name_with_a_dash_or_comma_picks_the_same_cid_map_as_the_glyph_table() -> None:
    assert desymbolize_char("(cid:51)", "ABCDEF+Wingdings-2") == TICK
    assert desymbolize_char("(cid:51)", "ABCDEF+Wingdings,2") == TICK
    assert desymbolize_char("(cid:57)", "ABCDEF+Wingdings") == TICK
    assert desymbolize_char("(cid:171)", "ABCDEF+Arial,Bold") == "\u2026"


# --- T0.2: text grids with no heading row, or with headings over every column ----------------


def _text_grid(cells: list[list[str]], xs: list[float] | None = None) -> str | None:
    """Render a synthetic ruled text grid: one band per entry of ``cells``, 30 pt apart."""
    xs = xs or [40.0, 200.0, 280.0, 360.0][: len(cells[0]) + 1]
    page = _GridPage(xs, 90.0, 100.0 + 30.0 * len(cells))
    bbox = (xs[0], 90.0, xs[-1], 100.0 + 30.0 * len(cells))
    chars: list[dict] = []
    for band, row in enumerate(cells):
        for col, text in enumerate(row):
            if text:
                chars += _word_chars(text, xs[col] + 5.0, 100.0 + 30.0 * band)
    glyphs = [c for c in chars if not c["text"].isspace()]
    return det_tables._render_text_grid(page, bbox, chars, glyphs)


def test_a_text_grid_with_headings_still_reads_its_first_column_as_row_labels() -> None:
    out = _text_grid([["function", "name"], ["stores urine", "bladder ;"], ["filters", "kidney"]])
    assert out == "stores urine: name bladder ;\nfilters: name kidney"


def test_a_text_grid_without_a_heading_row_keeps_its_first_row() -> None:
    # 0610_w20_ms_43 p8: the given row "producers | 2" was read as the header, so it vanished
    # and its "2" was put in front of every answer below it.
    out = _text_grid([["producers", "2"], ["consumers", "5 ;"], ["trophic levels", "4 ;"]])
    assert out == "producers: 2\nconsumers: 5 ;\ntrophic levels: 4 ;"


def test_a_text_grid_with_one_answer_row_keeps_its_first_heading() -> None:
    # 0610_w22_ms_31 p16: "glucose | protein" over the elements in each; the first cell was
    # read as a row label and "glucose" was lost.
    out = _text_grid([["glucose", "protein"], ["C H O ;", "C H O N ;"]])
    assert out == "glucose C H O ;, protein C H O N ;"


def test_a_text_grid_with_numbers_under_every_heading_keeps_its_first_heading() -> None:
    # 0620_s25_ms_41 p8: "electron | neutron | proton" over the numbers of each particle.
    out = _text_grid([["electron", "neutron", "proton"], ["19", "20", "19"], ["18", "22", "19"]])
    assert out == "electron 19, neutron 20, proton 19\nelectron 18, neutron 22, proton 19"


def test_a_heading_row_with_numbers_over_an_empty_corner_stays_a_heading_row() -> None:
    out = _text_grid([["", "2019", "2020"], ["sales", "5", "6"], ["costs", "3", "4"]])
    assert out == "sales: 2019 5, 2020 6\ncosts: 2019 3, 2020 4"


def test_a_first_band_with_mark_labels_like_the_rows_below_is_an_answer_row() -> None:
    header = ["M1 increases", "M3 no change"]
    rows = [["M2 increases", "M4 increases"]]
    assert det_tables._first_band_is_data(header, rows)
    assert det_tables._first_band_is_data(["M1 increase (1)", ""], [["M2 decrease (1)", ""]])
    # A heading opened by a mark label over a value is still a heading.
    assert not det_tables._first_band_is_data(["M1 relative charge", "M2 mass"], [["0", "1"]])
    reading = [["cool", "36 (35 \u2013 37)"]]
    assert not det_tables._first_band_is_data(["cup", "start / mm"], reading)


def test_a_first_column_of_words_under_headings_stays_the_row_labels() -> None:
    header = ["type of food", "protein test"]
    rows = [["X", "purple"], ["Y", "blue-black"]]
    assert not det_tables._first_column_is_data(header, rows)
    assert not det_tables._first_column_is_data(["", "6Li"], [["protons", "3"], ["e", "3"]])


def test_real_pdf_text_grids_keep_every_row_and_heading() -> None:
    cases = {
        "0610_w20_ms_43": [
            "the number of different producers: 2",
            "the number of different secondary consumers: 5 ;",
        ],
        "0610_w22_ms_41": ["Orcinus orca: E", "Myrmecophaga tridactyla: F"],
        "0610_w22_ms_31": [
            "glucose carbon hydrogen oxygen ;, protein carbon hydrogen oxygen nitrogen ;"
        ],
    }
    for stem, wanted in cases.items():
        joined = "\n".join(text for _, text in _cells(stem))
        for line in wanted:
            assert line in joined, (stem, line)


def test_a_one_row_grid_with_a_worded_first_cell_keeps_it_as_the_row_label() -> None:
    # 0625_w21_ms_33 p9: "situation | form of energy stored" over one worded row.
    out = _text_grid([["situation", "form of energy"], ["a piece of coal", "chemical"]])
    assert out == "a piece of coal: form of energy chemical"


def test_a_bare_name_like_c60_is_not_a_mark_label() -> None:
    assert det_tables._grid_kind("M1 increases") == "label"
    assert det_tables._grid_kind("C60") is None
    assert det_tables._grid_kind("B12") is None


# --- T0.2 follow-ups ---------------------------------------------------------------------------


def test_a_worded_grid_whose_first_row_recurs_below_has_no_heading_row() -> None:
    # 0610_m23_ms_42 p6: enzyme | substrate | product, printed without headings.
    out = _text_grid(
        [
            ["pepsin", "protein", "amino acids"],
            ["lipase", "fats", "fatty acid"],
            ["trypsin", "protein", "amino acids"],
        ]
    )
    assert out == (
        "pepsin: protein, amino acids\nlipase: fats, fatty acid\ntrypsin: protein, amino acids"
    )


def test_a_heading_that_never_recurs_below_stays_a_heading() -> None:
    header = ["enzyme", "substrate", "product"]
    rows = [["pepsin", "protein", "amino acids"], ["lipase", "fats", "fatty acid"]]
    assert not det_tables._first_band_is_data(header, rows)


def test_a_grid_with_no_printed_text_is_left_unread() -> None:
    # 0580 draws answer diagrams as ruled grids (0580_s23_ms_13 p4): only spaces inside.
    page = _GridPage([40.0, 120.0, 200.0], 90.0, 160.0)
    chars = [_char(" ", 50.0, top=100.0), _char(" ", 130.0, top=100.0)]
    assert det_tables._render_text_grid(page, (40.0, 90.0, 200.0, 160.0), chars, []) is None


def test_word_spaces_inside_a_subscript_run_stay_in_the_formula() -> None:
    # 5070_s21_ms_22: "C11H(11 x 2) + 2", the spaces printed at the subscripts' height.
    spec = [(ch, "n") for ch in "fits the formula / it is C"] + [("1", "sub"), ("1", "sub")]
    spec += [("H", "n")]
    spec += [(ch, "sub") for ch in "(11 \u00d7 2) + 2"]
    chars: list[dict] = []
    x = 50.0
    for text, kind in spec:
        c = _char(text, x) if kind == "n" else _char(text, x, top=104.2, size=7.0)
        if text == " " and kind == "sub":
            c["x1"] = x + 1.9  # as printed: a 7 pt space is under 2 pt wide
        chars.append(c)
        x = c["x1"]
    assert _cell_text(chars)[0] == "fits the formula / it is C11H(11 \u00d7 2) + 2"


def test_a_thin_space_inside_a_subscript_run_is_still_dropped() -> None:
    # 5070_s26_ms_21 kerns the subscripted "/" of "H2SO4/H3PO4" with thin spaces.
    chars = _line([("H", "n"), ("2", "sub"), ("S", "n"), ("O", "n"), ("4", "sub")])
    x = chars[-1]["x1"]
    for text in ("\u2009", "/", "\u2009"):
        chars.append({**_char(text, x, top=104.2, size=7.0), "x1": x + 1.5})
        x += 1.5
    for text, kind in (("H", "n"), ("3", "sub"), ("P", "n"), ("O", "n"), ("4", "sub")):
        c = _char(text, x) if kind == "n" else _char(text, x, top=104.2, size=7.0)
        chars.append(c)
        x = c["x1"]
    assert _cell_text(chars)[0] == "H2SO4/H3PO4"
