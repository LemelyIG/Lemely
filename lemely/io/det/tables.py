"""Table selection: filter out embedded grids from mark-scheme PDFs.

pdfplumber sometimes detects *multiple* tables on a single page when a
data/display grid (e.g. a logic-gate truth table) is embedded inside the
mark-scheme table, or simply because two consecutive questions' mark-scheme
tables both land on the same physical page (common when a question is short,
e.g. a 1-2 mark question directly followed by the next question's header row
lower on the page).

Strategy: for each page, keep **every** table that individually qualifies as
a mark-scheme table.  A table qualifies when:
  - It has at least 2 rows with 2+ non-empty cells, AND
  - Either a marks column is detectable (via ``is_marks_column``) OR a
    header row contains standard mark-scheme keywords.

Non-qualifying tables (embedded truth tables / data grids, which have
neither a marks column nor mark-scheme header tokens) are dropped. Note this
function previously kept only the *first* qualifying table per page and
dropped any subsequent ones as "embedded content" — that was wrong: a
second, independently-qualifying table on the same page is a second
legitimate question block, not embedded content. The qualification check
above is what actually distinguishes real mark-scheme tables from grids;
capping at one-per-page silently dropped whole questions whenever a paper's
layout put two of them on one page (confirmed via
``0625_w24_ms_41.pdf``, where question 2's entire table was discarded this
way).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from operator import itemgetter
from typing import TYPE_CHECKING, Any, NamedTuple

from pdfplumber.utils.clustering import cluster_objects
from pdfplumber.utils.text import extract_text, extract_words

from lemely.io.det.marks import is_marks_column, parse_marks_cell
from lemely.io.det.symbols import CROSS, TICK, desymbolize, desymbolize_char

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

# Keywords that strongly indicate a row is a mark-scheme column header.
_MS_HEADER_TOKENS: frozenset[str] = frozenset({"question", "answer", "marks", "guidance", "notes"})


def _has_header_row(table: list[list[str | None]]) -> bool:
    """Return True if any row looks like a standard mark-scheme header."""
    for row in table[:3]:  # only inspect the first few rows
        cells_lower = {(c or "").strip().lower() for c in row}
        if cells_lower & _MS_HEADER_TOKENS:
            return True
    return False


def _has_marks_column(table: list[list[str | None]], max_value: int) -> bool:
    """Return True if the table has a detectable marks column."""
    if not table:
        return False
    ncols = max(len(r) for r in table)
    for c in range(ncols - 1, -1, -1):
        col_values = [(r[c] if c < len(r) else None) or "" for r in table]
        non_empty = [v.strip() for v in col_values if v.strip()]
        if non_empty and is_marks_column(col_values, max_value):
            return True
    return False


def _has_enough_data_rows(table: list[list[str | None]], min_rows: int = 2) -> bool:
    """Return True if the table has at least *min_rows* rows with 2+ non-empty cells."""
    count = 0
    for row in table:
        if row and sum(1 for c in row if (c or "").strip()) >= 2:
            count += 1
            if count >= min_rows:
                return True
    return False


def qualifies_as_mark_scheme_table(table: list[list[str | None]], max_mark: int = 40) -> bool:
    """Return True if *table* looks like a primary mark-scheme table."""
    if not _has_enough_data_rows(table):
        return False
    return _has_header_row(table) or _has_marks_column(table, max_mark)


def _desymbolize_table(table: list[list[str | None]]) -> list[list[str | None]]:
    """Recover Symbol-font glyphs in every cell of a qualifying table.

    Applied at selection time so *every* downstream consumer of a
    mark-scheme table — the marking engine as much as the P4 question-bank
    ingest — sees "Δ" and "×" rather than the raw private-use-area
    codepoints pdfplumber hands back for CAIE's embedded Symbol subset font.
    Before this, 26 banked question rows carried mangled marking points, and
    the marker was reading the same garbage.

    Qualification runs on the *pre*-conversion table deliberately: the checks
    look at header words and numeric marks columns, neither of which contains
    Symbol glyphs, so converting first would only add work.
    """
    return [[desymbolize(cell)[0] if cell else cell for cell in row] for row in table]


#: One printed line of a table cell: distance from the top of the page, text.
Line = tuple[float, str]

# A line belongs to a mark when it starts no higher than this far above the
# mark's own line. Superscripts sit a few points above their line; the next
# real line is at least a full line height (about 12 points) away.
_LINE_SLACK = 5.0


def _is_stacked_marks(texts: list[str], max_mark: int) -> bool:
    """True for two or more lines that are each one plain, unbracketed mark."""
    return len(texts) > 1 and all(
        not text.strip().startswith("(") and parse_marks_cell(text, max_mark) is not None
        for text in texts
    )


def split_row_at_mark_lines(cells: list[list[Line]], max_mark: int) -> list[list[str]] | None:
    """Split one table row into one row per mark stacked in its marks cell.

    Cambridge prints each mark level with the first line of the criterion it
    credits, so every line of the other cells goes to the last mark printed at
    or above it; lines above the first mark go to the first. Returns ``None``,
    leaving the row as extracted, unless every mark has answer text of its own:
    bracketed (alternative) marks, a mark whose criterion sits in another row,
    and a column of digits with nothing beside it are not split.
    """
    # The marks cell is the rightmost cell that holds marks and nothing else. A
    # single mark there means stacked digits further left are answer content.
    marks_at = next(
        (
            index
            for index in range(len(cells) - 1, 0, -1)
            if cells[index]
            and all(parse_marks_cell(text, max_mark) is not None for _, text in cells[index])
        ),
        None,
    )
    if marks_at is None or not _is_stacked_marks([text for _, text in cells[marks_at]], max_mark):
        return None
    starts = [top - _LINE_SLACK for top, _ in cells[marks_at]]

    def band(top: float) -> int:
        return max(0, sum(1 for start in starts if top >= start) - 1)

    label_at = next((index for index, cell in enumerate(cells) if cell), marks_at)
    rows = [["" for _ in cells] for _ in starts]
    for index, cell in enumerate(cells):
        for position, (top, text) in enumerate(cell):
            at = position if index == marks_at else band(top)
            rows[at][index] = f"{rows[at][index]}\n{text}" if rows[at][index] else text
    for row in rows:
        described = any(text for index, text in enumerate(row) if label_at < index < marks_at)
        if not described:
            return None
    return rows


def _cell_lines(page: Any, bbox: Any, text: str | None) -> list[Line] | None:
    """The lines of ``text`` with where each is printed, or None if that is unclear.

    The characters inside the cell are grouped into printed lines by height; the
    result is used only when it reproduces the extracted lines exactly.
    """
    if not text or bbox is None:
        return []
    x0, top, x1, bottom = bbox
    chars = [
        char
        for char in page.chars
        if not char["text"].isspace()
        and x0 <= (char["x0"] + char["x1"]) / 2 < x1
        and top <= (char["top"] + char["bottom"]) / 2 < bottom
    ]
    printed = cluster_objects(chars, itemgetter("top"), 3)
    wanted = ["".join(line.split()) for line in text.splitlines()]
    found = ["".join(c["text"] for c in sorted(line, key=itemgetter("x0"))) for line in printed]
    if found != wanted:
        return None
    return [
        (min(float(c["top"]) for c in line), extracted)
        for line, extracted in zip(printed, text.splitlines(), strict=True)
    ]


def _split_stacked_marks(
    page: Any, tables: list[list[list[str | None]]], max_mark: int
) -> list[list[list[str | None]]]:
    """Apply :func:`split_row_at_mark_lines` to the rows of ``tables`` that need it."""

    def stacked(row: list[str | None]) -> bool:
        return any(_is_stacked_marks((cell or "").splitlines(), max_mark) for cell in row[1:])

    if not any(stacked(row) for table in tables for row in table):
        return tables
    found = page.find_tables()
    if len(found) != len(tables):
        return tables
    out: list[list[list[str | None]]] = []
    for table, geometry in zip(tables, found, strict=True):
        if len(geometry.rows) != len(table):
            out.append(table)
            continue
        rows: list[list[str | None]] = []
        for row, row_geometry in zip(table, geometry.rows, strict=True):
            split = None
            if stacked(row) and len(row_geometry.cells) == len(row):
                cells = [
                    _cell_lines(page, bbox, text)
                    for bbox, text in zip(row_geometry.cells, row, strict=True)
                ]
                if all(cell is not None for cell in cells):
                    split = split_row_at_mark_lines([cell or [] for cell in cells], max_mark)
            if split is None:
                rows.append(row)
            else:
                rows.extend([[cell or None for cell in part] for part in split])
        out.append(rows)
    return out


def select_tables(
    pdf: Any,
    page_start: int,
    max_mark: int = 40,
) -> list[list[list[str | None]]]:
    """Collect mark-scheme tables from PDF pages starting at *page_start*.

    Every table on every page that individually qualifies as a mark-scheme
    table (see module docstring) is kept — a page may legitimately contain
    more than one (e.g. a short question ending partway down a page,
    followed by the next question's table further down the same page).
    Non-qualifying tables (embedded grids) are dropped regardless of position.

    Falls back to page ``page_start - 1`` when no tables are found at
    ``page_start`` (handles short documents or unusual GMP layouts).

    Returns a flat list of tables (each table is a list of rows).
    """
    return [table for _, table in select_tables_with_pages(pdf, page_start, max_mark)]


def select_tables_with_pages(
    pdf: Any,
    page_start: int,
    max_mark: int = 40,
    *,
    rebuild_cells: bool = False,
) -> list[tuple[int, list[list[str | None]]]]:
    """:func:`select_tables`, each table paired with its 1-based page number.

    ``rebuild_cells`` (off by default, so every subject that does not ask for it reads exactly
    as before) rebuilds each cell from the page's characters: font-aware tick and cross glyphs,
    inline sub- and superscripts, inner answer grids one line per row. See
    :func:`select_tables_with_emphasis`.
    """
    if rebuild_cells:
        return [
            (table.page, table.rows)
            for table in select_tables_with_emphasis(pdf, page_start, max_mark)
        ]
    pages = pdf.pages

    for start in (page_start, max(0, page_start - 1)):
        all_tables: list[tuple[int, list[list[str | None]]]] = []
        for number, page in enumerate(pages[start:], start=start + 1):
            page_tables = _split_stacked_marks(page, page.extract_tables(), max_mark)
            for tbl in page_tables:
                if qualifies_as_mark_scheme_table(tbl, max_mark):
                    all_tables.append((number, _desymbolize_table(tbl)))
        if all_tables:
            return all_tables

    return []


# ---------------------------------------------------------------------------------------------
# 0610 / 5070 extraction: cells rebuilt from the page's characters (opt-in, see the callers)
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ExtractedTable:
    """A mark-scheme table read from the page's characters rather than pdfplumber's cell text.

    ``underlined`` and ``bold`` are the two emphasis channels, parallel to ``rows`` (same
    ``[r][c]`` shape, each run a verbatim substring of ``rows[r][c]``). Only the underline channel
    marks words CAIE requires (a stem such as "diffus", a term such as "active site"); bold is
    mostly scheme structure ("NOTE", "AVP", "PQ", "2 MARKS", headings) and must never be turned
    into required words. ``emphasis`` is the two channels merged and is DEPRECATED: it offers
    bold scheme markers ("8 AVP") as if they were required words. Read ``underlined``.
    """

    #: 1-based page number.
    page: int
    #: The rows, in the shape :func:`select_tables_with_pages` returns.
    rows: list[list[str | None]]
    #: DEPRECATED, use ``underlined``. ``emphasis[r][c]``: the underlined or bold runs printed in
    #: that cell, in printed order (adjacent underlined and bold words form one run).
    emphasis: list[list[tuple[str, ...]]] = field(default_factory=list)
    #: ``(r, c)`` of every cell that held an inner answer grid (rendered or not).
    grid_cells: frozenset[tuple[int, int]] = frozenset()
    #: The subset of ``grid_cells`` whose grid was NOT fully rendered, so the cell is flattened
    #: text (a grid whose layout could not be read, or a cell whose rendered grid had to be
    #: discarded). The other ``grid_cells`` hold rendered "label: ..." lines.
    grid_fallback_cells: frozenset[tuple[int, int]] = frozenset()
    #: ``underlined[r][c]``: the underlined runs printed in that cell, in printed order. This is
    #: the only channel to build required words from.
    underlined: list[list[tuple[str, ...]]] = field(default_factory=list)
    #: ``bold[r][c]``: the bold runs printed in that cell with the common scheme structure (NOTE,
    #: AVP, MARKS, max, owtte, ora, ecf, dep, cao, roman numerals, bare numbers, runs made only of
    #: capital letters) filtered out. Still noisy (headings, sentences): never required words.
    bold: list[list[tuple[str, ...]]] = field(default_factory=list)


def select_tables_with_emphasis(
    pdf: Any,
    page_start: int,
    max_mark: int = 40,
) -> list[ExtractedTable]:
    """:func:`select_tables_with_pages` for 0610 and 5070, cells rebuilt from the characters.

    Text contract: subscripts are plain digits ("CO2"), superscripts are Unicode ("10²¹",
    "Fe³⁺"), ticks and crosses are "✓" and "✗", any other glyph that cannot be read is
    ``symbols.UNMAPPED_GLYPH``, and an inner answer grid is one line per printed row. A table
    printed inside another table's cell is dropped: its text is in that cell.
    """
    pages = pdf.pages
    for start in (page_start, max(0, page_start - 1)):
        found: list[ExtractedTable] = []
        for number, page in enumerate(pages[start:], start=start + 1):
            found.extend(
                table
                for table in _rebuilt_page_tables(page, number, max_mark)
                if qualifies_as_mark_scheme_table(table.rows, max_mark)
            )
        if found:
            return found
    return []


# --- characters: font-aware glyphs, sub- and superscripts ----------------------------------------

#: A character smaller than this fraction of the cell's body size is a sub- or superscript
#: candidate (CAIE sets them at about 0.63 of the body size).
_SCRIPT_RATIO = 0.8
#: A script sits at most this far (points) to the right of the character it belongs to.
_SCRIPT_GAP = 2.0
#: Its centre must be this fraction of the body size above (superscript) or below (subscript) the
#: centre of that base character; closer than that is just small text.
_SCRIPT_OFFSET = 0.1
_SUPERSCRIPT_FROM = "0123456789+-\u2212\u2013=()abcdefghijklmnoprstuvwxyzABDEGHIJKLMNOPRTUVW"
_SUPERSCRIPT_TO = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂ"
_SUPERSCRIPT = str.maketrans(_SUPERSCRIPT_FROM, _SUPERSCRIPT_TO)
#: A lone raised "o" is the degree sign (5070_s20_ms_22 prints "115 to 130 (oC)" that way).
_DEGREE_SIGNS = frozenset({"o", "\u03bf", "\u00b0"})
_Char = dict[str, Any]


def _centre(char: _Char) -> float:
    return (float(char["top"]) + float(char["bottom"])) / 2


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _read_glyphs(chars: list[_Char]) -> list[_Char]:
    """Each private-use glyph read in its own font (copies only the characters that change)."""
    out: list[_Char] = []
    for char in chars:
        text = desymbolize_char(char["text"], char.get("fontname", ""))
        out.append(char if text == char["text"] else {**char, "text": text})
    return out


def _can_be_superscript(text: str) -> bool:
    """True for a glyph that can be a superscript.

    A letter, a digit, a sign or bracket with a Unicode superscript form, or the degree sign.
    Punctuation never is: a small raised comma after "volume" is a comma, not "^,". (A lowered
    small glyph of any kind stays a subscript: it is only moved onto its line, its text is not
    changed, and it keeps the "/" and "×" inside a subscripted formula such as "H2SO4/H3PO4".)
    """
    return text.isalnum() or text in _SUPERSCRIPT_FROM or text in _DEGREE_SIGNS


def _seat_scripts(chars: list[_Char]) -> list[_Char]:
    """Sub- and superscripts moved onto their base line, superscripts as Unicode.

    pdfplumber puts a script on a line of its own whenever it is more than three points off the
    base line, so "CO" and its "2" reach the scheme as two lines, and a power of ten sits on
    its base line and reads as "1021". A character smaller than the body text, directly right
    of a base character (or of a script already attached to one), above or below that
    character's centre, takes the base's line. Text that is merely small is left alone.
    """
    glyphs = [c for c in chars if not c["text"].isspace()]
    if len(glyphs) < 2:
        return chars
    body = _median([float(c["size"]) for c in glyphs])
    small = [c for c in glyphs if float(c["size"]) < _SCRIPT_RATIO * body]
    if not small:
        return chars
    bases = [c for c in glyphs if float(c["size"]) >= _SCRIPT_RATIO * body]
    attached: dict[int, tuple[_Char, str | None]] = {}
    placed: list[_Char] = []  # attached script glyphs so far, a later script may follow one
    for script in sorted(small, key=lambda c: float(c["x0"])):
        neighbours = [
            c
            for c in bases + placed
            if float(c["x1"]) <= float(script["x0"]) + 1.0
            and float(script["x0"]) - float(c["x1"]) <= _SCRIPT_GAP
            and abs(_centre(attached[id(c)][0] if id(c) in attached else c) - _centre(script))
            <= 0.8 * body
        ]
        if not neighbours:
            continue
        near = max(neighbours, key=lambda c: float(c["x1"]))
        base = attached[id(near)][0] if id(near) in attached else near
        offset = _centre(script) - _centre(base)
        if offset > _SCRIPT_OFFSET * body:
            attached[id(script)] = (base, "sub")
            placed.append(script)
        elif offset < -_SCRIPT_OFFSET * body and _can_be_superscript(script["text"]):
            attached[id(script)] = (base, "sup")
            placed.append(script)
    if not attached:
        return chars
    _attach_script_spaces(chars, attached)
    # A superscript run is mapped as a whole: all of it has a Unicode form, or none of it does.
    texts: dict[int, str] = {}
    run: list[_Char] = []

    def close() -> None:
        if not run:
            return
        joined = "".join(c["text"] for c in run)
        if joined in _DEGREE_SIGNS:
            texts[id(run[0])] = "°"
        elif all(ch in _SUPERSCRIPT_FROM for ch in joined):
            for c in run:
                texts[id(c)] = c["text"].translate(_SUPERSCRIPT)
        else:
            texts[id(run[0])] = "^" + joined
            for c in run[1:]:
                texts[id(c)] = ""
        run.clear()

    for char in sorted(chars, key=lambda c: float(c["x0"])):
        entry = attached.get(id(char))
        if entry is not None and entry[1] == "sup":
            if run and attached[id(run[-1])][0] is not entry[0]:
                close()
            run.append(char)
        else:
            close()
    close()
    out: list[_Char] = []
    for char in chars:
        entry = attached.get(id(char))
        if entry is None:
            out.append(char)
            continue
        base = entry[0]
        out.append(
            {
                **char,
                "text": texts.get(id(char), char["text"]),
                "top": base["top"],
                "bottom": base["bottom"],
                "doctop": base.get("doctop", base["top"]),
            }
        )
    return out


def _attach_script_spaces(
    chars: list[_Char], attached: dict[int, tuple[_Char, str | None]]
) -> None:
    """Spaces printed inside a run of subscripts move onto the base line with that run.

    5070_s21_ms_22 prints "C11H(11 × 2) + 2" with the whole "(11 × 2) + 2" subscripted, its
    spaces included. Left at the script's height, those spaces fall on a line of their own and
    the formula reads "C11H(11×2)+2". A space counts when the scripts on both sides of it, at
    its own height, are subscripts of the same base: a space next to body text is never moved.
    A superscript run is left as it was, because a space would stop it mapping to Unicode. Only
    a word space moves: 5070_s26_ms_21 sets "H2SO4/H3PO4" with thin spaces round each
    subscripted "/", which are kerning and still read as nothing.
    """
    scripts = sorted((c for c in chars if id(c) in attached), key=lambda c: float(c["x0"]))
    for space in chars:
        if space["text"] != " " or id(space) in attached:
            continue
        x0, x1 = float(space["x0"]), float(space["x1"])
        level = [c for c in scripts if abs(_centre(c) - _centre(space)) <= 1.0]
        left = [
            c for c in level if float(c["x1"]) <= x0 + 1.0 and x0 - float(c["x1"]) <= _SCRIPT_GAP
        ]
        right = [
            c for c in level if float(c["x0"]) >= x1 - 1.0 and float(c["x0"]) - x1 <= _SCRIPT_GAP
        ]
        if not left or not right:
            continue
        before = attached[id(max(left, key=lambda c: float(c["x1"])))]
        after = attached[id(min(right, key=lambda c: float(c["x0"])))]
        if before[0] is after[0] and before[1] == after[1] == "sub":
            attached[id(space)] = before


def _cell_text(chars: list[_Char]) -> tuple[str, list[Line]]:
    """One cell's text and printed lines (top, text), rebuilt from its characters.

    The lines are empty when they cannot be matched one to one with the text's own lines, which
    only costs the stacked-marks split on that cell, as in :func:`_cell_lines`.
    """
    if not chars:
        return "", []
    return _text_and_lines(_seat_scripts(_read_glyphs(chars)))


def _text_and_lines(seated: list[_Char]) -> tuple[str, list[Line]]:
    """:func:`_cell_text` for characters whose glyphs are already read and scripts seated."""
    text = extract_text(seated, x_tolerance=3, y_tolerance=3)
    printed = cluster_objects([c for c in seated if not c["text"].isspace()], itemgetter("top"), 3)
    wanted = text.splitlines()
    if len(printed) != len(wanted):
        return text, []
    return text, [
        (min(float(c["top"]) for c in line), t) for line, t in zip(printed, wanted, strict=True)
    ]


def _clean(cell: str | None) -> str:
    return " ".join((cell or "").split())


def render_answer_grid(
    rows: Sequence[Sequence[str | None]],
    header: Sequence[str | None],
    *,
    empty_as_none: bool = True,
) -> str:
    """An answer grid as one line per printed row, so no cell loses its row or column.

    Each line reads ``<row label>: <what the row ticks or holds>``. A tick cell contributes its
    column header, a cross cell the header marked "✗", a text cell the header then the text. The
    cells of one row are joined with ", ": a ";" belongs to the scheme's own mark markers and
    must not appear here. The row label is the first cell. A row with a label and nothing
    ticked or written reads ``<label>: (none)`` (a statement that stays unticked is part of the
    answer, so it is never dropped); with ``empty_as_none=False`` (a grid of text, where an empty
    row is a wrapped label or a heading, not an answer) it reads as the bare label. A row with
    neither label nor content is skipped.
    """
    heads = [_clean(cell) for cell in header]
    lines: list[str] = []
    for row in rows:
        cells = [_clean(cell) for cell in row]
        label = cells[0] if cells else ""
        parts: list[str] = []
        for index, cell in enumerate(cells[1:], start=1):
            if not cell:
                continue
            head = heads[index] if index < len(heads) else ""
            marks = set(cell.replace(" ", ""))
            if marks and marks <= {TICK}:
                parts.append(head or TICK)
            elif marks and marks <= {TICK, CROSS}:
                parts.append(f"{CROSS} {head}".strip() if CROSS in marks else head or TICK)
            else:
                parts.append(f"{head} {cell}".strip())
        if not parts and not label:
            continue
        if not parts and len(cells) > 1 and empty_as_none:
            lines.append(f"{label}: (none)")
            continue
        body = ", ".join(parts)
        lines.append(f"{label}: {body}" if label and body else label or body)
    return "\n".join(lines)


_MARK_MARKER_RE = re.compile(r"(?<=\S)[^\S\n]+\(\d{1,2}\)[^\S\n]*$", re.MULTILINE)


def strip_trailing_mark_marker(text: str) -> str:
    """Drop the "(n)" Cambridge 5070 and 0620 print at the end of a point's line ("... (1)").

    Only a final bracketed number that follows other text on its line goes; a "(n)" inside a
    line, or a line that is nothing but "(n)", stays. CAUTION: a real trailing "(2)" in answer
    text goes too, so call it only on 5070 and 0620 cells, where the marker is printed.
    """
    return _MARK_MARKER_RE.sub("", text)


def required_words_in(point_text: str, emphasis: tuple[str, ...]) -> list[str]:
    """The emphasised (underlined or bold) runs of a cell that occur inside one point's text."""
    found: list[str] = []
    for run in emphasis:
        if run and run in point_text and run not in found:
            found.append(run)
    return found


def _rebuilt_page_tables(page: Any, number: int, max_mark: int) -> list[ExtractedTable]:
    """The tables of one page with every cell rebuilt from its characters.

    A table printed inside another table's cell (an answer grid) is not a table of its own: its
    rows are rendered into that cell, one line per printed row, and it is left out.
    """
    found = page.find_tables()
    inner = _nested_in_cells(found)
    result: list[ExtractedTable] = []
    for index, table in enumerate(found):
        if index in inner:
            continue
        grids = {
            where: [found[i] for i, w in inner.items() if w == (index, *where)]
            for where in {w[1:] for w in inner.values() if w[0] == index}
        }
        built = _rebuilt_rows(page, table, grids, max_mark)
        result.append(
            ExtractedTable(
                page=number,
                rows=built.rows,
                emphasis=built.emphasis,
                grid_cells=frozenset(built.grid_cells),
                grid_fallback_cells=frozenset(built.grid_fallback_cells),
                underlined=built.underlined,
                bold=built.bold,
            )
        )
    return result


def _contains(outer: Any, inner: Any, slack: float = 2.0) -> bool:
    return bool(
        outer[0] - slack <= inner[0]
        and outer[1] - slack <= inner[1]
        and inner[2] <= outer[2] + slack
        and inner[3] <= outer[3] + slack
    )


def _area(box: Any) -> float:
    return float(box[2] - box[0]) * float(box[3] - box[1])


def _nested_in_cells(found: list[Any]) -> dict[int, tuple[int, int, int]]:
    """For each table that sits inside a cell of another: ``(outer, row, column)`` of that cell."""
    inner: dict[int, tuple[int, int, int]] = {}
    for i, table in enumerate(found):
        best: tuple[float, tuple[int, int, int]] | None = None
        for j, outer in enumerate(found):
            if i == j:
                continue
            for r, row in enumerate(outer.rows):
                for c, bbox in enumerate(row.cells):
                    if bbox is None or not _contains(bbox, table.bbox):
                        continue
                    if _area(bbox) > 0.98 * _area(outer.bbox):
                        continue  # the cell is the whole outer table: not a cell of a larger one
                    if best is None or _area(bbox) < best[0]:
                        best = (_area(bbox), (j, r, c))
        if best is not None:
            inner[i] = best[1]
    return inner


def _chars_in(chars: list[_Char], bbox: Any) -> list[_Char]:
    """The characters whose centre is inside ``bbox`` (the test pdfplumber's extract() uses)."""
    x0, top, x1, bottom = bbox
    return [
        c
        for c in chars
        if x0 <= (float(c["x0"]) + float(c["x1"])) / 2 < x1 and top <= _centre(c) < bottom
    ]


@dataclass
class _Rebuilt:
    """What :func:`_rebuilt_rows` hands back: the rows and everything parallel to them."""

    rows: list[list[str | None]] = field(default_factory=list)
    emphasis: list[list[tuple[str, ...]]] = field(default_factory=list)
    underlined: list[list[tuple[str, ...]]] = field(default_factory=list)
    bold: list[list[tuple[str, ...]]] = field(default_factory=list)
    grid_cells: list[tuple[int, int]] = field(default_factory=list)
    grid_fallback_cells: list[tuple[int, int]] = field(default_factory=list)


def _rebuilt_rows(
    page: Any,
    table: Any,
    grids: dict[tuple[int, int], list[Any]],
    max_mark: int,
) -> _Rebuilt:
    """The rows of ``table`` as pdfplumber extracts them, with each cell rebuilt from characters."""
    built = _Rebuilt()
    rects = _underline_rects(page)
    for r, row in enumerate(table.rows):
        row_chars = _chars_in(page.chars, row.bbox)
        cells: list[list[Line]] = []
        texts: list[str | None] = []
        runs: list[_Channels] = []
        grid_columns: list[int] = []
        fallback_columns: list[int] = []
        for c, bbox in enumerate(row.cells):
            if bbox is None:
                texts.append(None)
                cells.append([])
                runs.append(_NO_RUNS)
                continue
            chars = _chars_in(row_chars, bbox)
            seated = _seat_scripts(_read_glyphs(chars))
            text, lines = _text_and_lines(seated) if seated else ("", [])
            runs.append(_emphasis_channels(seated, bbox, rects))
            if (r, c) in grids:
                grid_columns.append(c)
                grid_cell = _cell_with_grids(page, chars, grids[(r, c)])
                text, lines = grid_cell.text, grid_cell.lines
                if not grid_cell.rendered:
                    fallback_columns.append(c)
            texts.append(text)
            cells.append(lines)
        split = None
        if _row_is_stacked(texts, max_mark) and all(
            lines or not text for text, lines in zip(texts, cells, strict=True)
        ):
            split = split_row_at_mark_lines(cells, max_mark)
        parts: list[list[str | None]] = (
            [texts] if split is None else [[cell or None for cell in part] for part in split]
        )
        is_split = split is not None
        first = len(built.rows)
        built.grid_cells.extend(_grid_cell_positions(first, parts, grid_columns, split=is_split))
        built.grid_fallback_cells.extend(
            _grid_cell_positions(first, parts, fallback_columns, split=is_split)
        )
        for part in parts:
            built.rows.append(part)
            kept = [
                _kept_channels(cell_runs, cell) for cell_runs, cell in zip(runs, part, strict=True)
            ]
            built.emphasis.append([k.combined for k in kept])
            built.underlined.append([k.underlined for k in kept])
            built.bold.append([k.bold for k in kept])
    return built


def _grid_cell_positions(
    first_row: int, parts: list[list[str | None]], columns: list[int], *, split: bool
) -> list[tuple[int, int]]:
    """``(row, column)`` of each cell of ``parts`` (rows from ``first_row``) that holds grid text.

    A row that was not split holds its grid in every column of ``columns``. A row split at its
    stacked marks sends the grid's lines to any of its parts, so every part with text in such a
    column is flagged (not only the first).
    """
    if not split:
        return [(first_row, c) for c in columns]
    return [(first_row + i, c) for i, part in enumerate(parts) for c in columns if part[c]]


def _kept_channels(runs: _Channels, text: str | None) -> _Channels:
    return _Channels(
        _kept(runs.combined, text), _kept(runs.underlined, text), _kept(runs.bold, text)
    )


def _kept(runs: tuple[str, ...], text: str | None) -> tuple[str, ...]:
    """The emphasised runs still found verbatim in the (possibly re-rendered) cell text."""
    return tuple(run for run in runs if run in (text or ""))


def _row_is_stacked(row: list[str | None], max_mark: int) -> bool:
    return any(_is_stacked_marks((cell or "").splitlines(), max_mark) for cell in row[1:])


class _GridCell(NamedTuple):
    """A cell that held inner grids: its text and lines, and whether every grid was rendered."""

    text: str
    lines: list[Line]
    #: False when a grid could not be read (its text stays flattened in the cell) or the cell had
    #: to be flattened whole: the text is then not the "label: ..." form.
    rendered: bool


def _cell_with_grids(page: Any, chars: list[_Char], grids: list[Any]) -> _GridCell:
    """A cell's text with each inner answer grid replaced by its rendered rows.

    The text above and below a grid stays where it is. A grid that cannot be read is left as the
    text pdfplumber flattens it to: that is still the cell's truth, but the result says it is not
    fully ``rendered``, so the caller can tell such a cell from a rendered one.
    """
    lines: list[Line] = []
    rest = chars
    rendered_all = True
    for grid in grids:
        rendered = _render_inner_grid(page, grid)
        if rendered is None:
            rendered_all = False
            continue
        rest = [c for c in rest if not _inside(c, grid.bbox)]
        top = float(grid.bbox[1])
        lines.extend((top + 0.001 * k, line) for k, line in enumerate(rendered.splitlines()))
    _, rest_lines = _cell_text(rest)
    # Spaces left beside a grid are not text: only printed glyphs that cannot be placed force the
    # whole-cell fallback. It throws every rendered grid away, so it is reported, never silent.
    if any(not c["text"].isspace() for c in rest) and not rest_lines:
        text, flat_lines = _cell_text(chars)
        return _GridCell(text, flat_lines, rendered=False)
    lines.extend(rest_lines)
    lines.sort(key=itemgetter(0))
    return _GridCell("\n".join(text for _, text in lines), lines, rendered_all)


def _inside(char: _Char, bbox: Any) -> bool:
    x0, top, x1, bottom = bbox
    return bool(
        x0 <= (float(char["x0"]) + float(char["x1"])) / 2 < x1 and top <= _centre(char) < bottom
    )


# --- answer grids -----------------------------------------------------------------------------

#: A tick or word farther than this many body sizes from the lines of the nearest row label does
#: not belong to that row (see ``_render_tick_grid``).
_ROW_REACH = 1.5


def _column_bounds(page: Any, bbox: Any) -> list[float]:
    """The x of each ruled column edge of a grid: the vertical rules that run most of its height."""
    x0, top, x1, bottom = bbox
    height = float(bottom - top)
    by_x: dict[float, float] = {}
    for edge in page.edges:
        if edge["orientation"] != "v" or not (x0 - 2 <= edge["x0"] <= x1 + 2):
            continue
        lo, hi = max(float(edge["top"]), top), min(float(edge["bottom"]), bottom)
        if hi > lo:
            by_x[float(edge["x0"])] = by_x.get(float(edge["x0"]), 0.0) + (hi - lo)
    clusters: list[tuple[float, float]] = []  # (x of the heaviest rule, total length)
    for x in sorted(by_x):
        if clusters and x - clusters[-1][0] <= 3.0:
            prev_x, prev_len = clusters[-1]
            clusters[-1] = (prev_x if prev_len >= by_x[x] else x, prev_len + by_x[x])
        else:
            clusters.append((x, by_x[x]))
    if not clusters:
        return []
    heaviest = max(length for _, length in clusters)
    return [x for x, length in clusters if length >= 0.6 * heaviest and length >= 0.5 * height]


def _row_rules(page: Any, bbox: Any) -> list[float]:
    """The y of each horizontal rule that runs the grid's whole width (a row boundary)."""
    x0, top, x1, bottom = bbox
    width = float(x1 - x0)
    by_y: dict[float, float] = {}
    for edge in page.edges:
        if edge["orientation"] != "h" or not (top + 2 < edge["top"] < bottom - 2):
            continue
        lo, hi = max(float(edge["x0"]), x0), min(float(edge["x1"]), x1)
        if hi > lo:
            by_y[round(float(edge["top"]))] = by_y.get(round(float(edge["top"])), 0.0) + (hi - lo)
    return sorted(y for y, total in by_y.items() if total >= 0.9 * width)


def _column_of(bounds: list[float], x: float) -> int | None:
    """Index of the column between two ruled edges that holds ``x``, or None outside the grid."""
    for index in range(len(bounds) - 1):
        if bounds[index] <= x < bounds[index + 1]:
            return index
    return None


def _render_inner_grid(page: Any, grid: Any) -> str | None:
    """An inner answer grid as one line per printed row, or None when its layout is unclear."""
    chars = _seat_scripts(_read_glyphs(_chars_in(page.chars, grid.bbox)))
    glyphs = [c for c in chars if not c["text"].isspace()]
    if any(c["text"] in (TICK, CROSS) for c in glyphs):
        return _render_tick_grid(page, grid.bbox, chars, glyphs)
    return _render_text_grid(page, grid.bbox, chars, glyphs)


def _render_tick_grid(page: Any, bbox: Any, chars: list[_Char], glyphs: list[_Char]) -> str | None:

    bounds = _column_bounds(page, bbox)
    if len(bounds) < 3:
        return None
    body = _median([float(c["size"]) for c in glyphs if c["text"] not in (TICK, CROSS)] or [10.0])
    ticks = [c for c in glyphs if c["text"] in (TICK, CROSS)]
    first_tick = min(_centre(c) for c in ticks)
    words = extract_words(
        [c for c in chars if c["text"] not in (TICK, CROSS)], x_tolerance=3, y_tolerance=3
    )
    columns = len(bounds) - 1
    headers: list[list[dict[str, Any]]] = [[] for _ in range(columns)]
    labels: list[dict[str, Any]] = []
    data_words: list[dict[str, Any]] = []
    for word in words:
        col = _column_of(bounds, (float(word["x0"]) + float(word["x1"])) / 2)
        if col is None:
            continue
        word["col"] = col
        centre = (float(word["top"]) + float(word["bottom"])) / 2
        if centre < first_tick - 1.2 * body:
            headers[col].append(word)
        elif col == 0:
            labels.append(word)
        else:
            data_words.append(word)
    if not any(headers[1:]):
        # No column has a heading, so the first column has no heading row either: what stands
        # above the first tick is statements that stay unticked, not a heading.
        labels.extend(headers[0])
    blocks = _label_blocks(labels, body)
    if not blocks:
        return None
    heads = ["" for _ in range(columns)]
    for col in range(1, columns):
        heads[col] = _header_text(headers[col], bounds)
    grid: list[list[str | None]] = [[block["text"], *([""] * (columns - 1))] for block in blocks]

    def nearest(centre: float) -> int | None:
        """The row whose label is nearest ``centre``, or None when no label is close enough.

        Close enough is within ``_ROW_REACH`` x the body size of the label's printed lines (a
        wrapped label reaches from its first line to its last): a tick or word farther off than
        that has no row, and giving it to the nearest label would put it in the wrong one.
        """
        k = min(range(len(blocks)), key=lambda k: abs(blocks[k]["centre"] - centre))
        away = max(blocks[k]["first"] - centre, centre - blocks[k]["last"], 0.0)
        return k if away <= _ROW_REACH * body else None

    for tick in ticks:
        col = _column_of(bounds, (float(tick["x0"]) + float(tick["x1"])) / 2)
        row = nearest(_centre(tick))
        if col is None or col == 0 or row is None:
            return None
        grid[row][col] = f"{grid[row][col] or ''}{tick['text']}"
    for word in data_words:
        row = nearest((float(word["top"]) + float(word["bottom"])) / 2)
        if row is None:
            return None
        cell = grid[row][word["col"]] or ""
        grid[row][word["col"]] = f"{cell} {word['text']}".strip()
    return render_answer_grid(grid, heads)


def _label_blocks(words: list[dict[str, Any]], body: float) -> list[dict[str, Any]]:
    """The row labels of a grid: words of the first column, joined while their lines touch."""
    ordered = sorted(words, key=lambda w: (float(w["top"]), float(w["x0"])))
    lines: list[list[dict[str, Any]]] = []
    for word in ordered:
        if lines and abs(float(word["top"]) - float(lines[-1][0]["top"])) <= 3:
            lines[-1].append(word)
        else:
            lines.append([word])
    blocks: list[list[list[dict[str, Any]]]] = []
    for line in lines:
        if blocks and float(line[0]["top"]) - float(blocks[-1][-1][0]["bottom"]) < 0.6 * body:
            blocks[-1].append(line)
        else:
            blocks.append([line])
    out: list[dict[str, Any]] = []
    for block in blocks:
        centres = [(float(line[0]["top"]) + float(line[0]["bottom"])) / 2 for line in block]
        out.append(
            {
                "text": " ".join(
                    w["text"] for line in block for w in sorted(line, key=itemgetter("x0"))
                ),
                "centre": sum(centres) / len(centres),
                "first": min(centres),
                "last": max(centres),
            }
        )
    return out


def _header_text(words: list[dict[str, Any]], bounds: list[float]) -> str:
    """A column's header: its own words top to bottom, minus any heading spanning columns."""
    lines: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda w: (float(w["top"]), float(w["x0"]))):
        if lines and abs(float(word["top"]) - float(lines[-1][0]["top"])) <= 3:
            lines[-1].append(word)
        else:
            lines.append([word])
    kept: list[str] = []
    for line in lines:
        first, last = min(float(w["x0"]) for w in line), max(float(w["x1"]) for w in line)
        if _column_of(bounds, first + 0.5) != _column_of(bounds, last - 0.5):
            continue
        kept.append(" ".join(w["text"] for w in sorted(line, key=itemgetter("x0"))))
    return " ".join(kept)


