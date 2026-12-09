"""Extraction of the 0610 / 5070 mark-scheme cells: glyphs, sub/superscripts, grids, markers.

The pure-function tests run everywhere. The ``real PDF`` tests read the staged Cambridge
schemes under ``LEMELY_L8_MS_IN`` (default: the L8 scratch directory) and skip when a PDF is
absent, so CI, which has no corpus, skips them; they are the red cases of the L8 repair plan.
"""

from __future__ import annotations

import os
from pathlib import Path

import pdfplumber
import pytest
from pdfplumber.pdf import PDF

from lemely.io.det.symbols import (
    CROSS,
    TICK,
    UNMAPPED_GLYPH,
    contains_unmapped_glyph,
    desymbolize,
    desymbolize_char,
)
from lemely.io.det.tables import (
    render_answer_grid,
    required_words_in,
    select_tables_with_emphasis,
    select_tables_with_pages,
    strip_trailing_mark_marker,
)

MS_IN = Path(os.environ.get("LEMELY_L8_MS_IN", "/home/sico/.cache/lemely-synth/scratch/l8/ms-in"))


def _pdf(stem: str) -> PDF:
    path = MS_IN / f"{stem}.pdf"
    if not path.exists():
        pytest.skip(f"{path} not staged")
    return pdfplumber.open(path)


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
        ("\uf8f7", "ABCDEF+Symbol"),  # outside 0xF0xx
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
