"""Locate marked answer regions in question-paper pages (plan section 2).

Only the text layer and the vector drawings are read (PyMuPDF), never pixels. Pages are
1-based and coordinates are PDF points with the origin at the top-left. A leaf is closed by
its right-aligned ``[n]`` mark bracket; the regions of a leaf lie between its deepest label
and that bracket. Detection is strict: any disagreement with the scheme raises
``GeometryError`` rather than being skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

import fitz

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

Box = tuple[float, float, float, float]

_NUMBER = re.compile(r"^\d{1,2}$")
# Roman numerals are tried before single letters: (i) and (v) must not become letters.
_ROMAN = re.compile(r"^\((i|ii|iii|iv|v|vi|vii|viii|ix|x)\)$")
_LETTER = re.compile(r"^\(([a-z])\)$")
_BRACKET = re.compile(r"^\[(\d{1,3})\]$")
_LEADER = re.compile(r"^[.…]{8,}$")

# Label columns as fractions of the page width (question number, part, sub-part, bracket).
_NUMBER_X, _LETTER_X, _ROMAN_X, _BRACKET_X = 0.14, 0.22, 0.32, 0.65
_SAME_LINE = 3.0
_BRACKET_TOLERANCE = 3.0
_DEFAULT_PITCH = 18.0
_WRITING_HEIGHT = 12.0  # height above a vector rule that a candidate writes in
_MIN_WORKING = 30.0
_MAX_UNIT_WORDS, _MAX_UNIT_CHARS = 3, 16


class GeometryError(ValueError):
    """Detected geometry disagrees with the scheme."""


@dataclass(frozen=True)
class Region:
    """One writable area. ``kind``: answer, unit_line, working (later grid, table, diagram)."""

    kind: str
    page: int
    bbox: Box
    lines: tuple[tuple[float, float, float], ...] = ()
    printed_unit: str | None = None
    prefix: str | None = None


@dataclass(frozen=True)
class LeafGeometry:
    leaf_id: str
    page: int
    tariff: int
    regions: tuple[Region, ...]
    continued_to: int | None = None


@dataclass(frozen=True)
class _Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2


@dataclass(frozen=True)
class _Line:
    """An answer rule: its extent, where it sits, and the top of its writing row."""

    x0: float
    y: float
    x1: float
    top: float

    def as_tuple(self) -> tuple[float, float, float]:
        return (self.x0, self.y, self.x1)


@dataclass(frozen=True)
class _Closed:
    leaf_id: str
    tariff: int
    segments: list[tuple[int, float, float]]  # (page, y_start, y_end)
    bracket: _Word


def _words(page: fitz.Page) -> list[_Word]:
    return [
        _Word(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]))
        for w in page.get_text("words")
    ]


def _reading_order(words: list[_Word]) -> list[_Word]:
    """Words top to bottom, left to right within a visual line."""
    ordered: list[_Word] = []
    line: list[_Word] = []
    start = 0.0
    for word in sorted(words, key=lambda w: w.yc):
        if line and word.yc - start > _SAME_LINE:
            ordered.extend(sorted(line, key=lambda w: w.x0))
            line = []
        if not line:
            start = word.yc
        line.append(word)
    ordered.extend(sorted(line, key=lambda w: w.x0))
    return ordered


def _leader_lines(words: list[_Word]) -> list[_Line]:
    """Dot-leader runs on one visual line, merged."""
    runs: list[list[_Word]] = []
    for word in _reading_order([w for w in words if _LEADER.match(w.text)]):
        last = runs[-1][-1] if runs else None
        if last and abs(word.yc - last.yc) <= _SAME_LINE and word.x0 - last.x1 < 8:
            runs[-1].append(word)
        else:
            runs.append([word])
    return [
        _Line(run[0].x0, run[0].y0 + 0.8 * (run[0].y1 - run[0].y0), run[-1].x1, run[0].y0)
        for run in runs
    ]


def _vector_lines(page: fitz.Page, min_len: float) -> list[_Line]:
    found: list[_Line] = []
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "l" and abs(item[1].y - item[2].y) <= 0.8:
                x0, x1 = sorted((item[1].x, item[2].x))
                y = (item[1].y + item[2].y) / 2
            elif item[0] == "re" and item[1].height <= 1.5:
                x0, x1, y = item[1].x0, item[1].x1, (item[1].y0 + item[1].y1) / 2
            else:
                continue
            line = _Line(x0, y, x1, y - _WRITING_HEIGHT)
            if x1 - x0 >= min_len and line not in found:
                found.append(line)
    return found


def _answer_lines(page: fitz.Page, words: list[_Word]) -> list[_Line]:
    if not words:
        return []
    text_width = max(w.x1 for w in words) - min(w.x0 for w in words)
    lines = _leader_lines(words) + _vector_lines(page, max(40.0, 0.4 * text_width))
    return sorted(lines, key=lambda line: (line.y, line.x0))


def _on_row(word: _Word, line: _Line) -> bool:
    return word.y0 < line.y + 3 and word.y1 > line.top + 2


def _printed_unit(line: _Line, words: list[_Word]) -> str | None:
    """Words printed to the right of the rule (``N``, ``m / s2``); None if it is not a unit."""
    right = sorted(
        (
            w
            for w in words
            if _on_row(w, line) and w.x0 >= line.x1 - 2 and not _BRACKET.match(w.text)
        ),
        key=lambda w: w.x0,
    )
    unit: list[_Word] = []
    for word in right:
        if unit and word.x0 - unit[-1].x1 > 14:
            break
        unit.append(word)
    text = " ".join(w.text for w in unit)
    if unit and len(unit) <= _MAX_UNIT_WORDS and len(text) <= _MAX_UNIT_CHARS:
        return text
    return None


def _prefix(line: _Line, words: list[_Word]) -> str | None:
    """``a =`` / ``x =`` immediately left of the rule."""
    left = sorted(
        (w for w in words if _on_row(w, line) and w.x1 <= line.x0 + 2 and w.text != "."),
        key=lambda w: w.x0,
    )
    if not left or not left[-1].text.endswith(("=", ":")) or line.x0 - left[-1].x1 > 15:
        return None
    if len(left) > 1 and len(left[-2].text) <= 3 and left[-1].x0 - left[-2].x1 < 8:
        return f"{left[-2].text} {left[-1].text}"
    return left[-1].text


def _line_regions(page_no: int, lines: list[_Line], words: list[_Word]) -> list[Region]:
    plain: list[_Line] = []
    regions: list[Region] = []
    for line in lines:
        unit, prefix = _printed_unit(line, words), _prefix(line, words)
        if unit is None and prefix is None:
            plain.append(line)
            continue
        bbox = (line.x0, line.top, line.x1, line.y + 2.0)
        kind = "unit_line" if unit is not None else "answer"
        regions.append(Region(kind, page_no, bbox, (line.as_tuple(),), unit, prefix))
    if plain:
        top = plain[0].y - _DEFAULT_PITCH
        if len(plain) > 1:
            top = plain[0].y - min(plain[1].y - plain[0].y, _DEFAULT_PITCH)
        bbox = (min(p.x0 for p in plain), top, max(p.x1 for p in plain), plain[-1].y + 2.0)
        regions.append(Region("answer", page_no, bbox, tuple(p.as_tuple() for p in plain)))
    return regions


@dataclass
class _Context:
    number: str | None = None
    letter: str | None = None
    roman: str | None = None
    anchor: tuple[int, float] | None = None  # (page, y0) of the deepest label

    def leaf_id(self, *, as_letter: bool = False) -> str:
        roman, letter = self.roman, self.letter
        if as_letter and roman is not None:
            roman, letter = None, roman[0]
        return f"{self.number}{letter or ''}" + (f"_{roman}" if roman else "")


def _leaf_segments(
    anchor: tuple[int, float], bracket_page: int, bracket_word: _Word, heights: dict[int, float]
) -> list[tuple[int, float, float]]:
    """(page, y_start, y_end) bands a leaf occupies, anchor page to bracket page."""
    start_page, start_y = anchor
    end_y = bracket_word.y1 + _BRACKET_TOLERANCE
    if start_page == bracket_page:
        return [(start_page, start_y, end_y)]
    segments = [(start_page, start_y, heights[start_page])]
    segments += [(p, 0.0, heights[p]) for p in range(start_page + 1, bracket_page)]
    return [*segments, (bracket_page, 0.0, end_y)]


def locate_leaves(pdf: Path, tariffs: Mapping[str, int]) -> list[LeafGeometry]:
    """Map every scheme leaf to its answer regions; hard-fail on any disagreement."""
    doc = fitz.open(pdf)
    try:
        pages = {i + 1: doc[i] for i in range(len(doc))}
        heights = {no: page.rect.height for no, page in pages.items()}
        closed: list[_Closed] = []
        ctx = _Context()
        for page_no, page in pages.items():
            for word in _reading_order(_words(page)):
                _consume(word, page_no, page.rect.width, ctx, tariffs, heights, closed)
        leaves = [
            LeafGeometry(
                leaf.leaf_id,
                leaf.segments[0][0],
                leaf.tariff,
                _regions(leaf, pages),
                leaf.segments[-1][0] if len(leaf.segments) > 1 else None,
            )
            for leaf in closed
        ]
    finally:
        doc.close()
    _validate(leaves, tariffs)
    return leaves


def _consume(
    word: _Word,
    page_no: int,
    width: float,
    ctx: _Context,
    tariffs: Mapping[str, int],
    heights: dict[int, float],
    closed: list[_Closed],
) -> None:
    if (m := _BRACKET.match(word.text)) and word.x0 > _BRACKET_X * width:
        if ctx.number is None or ctx.anchor is None:
            raise GeometryError(f"page {page_no}: mark bracket {word.text} before any label")
        leaf_id = ctx.leaf_id()
        if leaf_id not in tariffs and ctx.leaf_id(as_letter=True) in tariffs:
            leaf_id = ctx.leaf_id(as_letter=True)
        tariff = int(m.group(1))
        if leaf_id in tariffs and tariffs[leaf_id] != tariff:
            raise GeometryError(
                f"{leaf_id}: bracket tariff {tariff} != scheme tariff {tariffs[leaf_id]}"
            )
        segments = _leaf_segments(ctx.anchor, page_no, word, heights)
        closed.append(_Closed(leaf_id, tariff, segments, word))
        ctx.anchor = None
    elif _NUMBER.match(word.text) and word.x0 < _NUMBER_X * width:
        ctx.number, ctx.letter, ctx.roman = word.text, None, None
        ctx.anchor = (page_no, word.y0)
    elif _ROMAN.match(word.text) and word.x0 < _ROMAN_X * width:
        ctx.roman = word.text[1:-1]
        ctx.anchor = (page_no, word.y0)
    elif _LETTER.match(word.text) and word.x0 < _LETTER_X * width:
        ctx.letter, ctx.roman = word.text[1:-1], None
        ctx.anchor = (page_no, word.y0)


def _is_label(word: _Word) -> bool:
    return bool(
        _BRACKET.match(word.text)
        or _LEADER.match(word.text)
        or _ROMAN.match(word.text)
        or _LETTER.match(word.text)
    )


def _working_region(
    page_no: int,
    words: list[_Word],
    lines: list[_Line],
    span: tuple[float, float],
    bracket: _Word | None,
    width: float,
) -> Region | None:
    """The blank band between the last stem text and the first answer rule."""
    y_start, y_end = span
    end = lines[0].top if lines else (bracket.y0 if bracket else None)
    if end is None:
        return None
    stem = [
        w
        for w in words
        if w.y0 >= y_start - 1
        and w.y1 <= end + 1
        and not _is_label(w)
        and not any(_on_row(w, line) for line in lines)
    ]
    top = max([y_start, *(w.y1 for w in stem)])
    del y_end
    if end - top < _MIN_WORKING:
        return None
    left = min((w.x0 for w in stem), default=0.1 * width)
    right = bracket.x0 - 4 if bracket else 0.9 * width
    return Region("working", page_no, (left, top, right, end))


def _regions(leaf: _Closed, pages: dict[int, fitz.Page]) -> tuple[Region, ...]:
    regions: list[Region] = []
    for index, (page_no, y_start, y_end) in enumerate(leaf.segments):
        page = pages[page_no]
        words = _words(page)
        lines = [ln for ln in _answer_lines(page, words) if y_start <= ln.y <= y_end]
        last = index == len(leaf.segments) - 1
        working = _working_region(
            page_no, words, lines, (y_start, y_end), leaf.bracket if last else None, page.rect.width
        )
        if working is not None:
            regions.append(working)
        regions.extend(_line_regions(page_no, lines, words))
    return tuple(regions)


def _validate(leaves: list[LeafGeometry], tariffs: Mapping[str, int]) -> None:
    seen: set[str] = set()
    for leaf in leaves:
        if leaf.leaf_id not in tariffs:
            raise GeometryError(f"{leaf.leaf_id}: detected leaf is not in the scheme")
        if leaf.leaf_id in seen:
            raise GeometryError(f"{leaf.leaf_id}: detected twice")
        seen.add(leaf.leaf_id)
    missing = sorted(i for i, marks in tariffs.items() if marks > 0 and i not in seen)
    if missing:
        raise GeometryError(f"scheme leaves with no mark bracket: {missing}")
    if sum(leaf.tariff for leaf in leaves) != sum(tariffs.values()):
        raise GeometryError("bracket tariff sum differs from the scheme total")
    empty = [leaf.leaf_id for leaf in leaves if not leaf.regions]
    if empty:
        raise GeometryError(f"leaves with no answer region: {empty}")