def _cell_words(words: list[dict[str, Any]]) -> str:
    """The words of one grid cell in reading order, wrapped lines joined with a space."""
    ordered = sorted(words, key=lambda w: (float(w["top"]), float(w["x0"])))
    lines: list[list[dict[str, Any]]] = []
    for word in ordered:
        if lines and abs(float(word["top"]) - float(lines[-1][0]["top"])) <= 3:
            lines[-1].append(word)
        else:
            lines.append([word])
    return " ".join(w["text"] for line in lines for w in sorted(line, key=itemgetter("x0")))


def _render_text_grid(page: Any, bbox: Any, chars: list[_Char], glyphs: list[_Char]) -> str | None:
    """A ruled grid of text: columns from its vertical rules, rows from the gaps between lines.

    Cambridge leaves blank space between the rows of these grids and none inside a wrapped
    cell, so a row is a run of text lines with no gap between them in any column. The first
    row is the header. Anything that does not come out as a header and rows each with a label
    is left unread (None).
    """
    bounds = _column_bounds(page, bbox)
    # A grid with no printed text (0580 draws answer diagrams as ruled grids: 0580_s23_ms_13 p4)
    # has nothing to read, and its body size would be the median of nothing.
    if len(bounds) < 3 or not glyphs:
        return None
    body = _median([float(c["size"]) for c in glyphs])
    words = sorted(
        extract_words(chars, x_tolerance=3, y_tolerance=3), key=lambda w: float(w["top"])
    )
    rules = _row_rules(page, bbox)
    bands: list[list[dict[str, Any]]] = []
    reach = float("-inf")
    for word in words:
        top = float(word["top"])
        split = (
            not bands or top - reach > 0.35 * body or any(reach - 1 <= y <= top + 1 for y in rules)
        )
        if split:
            bands.append([word])
            reach = float(word["bottom"])
        else:
            bands[-1].append(word)
            reach = max(reach, float(word["bottom"]))
    if len(bands) < 2:
        return None
    columns = len(bounds) - 1

    def read(band: list[dict[str, Any]]) -> list[str | None]:
        per_column: list[list[dict[str, Any]]] = [[] for _ in range(columns)]
        for word in band:
            col = _column_of(bounds, (float(word["x0"]) + float(word["x1"])) / 2)
            if col is not None:
                per_column[col].append(word)
        return [_cell_words(cell) for cell in per_column]

    header = read(bands[0])
    rows = [read(band) for band in bands[1:]]
    if not all(row[0] for row in rows):
        return None
    if _first_band_is_data(header, rows):
        # No heading row: the first band is the grid's first answer row, not its header. Its
        # label may be blank (an empty corner); it then reads as its cells alone.
        rows, header = [header, *rows], [""] * columns
    if _first_column_is_data(header, rows):
        # The first column is an answer column under its own heading, not the row labels: give
        # every row an empty label so each cell, the first included, reads "<heading> <text>".
        rows, header = [["", *row] for row in rows], ["", *header]
    return render_answer_grid(rows, header, empty_as_none=False)


