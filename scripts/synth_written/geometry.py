"""Locate marked answer regions in question-paper pages (plan section 2).

Only the text layer and the vector drawings are read (PyMuPDF), never pixels. Pages are
1-based and coordinates are PDF points with the origin at the top-left. A leaf is closed by
its right-aligned ``[n]`` mark bracket; the regions of a leaf lie between its deepest label
and that bracket. Detection is strict: any disagreement with the scheme raises
``GeometryError`` rather than being skipped.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import fitz

from scripts.synth_written.lattice import Cell, Lattice, LatticeError, detect_lattices

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from pathlib import Path

Box = tuple[float, float, float, float]

_NUMBER = re.compile(r"^\d{1,2}$")
# Roman numerals are tried before single letters: (i) and (v) must not become letters.
_ROMAN = re.compile(r"^\((i|ii|iii|iv|v|vi|vii|viii|ix|x)\)$")
_LETTER = re.compile(r"^\(([a-z])\)$")
_BRACKET = re.compile(r"^\[(\d{1,3})\]$")
# Leaders are dots, or (in some papers) soft hyphens or hyphens, in the text layer.
_LEADER_CHARS = ".…\u00ad_\\-"
_LEADER = re.compile(rf"^[{_LEADER_CHARS}]" + r"{8,}$")
# A dot run printed in one word with its neighbours: ``=......``, ``.......°``, ``=....s``.
_GLUED_LEADER = re.compile(
    rf"^([^{_LEADER_CHARS}\s]{{0,3}})([{_LEADER_CHARS}]{{8,}})([^{_LEADER_CHARS}\s]{{0,6}})$"
)
_THOUSANDS_GROUP = re.compile(r"^\d{3}$")
_LEADING_DIGITS = re.compile(r"^\d{1,3}$")
_THOUSANDS_GAP = 6.0  # largest gap in "10 000" between the digit groups
_SIGNS = ("-", "\u2212")
_SIGN_GAP = 3.0  # largest gap between a lone minus sign and the number it negates
_PAGE_MARGIN = 40.0  # text this close to a page edge is the printed 'DO NOT WRITE' margin notice

# Label columns as fractions of the page width (question number, part, sub-part, bracket).
_NUMBER_X, _LETTER_X, _ROMAN_X, _BRACKET_X = 0.14, 0.22, 0.32, 0.65
_NESTED_INDENT = 10.0  # a (letter) this far right of a roman label is nested in it
_SAME_LINE = 3.0
_BRACKET_TOLERANCE = 3.0
_DEFAULT_PITCH = 18.0
_WRITING_HEIGHT = 12.0  # height above a vector rule that a candidate writes in
_MIN_WORKING = 30.0
_MIN_OVERLAP = 10.0  # vertical overlap that ties a lattice to a leaf band
_THIN = 1.5
_JOIN = 1.0  # a stroke ending this close to another stroke or curve is joined to it
_FRACTION_REACH = 14.0  # a fraction bar has its numerator and denominator within this distance
_MAX_UNIT_WORDS, _MAX_UNIT_CHARS = 3, 16
_CONNECTORS = frozenset({"or", "and"})
_CLOSERS = frozenset({"}"})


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


_REGION_KINDS = frozenset({"working", "grid", "table", "diagram", "answer", "unit_line"})
_OVERRIDE_KEYS = frozenset(
    {"leaf", "reason", "rename", "merge", "regions", "add_regions", "continued_to"}
)


@dataclass(frozen=True)
class Override:
    """A reasoned correction to one detected leaf (a layout quirk, never a hidden defect).

    ``merge`` folds further detected leaves into ``leaf`` (tariffs add up) and ``rename`` gives
    the result a scheme id. ``regions`` replaces the detected regions and ``add_regions`` extends
    them; a region is ``{"kind", "page", "bbox", ...}`` or ``{"lattice": [page, x, y]}``, which
    copies the lattice detected at that point.
    """

    leaf: str
    reason: str
    rename: str | None = None
    merge: tuple[str, ...] = ()
    regions: tuple[Mapping[str, Any], ...] | None = None
    add_regions: tuple[Mapping[str, Any], ...] = ()
    continued_to: int | None = None

    @property
    def final_id(self) -> str:
        return self.rename or self.leaf


def load_overrides(path: Path) -> list[Override]:
    """Overrides of one paper; a missing file means none. Every entry needs a ``reason``."""
    if not path.exists():
        return []
    entries = json.loads(path.read_text())["overrides"]
    overrides: list[Override] = []
    for entry in entries:
        unknown = sorted(set(entry) - _OVERRIDE_KEYS)
        if unknown:
            raise GeometryError(f"{path.name}: override keys {unknown} are not known")
        if not str(entry.get("reason", "")).strip():
            raise GeometryError(f"{path.name}: override for {entry.get('leaf')!r} has no reason")
        regions = entry.get("regions")
        overrides.append(
            Override(
                leaf=entry["leaf"],
                reason=entry["reason"],
                rename=entry.get("rename"),
                merge=tuple(entry.get("merge", ())),
                regions=None if regions is None else tuple(regions),
                add_regions=tuple(entry.get("add_regions", ())),
                continued_to=entry.get("continued_to"),
            )
        )
    return overrides


def _fold_leaves(closed: list[_Closed], overrides: Sequence[Override]) -> list[_Closed]:
    """Apply the ``merge`` and ``rename`` overrides to the detected leaves."""
    by_leaf = {ov.leaf: ov for ov in overrides}
    detected = {leaf.leaf_id: index for index, leaf in enumerate(closed)}
    absorbed: set[str] = set()
    for ov in overrides:
        for needed in (ov.leaf, *ov.merge):
            if needed not in detected:
                raise GeometryError(f"override for {ov.leaf}: {needed} was not detected")
        absorbed.update(ov.merge)
    folded: list[_Closed] = []
    for leaf in closed:
        if leaf.leaf_id in absorbed:
            continue
        ov = by_leaf.get(leaf.leaf_id)
        if ov is None:
            folded.append(leaf)
            continue
        parts = sorted(
            [leaf, *(closed[detected[m]] for m in ov.merge)], key=lambda c: detected[c.leaf_id]
        )
        folded.append(
            _Closed(
                ov.final_id,
                sum(part.tariff for part in parts),
                [segment for part in parts for segment in part.segments],
                parts[-1].bracket,
                leaf.question,
            )
        )
    return folded


def _grown(box: Box, grow: object, leaf_id: str) -> Box:
    """``box`` widened by ``(left, top, right, bottom)`` margins in points."""
    if (
        not isinstance(grow, (list, tuple))
        or len(grow) != 4
        or not all(isinstance(m, (int, float)) and not isinstance(m, bool) and m >= 0 for m in grow)
    ):
        raise GeometryError(f"{leaf_id}: grow must be four margins (left, top, right, bottom) >= 0")
    left, top, right, bottom = grow
    return (box[0] - left, box[1] - top, box[2] + right, box[3] + bottom)


def _override_regions(
    specs: Sequence[Mapping[str, Any]], models: dict[int, _PageModel], leaf_id: str
) -> list[Region]:
    regions: list[Region] = []
    for spec in specs:
        if "lattice" in spec:
            page_no, x, y = spec["lattice"]
            found = [
                lat
                for lat in models[page_no].lattices
                if lat.bbox[0] <= x <= lat.bbox[2] and lat.bbox[1] <= y <= lat.bbox[3]
            ]
            if not found:
                raise GeometryError(f"{leaf_id}: no lattice at page {page_no} ({x}, {y})")
            lat = found[0]
            box, grid = lat.bbox, lat.grid
            if "grow" in spec:
                box = _grown(lat.bbox, spec["grow"], leaf_id)
                if grid is not None:
                    grid = {**grid, "bbox": tuple(lat.bbox)}  # the paper itself, inside the box
            regions.append(Region(lat.kind, page_no, box, grid=grid, cells=lat.cells or None))
            continue
        if spec.get("kind") not in _REGION_KINDS or spec.get("page") not in models:
            raise GeometryError(f"{leaf_id}: override region {spec} has no valid kind and page")
        regions.append(
            Region(
                spec["kind"],
                spec["page"],
                tuple(spec["bbox"]),
                tuple(tuple(line) for line in spec.get("lines", ())),
                spec.get("printed_unit"),
                spec.get("prefix"),
            )
        )
    return regions


def _split_glued_leader(word: _Word) -> list[_Word]:
    """Separate a dot run from the ``=`` before it and the unit after it, when printed as a word."""
    match = _GLUED_LEADER.match(word.text)
    if match is None or not (match.group(1) or match.group(3)):
        return [word]
    per_char = (word.x1 - word.x0) / len(word.text)
    words: list[_Word] = []
    cursor = word.x0
    for part in match.groups():
        if part:
            end = cursor + per_char * len(part)
            words.append(_Word(cursor, word.y0, end, word.y1, part))
            cursor = end
    return words


def _merge_thousands(words: list[_Word]) -> list[_Word]:
    """Join the digit groups of a number printed as ``10 000`` into one word ``10000``."""
    tails = [w for w in words if _THOUSANDS_GROUP.match(w.text)]
    merged: dict[int, _Word] = {}
    absorbed: set[int] = set()
    for tail in tails:
        heads = [
            head
            for head in words
            if _LEADING_DIGITS.match(head.text)
            and id(head) not in merged
            and abs(head.yc - tail.yc) <= 1.5
            and 0 <= tail.x0 - head.x1 <= _THOUSANDS_GAP
        ]
        if heads:
            head = max(heads, key=lambda h: h.x1)
            merged[id(head)] = _Word(head.x0, head.y0, tail.x1, head.y1, head.text + tail.text)
            absorbed.add(id(tail))
    return [merged.get(id(w), w) for w in words if id(w) not in absorbed]


def _merge_signs(words: list[_Word]) -> list[_Word]:
    """Join a minus sign printed as its own word to the number right after it."""
    numbers = [w for w in words if w.text[:1].isdigit()]
    merged: dict[int, _Word] = {}
    absorbed: set[int] = set()
    for sign in (w for w in words if w.text in _SIGNS):
        following = [
            n
            for n in numbers
            if id(n) not in merged
            and abs(n.yc - sign.yc) <= 3.0
            and 0 <= n.x0 - sign.x1 <= _SIGN_GAP
        ]
        if following:
            number = min(following, key=lambda n: n.x0)
            merged[id(number)] = _Word(sign.x0, number.y0, number.x1, number.y1, "-" + number.text)
            absorbed.add(id(sign))
    return [merged.get(id(w), w) for w in words if id(w) not in absorbed]


def _words(page: fitz.Page) -> list[_Word]:
    raw = [
        _Word(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]))
        for w in page.get_text("words")
    ]
    width = page.rect.width
    inner = [w for w in raw if w.x1 > _PAGE_MARGIN and w.x0 < width - _PAGE_MARGIN]
    joined = _merge_thousands([part for word in inner for part in _split_glued_leader(word)])
    return _merge_signs(joined)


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


def _flat_stroke(item: tuple[Any, ...]) -> tuple[float, float, float] | None:
    """(x0, x1, y) of a horizontal stroke or hairline rectangle; None for any other item."""
    if item[0] == "l" and abs(item[1].y - item[2].y) <= 0.8:
        x0, x1 = sorted((item[1].x, item[2].x))
        return x0, x1, (item[1].y + item[2].y) / 2
    if item[0] == "re" and item[1].height <= 1.5:
        return item[1].x0, item[1].x1, (item[1].y0 + item[1].y1) / 2
    return None


def _item_box(item: tuple[Any, ...]) -> Box:
    """Bounding box of a drawing item (a line, curve, rectangle or quad)."""
    if item[0] in ("re", "qu"):
        rect = item[1].rect if item[0] == "qu" else item[1]
        return (rect.x0, rect.y0, rect.x1, rect.y1)
    points = [p for p in item[1:] if isinstance(p, fitz.Point)]
    xs, ys = [p.x for p in points], [p.y for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _is_frame(rect: fitz.Rect, page: fitz.Page) -> bool:
    return rect.width >= 0.9 * page.rect.width and rect.height >= 0.9 * page.rect.height


def _vector_lines(page: fitz.Page, min_len: float) -> list[_Line]:
    """Long horizontal strokes that stand alone: an answer rule touches no other stroke.

    A stroke that meets a vertical, a diagonal or a curve is the edge of a printed box, table
    or diagram, however long it is.
    """
    candidates: list[_Line] = []
    joined: list[Box] = []
    for path in page.get_drawings():
        framed = _is_frame(path["rect"], page)
        for item in path["items"]:
            stroke = _flat_stroke(item)
            if stroke is None:
                if not framed:
                    joined.append(_item_box(item))
                continue
            x0, x1, y = stroke
            line = _Line(x0, y, x1, y - _WRITING_HEIGHT)
            if x1 - x0 >= min_len and line not in candidates:
                candidates.append(line)
    return [
        line
        for line in candidates
        if not any(
            box[0] - _JOIN <= line.x1
            and line.x0 <= box[2] + _JOIN
            and box[1] - _JOIN <= line.y <= box[3] + _JOIN
            for box in joined
        )
    ]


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
        if _LEADER.match(word.text) or (unit and word.x0 - unit[-1].x1 > 14):
            break
        if word.text.lower() in _CONNECTORS or word.text.endswith(("=", ":")):
            return None  # ``or x =`` labels the next rule on the line, it is not a unit
        if word.text in _CLOSERS:
            break  # the ``}`` that closes a printed set is not a unit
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
    roman_x: float = 0.0  # left edge of the roman label; a letter set further right is nested in it
    inner: str | None = None  # lettered part nested under a roman numeral
    base: str | None = None  # id of the last labelled leaf; a bracket without a label extends it
    extra: int = 0  # brackets since that leaf closed
    anchor: tuple[int, float] | None = None  # (page, y0) of the deepest label
    question: tuple[int, float] | None = None  # (page, y0) of the question number

    def leaf_id(self, *, as_letter: bool = False) -> str:
        roman, letter = self.roman, self.letter
        if as_letter and roman is not None and self.inner is None:
            roman, letter = None, roman[0]
        return (
            f"{self.number}{letter or ''}"
            + (f"_{roman}" if roman else "")
            + (f"_{self.inner}" if self.inner else "")
        )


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
    images: list[Box]  # raster pictures, other than a page-sized backdrop


def _images(page: fitz.Page) -> list[Box]:
    boxes = [tuple(info["bbox"]) for info in page.get_image_info()]
    return [b for b in boxes if not _is_frame(fitz.Rect(b), page)]


def _page_model(page: fitz.Page) -> _PageModel:
    words = _words(page)
    try:
        lattices = detect_lattices(page, words)
    except LatticeError as exc:
        raise GeometryError(f"page {(page.number or 0) + 1}: {exc}") from exc
    return _PageModel(
        page,
        words,
        lattices,
        _answer_lines(page, words, lattices),
        _rule_length(words),
        _images(page),
    )


def locate_leaves(
    pdf: Path,
    tariffs: Mapping[str, int],
    *,
    drawing_leaves: Collection[str] = (),
    soft_drawing_leaves: Collection[str] = (),
    overrides: Sequence[Override] = (),
) -> list[LeafGeometry]:
    """Map every scheme leaf to its answer regions; hard-fail on any disagreement.

    ``drawing_leaves`` names the leaves whose mark scheme asks the candidate to draw, mark or
    label on a diagram; they get a ``diagram`` region from the vector art in their band, and
    fail if there is none. ``soft_drawing_leaves`` (leaves the renderer cannot draw on) take
    the same region when the art is there and need no art. ``overrides`` correct single leaves
    (see :class:`Override`); each one needs a reason and must match a detected leaf.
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
        by_id = {ov.final_id: ov for ov in overrides}
        leaves = [
            _leaf_geometry(
                leaf,
                models,
                by_id.get(leaf.leaf_id),
                drawing=leaf.leaf_id in drawing_leaves,
                soft=leaf.leaf_id in soft_drawing_leaves,
            )
            for leaf in _fold_leaves(closed, overrides)
        ]
    finally:
        doc.close()
    _validate(leaves, tariffs)
    return leaves


