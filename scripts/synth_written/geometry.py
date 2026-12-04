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
from typing import TYPE_CHECKING, Any

import fitz

from scripts.synth_written.lattice import Cell, Lattice, LatticeError, detect_lattices

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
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
_MIN_OVERLAP = 10.0  # vertical overlap that ties a lattice to a leaf band
_THIN = 1.5
_MAX_UNIT_WORDS, _MAX_UNIT_CHARS = 3, 16


class GeometryError(ValueError):
    """Detected geometry disagrees with the scheme."""


@dataclass(frozen=True)
class Region:
    """One writable area: answer, unit_line, working, grid, table or diagram."""

    kind: str
    page: int
    bbox: Box
    lines: tuple[tuple[float, float, float], ...] = ()
    printed_unit: str | None = None
    prefix: str | None = None
    grid: dict[str, Any] | None = None
    cells: tuple[tuple[Cell, ...], ...] | None = None

    @property
    def header(self) -> tuple[str, ...]:
        """Texts of a table's first row ('' for a blank, fillable heading)."""
        return tuple(cell.text for cell in self.cells[0]) if self.cells else ()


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
    question: tuple[int, float]  # (page, y0) of the question number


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


def _rule_length(words: list[_Word]) -> float:
    """Shortest stroke taken as an answer rule: 40% of the text width."""
    if not words:
        return 40.0
    return max(40.0, 0.4 * (max(w.x1 for w in words) - min(w.x0 for w in words)))


def _inside(line: _Line, box: Box) -> bool:
    return box[0] - 1 <= line.x0 and line.x1 <= box[2] + 1 and box[1] - 1 <= line.y <= box[3] + 1


def _answer_lines(page: fitz.Page, words: list[_Word], lattices: list[Lattice]) -> list[_Line]:
    if not words:
        return []
    lines = _leader_lines(words) + _vector_lines(page, _rule_length(words))
    lines = [ln for ln in lines if not any(_inside(ln, lat.bbox) for lat in lattices)]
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
    question: tuple[int, float] | None = None  # (page, y0) of the question number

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


@dataclass(frozen=True)
class _PageModel:
    page: fitz.Page
    words: list[_Word]
    lattices: list[Lattice]
    lines: list[_Line]
    rule_length: float


def _page_model(page: fitz.Page) -> _PageModel:
    words = _words(page)
    try:
        lattices = detect_lattices(page, words)
    except LatticeError as exc:
        raise GeometryError(f"page {(page.number or 0) + 1}: {exc}") from exc
    return _PageModel(
        page, words, lattices, _answer_lines(page, words, lattices), _rule_length(words)
    )


def locate_leaves(
    pdf: Path, tariffs: Mapping[str, int], *, drawing_leaves: Collection[str] = ()
) -> list[LeafGeometry]:
    """Map every scheme leaf to its answer regions; hard-fail on any disagreement.

    ``drawing_leaves`` names the leaves whose mark scheme asks the candidate to draw, mark or
    label on a diagram; they get a ``diagram`` region from the vector art in their band.
    """
    doc = fitz.open(pdf)
    try:
        pages = {i + 1: doc[i] for i in range(len(doc))}
        heights = {no: page.rect.height for no, page in pages.items()}
        closed: list[_Closed] = []
        ctx = _Context()
        models = {no: _page_model(page) for no, page in pages.items()}
        for page_no, page in pages.items():
            zones = _tick_zones(models[page_no].lattices)
            for word in _reading_order(models[page_no].words):
                _consume(word, page_no, page.rect.width, ctx, tariffs, heights, closed, zones)
        leaves = [
            LeafGeometry(
                leaf.leaf_id,
                leaf.segments[0][0],
                leaf.tariff,
                _regions(leaf, models, drawing=leaf.leaf_id in drawing_leaves),
                leaf.segments[-1][0] if len(leaf.segments) > 1 else None,
            )
            for leaf in closed
        ]
    finally:
        doc.close()
    _validate(leaves, tariffs)
    return leaves


def _tick_zones(lattices: list[Lattice]) -> list[Box]:
    """Where numbers are axis ticks or table cells, never question numbers."""
    zones: list[Box] = []
    for lat in lattices:
        x0, y0, x1, y1 = lat.bbox
        zones.append(lat.bbox)
        if lat.kind == "grid":
            zones += [(x0 - 45, y0 - 6, x0 + 2, y1 + 6), (x0 - 3, y1 - 2, x1 + 3, y1 + 30)]
    return zones


def _in_zone(word: _Word, zones: list[Box]) -> bool:
    return any(z[0] <= (word.x0 + word.x1) / 2 <= z[2] and z[1] <= word.yc <= z[3] for z in zones)


