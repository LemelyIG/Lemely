"""Column model: detect which columns carry Q-numbers, answers, guidance, marks."""

from __future__ import annotations

import re
from dataclasses import dataclass

from lemely.io.det.marks import is_marks_column, parse_marks_cell


@dataclass(frozen=True)
class ColumnLayout:
    """Indices describing the column layout of a merged mark-scheme table."""

    q_col: int
    """Column index for the question-number cell (always 0)."""

    answer_col_end: int
    """Exclusive end index of the answer-text span (cols q_col+1 .. answer_col_end-1)."""

    guidance_col: int | None
    """Column index for the guidance/notes column, or None if absent."""

    marks_col: int
    """Column index for the marks column."""


def detect_columns(
    merged_rows: list[list[str | None]],
    max_mark: int = 40,
) -> ColumnLayout:
    """Infer the :class:`ColumnLayout` from the merged table rows.

    Detection strategy (mirrors the original ``_find_marks_col_theory`` but
    uses :func:`~lemely.io.det.marks.is_marks_column` so that CAIE mark-type
    codes like "B1" / "C1" are recognised):

    1. Scan columns right-to-left for the rightmost marks column.
    2. If a 4-column table is found with marks at col 3, treat col 2 as guidance.
    3. Everything between col 0 and the answer_col_end is the answer span.
    """
    if not merged_rows:
        return ColumnLayout(q_col=0, answer_col_end=1, guidance_col=None, marks_col=1)

    ncols = max(len(r) for r in merged_rows)
    marks_col = _find_marks_col(merged_rows, ncols, max_mark)

    guidance_col: int | None = None
    # Only assign a guidance column for the classic dense 4-column format.
    # In the sparse 9-column CAIE layout (data at cols 0, 3, 6) the column
    # just before marks_col is another spacer, not guidance text.
    if ncols == 4 and marks_col == 3:
        guidance_col = 2

    answer_col_end = guidance_col if guidance_col is not None else marks_col
    return ColumnLayout(
        q_col=0,
        answer_col_end=answer_col_end,
        guidance_col=guidance_col,
        marks_col=marks_col,
    )


def _find_marks_col(merged: list[list[str | None]], ncols: int, max_mark: int) -> int:
    """Return the rightmost column index whose non-empty values are all valid marks."""
    for c in range(ncols - 1, -1, -1):
        col_values = [((row[c] if c < len(row) else None) or "") for row in merged]
        if is_marks_column(col_values, max_mark):
            return c
    return ncols - 1  # fallback: last column


#: The layout of a row produced by :func:`normalise_row`:
#: ``[question, answer, guidance, marks]``.
CANONICAL_LAYOUT = ColumnLayout(q_col=0, answer_col_end=2, guidance_col=2, marks_col=3)

_GUIDANCE_HEADERS = ("guidance", "notes")


# A table that is part of an answer, not of the scheme grid: every cell is
# answer text, none is a question label or a mark.
EMBEDDED_LAYOUT = ColumnLayout(q_col=-1, answer_col_end=10_000, guidance_col=None, marks_col=-1)

_QUESTION_LABEL_RE = re.compile(r"^[1-9]\d?(?:\([a-z]+\))*$")


def _nearest_slot(
    body: list[list[str | None]],
    header_index: int,
    shift: int,
    *,
    marks_max: int | None,
    taken: int | None = None,
) -> int:
    """The body slot a header at *header_index* labels.

    In the sparse tables pdfplumber places a header up to one slot to the
    RIGHT of the body cells it labels, and not consistently: `0580_m21_ms_12`
    shifts every header by one, `0580_m22_ms_12` shifts "Marks" but not
    "Question". So the header only bounds the answer to two adjacent slots and
    the body decides between them: the slot with more cells (for Marks, more
    cells that parse as a mark). A tie keeps the "Question" header's shift.
    *taken* is a slot already assigned to another column and never chosen.
    """

    def score(col: int) -> int:
        cells = [((r[col] if 0 <= col < len(r) else None) or "").strip() for r in body]
        if marks_max is None:
            return sum(1 for c in cells if c)
        return sum(1 for c in cells if parse_marks_cell(c, marks_max) is not None)

    preferred = header_index - shift
    other = header_index - 1 if shift == 0 else header_index
    if other == taken or other < 1:
        return preferred
    return other if score(other) > score(preferred) else preferred