def _leaf_geometry(
    leaf: _Closed,
    models: dict[int, _PageModel],
    override: Override | None,
    *,
    drawing: bool,
    soft: bool,
) -> LeafGeometry:
    continued_to = leaf.segments[-1][0] if len(leaf.segments) > 1 else None
    if override is None:
        regions = _regions(leaf, models, drawing=drawing, soft=soft)
    else:
        if override.regions is None:
            regions = _regions(leaf, models, drawing=drawing, soft=soft)
        else:
            regions = tuple(_override_regions(override.regions, models, leaf.leaf_id))
        regions += tuple(_override_regions(override.add_regions, models, leaf.leaf_id))
        continued_to = override.continued_to or continued_to
    return LeafGeometry(leaf.leaf_id, leaf.segments[0][0], leaf.tariff, regions, continued_to)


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
        if ctx.number is None or (ctx.anchor is None and ctx.base is None):
            raise GeometryError(f"page {page_no}: mark bracket {word.text} before any label")
        tariff = int(m.group(1))
        if ctx.anchor is None:
            # A further bracket under the same label: a numbered part (1., 2.) or a split mark.
            ctx.extra += 1
            leaf_id = f"{ctx.base}+{ctx.extra}"
            previous = closed[-1]
            anchor = (previous.segments[-1][0], previous.bracket.y1 + _BRACKET_TOLERANCE)
        else:
            leaf_id = ctx.leaf_id()
            if leaf_id not in tariffs and ctx.leaf_id(as_letter=True) in tariffs:
                leaf_id = ctx.leaf_id(as_letter=True)
            ctx.base, ctx.extra, anchor = leaf_id, 1, ctx.anchor
        segments = _leaf_segments(anchor, page_no, word, heights)
        closed.append(_Closed(leaf_id, tariff, segments, word, ctx.question or anchor))
        ctx.anchor = None
    elif _NUMBER.match(word.text) and word.x0 < _NUMBER_X * width and not _in_zone(word, zones):
        ctx.number, ctx.letter, ctx.roman, ctx.inner = word.text, None, None, None
        ctx.anchor = ctx.question = (page_no, word.y0)
    elif _ROMAN.match(word.text) and word.x0 < _ROMAN_X * width:
        ctx.roman, ctx.roman_x, ctx.inner = word.text[1:-1], word.x0, None
        ctx.anchor = (page_no, word.y0)
    elif _LETTER.match(word.text) and word.x0 < _LETTER_X * width:
        if ctx.roman is not None and word.x0 > ctx.roman_x + _NESTED_INDENT:
            ctx.inner = word.text[1:-1]
        else:
            ctx.letter, ctx.roman, ctx.inner = word.text[1:-1], None, None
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