# --- text grids: is the first band a header, is the first column a label? ----------------------

#: A scheme mark printed in a grid cell: the ";" that closes a point or a "(1)" marker.
_GRID_MARK = re.compile(r";|\(\d\)")
#: A mark label opening a cell: "M1 increases", "MP2 ...", "B1 ...". Text must follow it, so a
#: bare name such as "C60" or "B12" is not one.
_GRID_MARK_LABEL = re.compile(r"(?:MP|M|B|A|C)\d+\s+\S")
#: A value: digits with the signs, spaces and brackets of a reading ("2", "(1 3) 4 5", "36 (35
#: [en dash] 37)"): hyphen, minus sign, en dash, plus, plus-minus, multiplication sign. Units,
#: "%", "to" and comparison signs make a cell words.
_GRID_NUMBER = re.compile(
    r"[-\u2212\u2013+\u00b1.,/()\u00d7\s]*\d[\d\s.,/()\u00d7\u00b1+\-\u2212\u2013]*"
)
_GRID_LETTER = re.compile(r"[A-Z]")
_GRID_KEY = re.compile(r"\d+\s*\(?[a-z]\)?")
_GRID_GO_TO = re.compile(r"go to \d+", re.IGNORECASE)


def _grid_kind(cell: str | None) -> str | None:
    """The kind of value a grid cell holds, or None for ordinary words (a heading, a label).

    "label" for a cell opened by a mark label, "number" for a number or reading, "letter" for
    one capital letter, "key" for a key's step ("1(a)"), "go to" for its "go to 3". The
    scheme's own marks (";", "(1)") are ignored, so "5 ;" is a number like "2".
    """
    text = _clean(cell)
    if _GRID_MARK_LABEL.match(text):
        return "label"
    bare = _clean(_GRID_MARK.sub(" ", text))
    if not bare:
        return None
    for kind, pattern in (
        ("number", _GRID_NUMBER),
        ("letter", _GRID_LETTER),
        ("key", _GRID_KEY),
        ("go to", _GRID_GO_TO),
    ):
        if pattern.fullmatch(bare):
            return kind
    return None