def header_layout(
    table: list[list[str | None]],
    body: list[list[str | None]] | None = None,
    max_mark: int = 40,
) -> ColumnLayout | None:
    """Read a table's layout off its printed ``Question | Answer | Marks`` header.

    CAIE science schemes mix table widths inside one PDF — dense 3- and
    4-column tables beside sparse 8-, 9- and 12-slot ones — so the marks
    column sits at a different index from table to table and no single layout
    fits the whole document (`5070_s21_ms_21` uses indices 2, 5 and 6;
    `0610_m19_ms_32` uses 2 and 6). The printed header says where each column
    is, including whether Guidance sits before or after Marks.

    *body* is the table's data rows; it settles which of two adjacent slots a
    sparse header labels (see :func:`_nearest_slot`). Defaults to *table*.

    Returns ``None`` when the table prints no header naming both Question and
    Marks; the caller then falls back to another table of the same width or to
    the document-wide data-based layout.
    """
    rows = table if body is None else body
    for row in table:
        names = {(c or "").strip().lower(): i for i, c in enumerate(row) if (c or "").strip()}
        if "mark" in names:  # `0610_w19_ms_63` heads the column "Mark"
            names.setdefault("marks", names["mark"])
        if "question" not in names or "marks" not in names:
            continue
        shift = names["question"]
        if shift > 1:
            return None
        marks_col = _nearest_slot(rows, names["marks"], shift, marks_max=max_mark)
        if marks_col < 1:
            return None
        guidance: int | None = None
        for header in _GUIDANCE_HEADERS:
            if header in names:
                guidance = _nearest_slot(
                    rows, names[header], shift, marks_max=None, taken=marks_col
                )
                break
        if guidance is not None and (guidance < 1 or guidance == marks_col):
            guidance = None
        answer_col_end = marks_col if guidance is None else min(marks_col, guidance)
        return ColumnLayout(
            q_col=0, answer_col_end=answer_col_end, guidance_col=guidance, marks_col=marks_col
        )
    return None


_SHIFTED_MARK_MAX = 40


def normalise_row(row: list[str | None], layout: ColumnLayout) -> list[str | None]:
    """Rewrite *row* as ``[question, answer, guidance, marks]`` (:data:`CANONICAL_LAYOUT`).

    Lets rows from tables of different widths feed ONE question state machine,
    which is what keeps a question open across a page break into a table of a
    different width.
    """

    def cell(index: int) -> str:
        return ((row[index] if 0 <= index < len(row) else None) or "").strip()

    def span(start: int, end: int) -> str:
        return " ".join(c for c in (cell(i) for i in range(start, min(end, len(row)))) if c)

    guidance = ""
    if layout.guidance_col is not None:
        # Guidance printed right of Marks is the last column; in a sparse
        # table its text can land in any of the trailing slots.
        end = layout.marks_col if layout.guidance_col < layout.marks_col else len(row)
        guidance = span(layout.guidance_col, end)
    question, marks = cell(layout.q_col), cell(layout.marks_col)
    answer_start = layout.q_col + 1
    if (
        layout.q_col >= 0
        and not question
        and not marks
        and (layout.guidance_col is None or layout.guidance_col > layout.marks_col + 1)
        and _QUESTION_LABEL_RE.match(cell(layout.q_col + 1))
        and cell(layout.marks_col + 1)
    ):
        # A sparse table can place single rows one slot right of the rest:
        # `0610_s20_ms_41` prints ['', '3(a)(ii)', ..., '', '1', ''] under
        # ['3(a)(i)', ..., '3', '', '']. Both the label and the mark moved,
        # so read both from the next slot.
        question, marks = cell(layout.q_col + 1), cell(layout.marks_col + 1)
        answer_start += 1
    elif (
        not marks
        and (layout.guidance_col is None or layout.guidance_col > layout.marks_col + 1)
        and parse_marks_cell(cell(layout.marks_col + 1), _SHIFTED_MARK_MAX) is not None
        and not any(cell(i) for i in range(len(row)) if i != layout.marks_col + 1)
    ):
        # A row holding only a mark, one slot right of the Marks column
        # (`0625_w25_ms_41` 7(b)(i) M1): nothing else in the row could own it.
        marks = cell(layout.marks_col + 1)
    answer = span(answer_start, layout.answer_col_end)
    # Labels printed "2 (a)(i)" (`0610_w19_ms_63`) or with a heading under
    # them, "2(b)\nConclusions" (`5070_w19_ms_31`): keep the label, move the
    # heading into the answer.
    first, _, rest = question.partition("\n")
    compact = first.replace(" ", "")
    heading = rest.strip()
    # Only a worded heading moves: "1(d)\n(cont./…)" and a merged "20\n21\n22"
    # cell are left for the row builder, which already handles them.
    if (
        compact != question
        and _QUESTION_LABEL_RE.match(compact)
        and (not heading or heading[0].isalpha())
    ):
        question = compact
        answer = " ".join(part for part in (heading, answer) if part)
    return [question, answer, guidance, marks]