def _is_fraction_bar(stroke: fitz.Rect, words: list[_Word]) -> bool:
    """A horizontal stroke with text directly above and below it, in line with it."""
    y = (stroke.y0 + stroke.y1) / 2
    aligned = [w for w in words if stroke.x0 - 3 <= (w.x0 + w.x1) / 2 <= stroke.x1 + 3]
    above = any(y - _FRACTION_REACH <= w.yc < y for w in aligned)
    below = any(y < w.yc <= y + _FRACTION_REACH for w in aligned)
    return above and below


def _art_rects(model: _PageModel) -> list[Box]:
    """Boxes of the vector art on a page, ignoring rules, lattices, fraction bars and frames."""
    page = model.page
    boxes: list[Box] = []
    for path in page.get_drawings():
        r = path["rect"]
        rule = r.height <= _THIN and r.width >= model.rule_length
        fraction_bar = r.height <= _THIN and _is_fraction_bar(r, model.words)
        in_lattice = any(
            lat.bbox[0] - 1 <= r.x0
            and r.x1 <= lat.bbox[2] + 1
            and lat.bbox[1] - 1 <= r.y0
            and r.y1 <= lat.bbox[3] + 1
            for lat in model.lattices
        )
        if not (_is_frame(r, page) or rule or fraction_bar or in_lattice):
            boxes.append((r.x0, r.y0, r.x1, r.y1))
    return boxes