def _first_band_is_data(header: Sequence[str | None], rows: Sequence[Sequence[str | None]]) -> bool:
    """True when a text grid's first band is an answer row, not a row of column headings.

    A heading never carries a scheme mark (";", "(1)"). Nor is it the same kind of value as
    every cell under it: a band that reads "the number of producers | 2" over rows that read
    "... | 5 ;" is the first row of a grid printed without headings (0610_w20_ms_43 p8), as is
    "Orcinus orca | E" over "... | F" (0610_w22_ms_41 p5). An empty corner over row labels is a
    heading row, so a column of numbers or letters under it ("| 2019 | 2020") stays headings,
    unless the cells are opened by mark labels ("M1 ...").

    A worded band is a row when it opens with a label of its own and one of its other cells
    is printed again under itself: a heading never reappears as a value in its own column.
    "pepsin | protein | amino acids / peptides" over "trypsin | protein | amino acids /
    peptides" is the first row of a grid printed without headings (0610_m23_ms_42 p6).
    """
    if any(_GRID_MARK.search(cell or "") for cell in header):
        return True
    if _clean(header[0]) and _heading_repeats_below(header, rows):
        return True
    corner = not _clean(header[0]) and any(_clean(row[0]) for row in rows)
    for col, head in enumerate(header):
        kind = _grid_kind(head)
        if kind is None or (corner and kind != "label"):
            continue
        below = [row[col] for row in rows if col < len(row) and _clean(row[col])]
        if below and all(_grid_kind(cell) == kind for cell in below):
            return True
    return False