def _consume(
    word: _Word,
    page_no: int,
    width: float,
    ctx: _Context,
    tariffs: Mapping[str, int],
    heights: dict[int, float],
    closed: list[_Closed],
    zones: list[Box],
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
        closed.append(_Closed(leaf_id, tariff, segments, word, ctx.question or ctx.anchor))
        ctx.anchor = None
    elif _NUMBER.match(word.text) and word.x0 < _NUMBER_X * width and not _in_zone(word, zones):
        ctx.number, ctx.letter, ctx.roman = word.text, None, None
        ctx.anchor = ctx.question = (page_no, word.y0)
    elif _ROMAN.match(word.text) and word.x0 < _ROMAN_X * width:
        ctx.roman = word.text[1:-1]
        ctx.anchor = (page_no, word.y0)
    elif _LETTER.match(word.text) and word.x0 < _LETTER_X * width:
        ctx.letter, ctx.roman = word.text[1:-1], None
        ctx.anchor = (page_no, word.y0)


def _is_label(word: _Word, width: float) -> bool:
    return bool(
        _BRACKET.match(word.text)
        or _LEADER.match(word.text)
        or _ROMAN.match(word.text)
        or _LETTER.match(word.text)
        or (_NUMBER.match(word.text) and word.x0 < _NUMBER_X * width)
    )


def _working_region(
    model: _PageModel,
    page_no: int,
    lines: list[_Line],
    span: tuple[float, float],
    bracket: _Word | None,
    blocked: list[Box],
) -> Region | None:
    """The largest blank band between stem text and the first answer rule (or bracket)."""
    width = model.page.rect.width
    y_start = span[0]
    end = lines[0].top if lines else (bracket.y0 if bracket else None)
    if end is None:
        return None
    stem = [
        w
        for w in model.words
        if w.y0 >= y_start - 1
        and w.y1 <= end + 1
        and not _is_label(w, width)
        and not any(_on_row(w, line) for line in lines)
    ]
    occupied = sorted(
        [(w.y0, w.y1) for w in stem]
        + [(b[1], b[3]) for b in blocked if b[3] > y_start and b[1] < end]
    )
    gaps: list[tuple[float, float]] = []
    cursor = y_start
    for low, high in occupied:
        gaps.append((cursor, low))
        cursor = max(cursor, high)
    gaps.append((cursor, end))
    top, bottom = max(gaps, key=lambda gap: gap[1] - gap[0])
    if bottom - top < _MIN_WORKING:
        return None
    left = min((w.x0 for w in stem), default=0.1 * width)
    right = bracket.x0 - 4 if bracket else 0.9 * width
    return Region("working", page_no, (left, top, right, bottom))


def _overlaps(box: Box, y_start: float, y_end: float) -> bool:
    return min(box[3], y_end) - max(box[1], y_start) > _MIN_OVERLAP


def _art_box(model: _PageModel, y_start: float, y_end: float) -> Box | None:
    """Union of the vector art in a band, ignoring answer rules, lattices and page frames."""
    page = model.page
    boxes: list[Box] = []
    for path in page.get_drawings():
        r = path["rect"]
        frame = r.width >= 0.9 * page.rect.width and r.height >= 0.9 * page.rect.height
        rule = r.height <= _THIN and r.width >= model.rule_length
        outside = r.y0 < y_start - 1 or r.y1 > y_end + 1
        in_lattice = any(
            lat.bbox[0] - 1 <= r.x0
            and r.x1 <= lat.bbox[2] + 1
            and lat.bbox[1] - 1 <= r.y0
            and r.y1 <= lat.bbox[3] + 1
            for lat in model.lattices
        )
        if not (frame or rule or outside or in_lattice):
            boxes.append((r.x0, r.y0, r.x1, r.y1))
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _regions(leaf: _Closed, models: dict[int, _PageModel], *, drawing: bool) -> tuple[Region, ...]:
    regions: list[Region] = []
    diagram_found = False
    for index, (page_no, y_start, y_end) in enumerate(leaf.segments):
        model = models[page_no]
        lines = [ln for ln in model.lines if y_start <= ln.y <= y_end]
        lattices = [lat for lat in model.lattices if _overlaps(lat.bbox, y_start, y_end)]
        top = y_start
        if drawing and leaf.question[0] == page_no:
            top = min(y_start, leaf.question[1])
        art = _art_box(model, top, y_end)
        diagram_found = diagram_found or art is not None
        if art is not None and not drawing and not lines and not lattices:
            raise GeometryError(
                f"{leaf.leaf_id}: vector art but no rule or lattice, not flagged as a drawing leaf"
            )
        if not drawing:
            art = None
        blocked = [lat.bbox for lat in lattices] + ([art] if art else [])
        if lines or not blocked:
            last = index == len(leaf.segments) - 1
            working = _working_region(
                model, page_no, lines, (y_start, y_end), leaf.bracket if last else None, blocked
            )
            if working is not None:
                regions.append(working)
        regions.extend(
            Region(lat.kind, page_no, lat.bbox, grid=lat.grid, cells=lat.cells or None)
            for lat in lattices
        )
        if art is not None:
            regions.append(Region("diagram", page_no, art))
        regions.extend(_line_regions(page_no, lines, model.words))
    if drawing and not diagram_found:
        raise GeometryError(f"{leaf.leaf_id}: drawing leaf has no vector art in its band")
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