def _obstacles(model: _PageModel, y_start: float, y_end: float) -> list[Box]:
    """Vector art and images that reach into a band, cut to it: writing never goes over them.

    Marks in the page margin are not part of any figure.
    """
    width = model.page.rect.width
    obstacles: list[Box] = []
    for x0, y0, x1, y1 in [*_art_rects(model), *model.images]:
        in_margin = x1 <= _PAGE_MARGIN or x0 >= width - _PAGE_MARGIN
        if not in_margin and min(y1, y_end) > max(y0, y_start):
            obstacles.append((x0, max(y0, y_start), x1, min(y1, y_end)))
    return obstacles


def _art_box(model: _PageModel, y_start: float, y_end: float) -> Box | None:
    """Union of the vector art that lies inside a band."""
    boxes = [b for b in _art_rects(model) if not (b[1] < y_start - 1 or b[3] > y_end + 1)]
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _regions(
    leaf: _Closed, models: dict[int, _PageModel], *, drawing: bool, soft: bool = False
) -> tuple[Region, ...]:
    regions: list[Region] = []
    wants_art = drawing or soft
    has_space = any(
        [ln for ln in models[page].lines if start <= ln.y <= end]
        or [lat for lat in models[page].lattices if _overlaps(lat.bbox, start, end)]
        for page, start, end in leaf.segments
    )
    diagram_found = False
    for index, (page_no, y_start, y_end) in enumerate(leaf.segments):
        model = models[page_no]
        lines = [ln for ln in model.lines if y_start <= ln.y <= y_end]
        lattices = [lat for lat in model.lattices if _overlaps(lat.bbox, y_start, y_end)]
        top = y_start
        if wants_art and leaf.question[0] == page_no:
            top = min(y_start, leaf.question[1])
        art = _art_box(model, top, y_end)
        diagram_found = diagram_found or art is not None
        if art is not None and not wants_art and not has_space:
            raise GeometryError(
                f"{leaf.leaf_id}: vector art but no rule or lattice, not flagged as a drawing leaf"
            )
        if not wants_art:
            art = None
        blocked = [lat.bbox for lat in lattices] + ([art] if art else [])
        if lines or not blocked:
            last = index == len(leaf.segments) - 1
            working = _working_region(
                model,
                page_no,
                lines,
                (y_start, y_end),
                leaf.bracket if last else None,
                [*blocked, *_obstacles(model, y_start, y_end)],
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
        if leaf.tariff != tariffs[leaf.leaf_id]:
            raise GeometryError(
                f"{leaf.leaf_id}: bracket tariff {leaf.tariff} != scheme tariff "
                f"{tariffs[leaf.leaf_id]}"
            )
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