def _heading_repeats_below(
    header: Sequence[str | None], rows: Sequence[Sequence[str | None]]
) -> bool:
    """True when a worded cell of the first band (past the label column) recurs under it."""
    for col, head in enumerate(header[1:], start=1):
        text = _clean(head).casefold()
        if len(text) < 3 or not any(ch.isalpha() for ch in text):
            continue
        if any(col < len(row) and _clean(row[col]).casefold() == text for row in rows):
            return True
    return False


def _first_column_is_data(
    header: Sequence[str | None], rows: Sequence[Sequence[str | None]]
) -> bool:
    """True when a text grid's first column holds answers under a heading, not row labels.

    A grid with headings and one answer row ("glucose | protein" over the elements of each,
    0610_w22_ms_31 p16) has no row labels when that row opens with an answer (a mark or a
    value): each heading names the cell under it. Nor has a
    grid whose first column holds numbers or mark-labelled answers ("electron | neutron |
    proton" over "19 | 20 | 19", 0620_s25_ms_41 p8). Rendering either the usual way would drop
    the first heading and read the first cell as a label for the others.
    """
    if len(header) < 2 or not rows or not _clean(header[0]):
        return False
    if len(rows) == 1:
        # One row under headings: its first cell is an answer when it reads as one (a mark, a
        # value). A worded first cell ("a piece of coal") stays the row label.
        first = rows[0][0] or ""
        return _GRID_MARK.search(first) is not None or _grid_kind(first) is not None
    firsts = [_clean(row[0]) for row in rows]
    return all(_GRID_NUMBER.fullmatch(_clean(_GRID_MARK.sub(" ", cell))) for cell in firsts) or any(
        _GRID_MARK_LABEL.match(cell) or re.search(r"\(\d\)", cell) for cell in firsts
    )


# --- emphasis: underlined and bold words ------------------------------------------------------

#: An underline is a filled rectangle this thin (or a line this flat) just under a character.
_UNDERLINE_HEIGHT = 1.6
#: How far (points) an underline's top may sit from the bottom of the character it underlines.
_UNDERLINE_NEAR = (-2.0, 0.5)
#: Bold characters that carry emphasis: letters, digits and the joiners inside a word. The bold
#: ";" that closes each mark, and bold stops and commas, do not.
_BOLD_JOINERS = frozenset("-/'\u2019")


# Words Cambridge prints in bold as scheme structure, not as an answer word to be required:
# "AND", "OR", the "M1" / "MP2" point labels, "ALLOW / IGNORE / REJECT", "Any two ... from:".
_STRUCTURAL_WORDS = frozenset(
    {"and", "or", "ora", "aw", "ecf", "allow", "ignore", "reject", "accept", "not", "if", "then"}
)
# More structure that appears in bold in the 0610 / 5070 schemes (NOTE, AVP, "2 MARKS", "max 2").
_BOLD_STRUCTURAL_WORDS = frozenset(
    {"note", "avp", "mark", "marks", "max", "owtte", "dep", "cao", "ora", "ecf", "aw"}
)
# CAUTION: also matches real names such as B12 or C6 and P4; it is used on bold runs only, which
# are never turned into required words.
_STRUCTURAL_LABEL = re.compile(r"(?:mp|m|a|b|c|p|s)\d+", re.IGNORECASE)
_ANY_FROM = re.compile(r"(?:any|total of)\b.*\bfrom:?", re.IGNORECASE)
_ROMAN_NUMERAL = re.compile(r"(?:x{0,3})(?:ix|iv|v?i{0,3})")
_BARE_NUMBER = re.compile(r"\d+(?:[.,]\d+)?%?")


def _carries_emphasis(run: str) -> bool:
    """False for a bold run that is scheme structure, or a single letter (a bold row label).

    The filter of the underline channel and of the deprecated combined field. Bold runs go
    through the stricter :func:`_carries_bold`.
    """
    if len(run) < 2 or _ANY_FROM.fullmatch(run):
        return False
    return not all(
        word.lower().strip(".,:;()") in _STRUCTURAL_WORDS or _STRUCTURAL_LABEL.fullmatch(word)
        for word in run.split()
    )


def _is_scheme_marker(word: str) -> bool:
    """True for a bold word that is scheme structure: a keyword, label, numeral, number, acronym."""
    bare = word.strip(".,:;()[]/")
    lower = bare.lower()
    return (
        not bare
        or lower in _STRUCTURAL_WORDS
        or lower in _BOLD_STRUCTURAL_WORDS
        or _STRUCTURAL_LABEL.fullmatch(bare) is not None
        or (_ROMAN_NUMERAL.fullmatch(lower) is not None)
        or _BARE_NUMBER.fullmatch(bare) is not None
        or (bare.isalpha() and bare.isupper())
    )


def _carries_bold(run: str) -> bool:
    """False for a bold run made only of scheme structure (see :func:`_is_scheme_marker`)."""
    return _carries_emphasis(run) and not all(_is_scheme_marker(word) for word in run.split())


class _Channels(NamedTuple):
    """The emphasis runs of one cell: merged (deprecated), underline only, bold only."""

    combined: tuple[str, ...]
    underlined: tuple[str, ...]
    bold: tuple[str, ...]


_NO_RUNS = _Channels((), (), ())


def _underline_rects(page: Any) -> list[Any]:
    """The page's underline candidates: very thin, short horizontal rules."""
    rects = [
        r for r in page.rects if float(r["height"]) < _UNDERLINE_HEIGHT and float(r["width"]) > 3
    ]
    flat = [
        line
        for line in page.lines
        if abs(float(line["top"]) - float(line["bottom"])) < 1.0
        and float(line["x1"]) - float(line["x0"]) > 3
    ]
    return rects + flat


def _is_bold(char: _Char) -> bool:
    name = str(char.get("fontname", "")).lower()
    text = char["text"]
    return "bold" in name and (text.isalnum() or text in _BOLD_JOINERS)


def _emphasised_runs(chars: list[_Char], bbox: Any, rects: list[Any]) -> tuple[str, ...]:
    """The underlined or bold runs of one cell merged (the deprecated ``emphasis`` field)."""
    return _emphasis_channels(chars, bbox, rects).combined


def _emphasis_channels(chars: list[_Char], bbox: Any, rects: list[Any]) -> _Channels:
    """The emphasised runs of one cell, verbatim, in printed order, per channel.

    An underline counts only when it lies inside the cell and is shorter than the cell is wide
    (a rule across the whole cell is a table border) and sits against the foot of the
    characters it runs under. Bold characters count unless the whole cell is bold.
    """
    glyphs = [c for c in chars if not c["text"].isspace()]
    if not glyphs:
        return _NO_RUNS
    x0, top, x1, bottom = bbox
    inside = [
        r
        for r in rects
        if x0 - 0.5 <= float(r["x0"])
        and float(r["x1"]) <= x1 + 0.5
        and top - 0.5 <= float(r["top"]) <= bottom + 0.5
        and float(r["x1"]) - float(r["x0"]) < 0.95 * float(x1 - x0)
    ]

    def underlined(char: _Char) -> bool:
        centre = (float(char["x0"]) + float(char["x1"])) / 2
        return any(
            float(r["x0"]) - 1 <= centre <= float(r["x1"]) + 1
            and _UNDERLINE_NEAR[0] <= float(r["top"]) - float(char["bottom"]) <= _UNDERLINE_NEAR[1]
            for r in inside
        )

    alnum = [c for c in glyphs if c["text"].isalnum()]
    # A cell printed wholly in bold (a column heading, a mark) singles out no word.
    whole_bold = bool(alnum) and all(_is_bold(c) for c in alnum)
    marked = []
    for c in chars:
        printed = not c["text"].isspace()
        ul = printed and underlined(c)
        bd = printed and _is_bold(c) and not whole_bold
        marked.append({**c, "ul": ul, "bd": bd, "emph": ul or bd})
    return _Channels(
        _runs_of(marked, "emph", _carries_emphasis),
        _runs_of(marked, "ul", _carries_emphasis),
        _runs_of(marked, "bd", _carries_bold),
    )


def _runs_of(marked: list[_Char], key: str, keep: Callable[[str], bool]) -> tuple[str, ...]:
    """The runs of consecutive words whose characters carry ``key``, those ``keep`` accepts."""
    if not any(c[key] for c in marked):
        return ()
    words = extract_words(marked, x_tolerance=3, y_tolerance=3, extra_attrs=[key])
    runs: list[str] = []
    line_top: float | None = None
    for word in words:
        if not word[key]:
            line_top = None
            continue
        if line_top is not None and abs(float(word["top"]) - line_top) <= 3 and runs:
            runs[-1] = f"{runs[-1]} {word['text']}"
        else:
            runs.append(word["text"])
        line_top = float(word["top"])
    return tuple(run for run in runs if keep(run))
