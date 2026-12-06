"""Detect ruled lattices (graph grids and tables) from a page's vector strokes.

A lattice is a connected set of horizontal and vertical strokes with at least three
distinct x and three distinct y positions (two cells each way). A regular, text-free lattice
of at least ten lines each way is a ``grid`` (graph paper); anything else is a ``table``.
"""

from __future__ import annotations

import itertools
import re
import statistics
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    import fitz

Box = tuple[float, float, float, float]

_THIN = 1.5
_TOUCH = 1.0
_MIN_GRID_LINES = 10
_MAX_GRID_PITCH = 20.0
_REGULAR_SHARE = 0.7
_PITCH_TOLERANCE = 0.3
_MAX_WORDS_IN_GRID = 3
_MAX_WORD_DENSITY = 0.02  # annotations (A, B, 'best-fit line') per square on graph paper
_ROW_TOLERANCE = 3.0
_MIN_CLOSED_SHARE = 0.5  # of the cells between lines, bounded on all four sides
_AXIS_RESIDUAL = 2.0
_MINUS = "\u2212"
_NUMERIC = re.compile(rf"^[-{_MINUS}]?\d+(\.\d+)?$")


class LatticeError(ValueError):
    """The strokes or axis labels of a lattice are inconsistent."""


class WordLike(Protocol):
    @property
    def x0(self) -> float: ...
    @property
    def y0(self) -> float: ...
    @property
    def x1(self) -> float: ...
    @property
    def y1(self) -> float: ...
    @property
    def text(self) -> str: ...


@dataclass(frozen=True)
class Cell:
    bbox: Box
    text: str
    fillable: bool


@dataclass(frozen=True)
class Lattice:
    kind: str  # "grid" or "table"
    bbox: Box
    grid: dict[str, Any] | None = None
    cells: tuple[tuple[Cell, ...], ...] = field(default=())


def _strokes(
    page: fitz.Page,
) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Horizontal ``(y, x0, x1)`` and vertical ``(x, y0, y1)`` strokes from lines and rects."""
    horizontal: list[tuple[float, float, float]] = []
    vertical: list[tuple[float, float, float]] = []
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "l":
                (ax, ay), (bx, by) = (item[1].x, item[1].y), (item[2].x, item[2].y)
                if abs(ay - by) <= _THIN / 2:
                    horizontal.append(((ay + by) / 2, min(ax, bx), max(ax, bx)))
                elif abs(ax - bx) <= _THIN / 2:
                    vertical.append(((ax + bx) / 2, min(ay, by), max(ay, by)))
            elif item[0] == "re":
                r = item[1]
                if r.height <= _THIN:
                    horizontal.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
                elif r.width <= _THIN:
                    vertical.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
                else:
                    horizontal += [(r.y0, r.x0, r.x1), (r.y1, r.x0, r.x1)]
                    vertical += [(r.x0, r.y0, r.y1), (r.x1, r.y0, r.y1)]
    return horizontal, vertical


def _components(
    horizontal: list[tuple[float, float, float]], vertical: list[tuple[float, float, float]]
) -> list[tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]]:
    """Group strokes that touch (a horizontal meets a vertical)."""
    n = len(horizontal)
    parent = list(range(n + len(vertical)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (y, x0, x1) in enumerate(horizontal):
        for j, (x, y0, y1) in enumerate(vertical):
            touches = x0 - _TOUCH <= x <= x1 + _TOUCH and y0 - _TOUCH <= y <= y1 + _TOUCH
            if touches:
                parent[find(i)] = find(n + j)
    groups: dict[
        int, tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]
    ] = {}
    for i in range(n + len(vertical)):
        hs, vs = groups.setdefault(find(i), ([], []))
        (hs if i < n else vs).append(horizontal[i] if i < n else vertical[i - n])
    return [group for group in groups.values() if group[0] and group[1]]


def _positions(values: list[float]) -> list[float]:
    """Sorted distinct positions, merging values within one stroke width."""
    merged: list[float] = []
    for value in sorted(values):
        if merged and value - merged[-1] <= _TOUCH:
            continue
        merged.append(value)
    return merged


def _spans(strokes: list[tuple[float, float, float]], at: float, low: float, high: float) -> bool:
    """A stroke at ``at`` (a y for horizontals, an x for verticals) covers ``low`` to ``high``."""
    return any(
        abs(pos - at) <= _TOUCH and start - _TOUCH <= low and end + _TOUCH >= high
        for pos, start, end in strokes
    )


def _closed_share(
    hs: list[tuple[float, float, float]],
    vs: list[tuple[float, float, float]],
    xs: list[float],
    ys: list[float],
) -> float:
    """Share of the cells between neighbouring lines that have a stroke on every side."""
    cells = list(itertools.product(itertools.pairwise(xs), itertools.pairwise(ys)))
    closed = sum(
        _spans(hs, top, left, right)
        and _spans(hs, bottom, left, right)
        and _spans(vs, left, top, bottom)
        and _spans(vs, right, top, bottom)
        for (left, right), (top, bottom) in cells
    )
    return closed / len(cells)


def _is_grid(xs: list[float], ys: list[float], words_inside: int) -> bool:
    if len(xs) < _MIN_GRID_LINES or len(ys) < _MIN_GRID_LINES:
        return False
    squares = (len(xs) - 1) * (len(ys) - 1)
    if words_inside > max(_MAX_WORDS_IN_GRID, _MAX_WORD_DENSITY * squares):
        return False
    for positions in (xs, ys):
        pitch = _pitch(positions)
        if pitch > _MAX_GRID_PITCH or _regular_share(positions, pitch) < _REGULAR_SHARE:
            return False
    return True


def _pitch(positions: list[float]) -> float:
    """The spacing most lines share; stray lines (curves, axes) do not shift it."""
    gaps = [b - a for a, b in itertools.pairwise(positions)]
    best = max(gaps, key=lambda g: sum(abs(other - g) <= _PITCH_TOLERANCE for other in gaps))
    return statistics.mean(g for g in gaps if abs(g - best) <= _PITCH_TOLERANCE)


def _regular_share(positions: list[float], pitch: float) -> float:
    """Share of lines with a neighbour one pitch away; stray lines (axes, curves) have none."""
    on_pitch = sum(
        any(abs(abs(other - position) - pitch) <= _PITCH_TOLERANCE for other in positions)
        for position in positions
    )
    return on_pitch / len(positions)


def _fit(ticks: list[tuple[float, float]]) -> tuple[dict[str, float], float] | None:
    """Least-squares ``page = a * value + b`` through (value, page) ticks, and its worst miss."""
    n = len(ticks)
    sv, sp = sum(v for v, _ in ticks), sum(p for _, p in ticks)
    svv, svp = sum(v * v for v, _ in ticks), sum(v * p for v, p in ticks)
    denominator = n * svv - sv * sv
    if denominator == 0:
        return None
    a = (n * svp - sv * sp) / denominator
    b = (sp - a * sv) / n
    return {"a": a, "b": b}, max(abs(a * v + b - p) for v, p in ticks)


def _axis(ticks: list[tuple[float, float]]) -> dict[str, float] | None:
    """Axis transform from labelled ticks; an off-tick origin '0' is dropped if others agree."""
    if len(ticks) < 2:
        return None
    fitted = _fit(ticks)
    if fitted is None:
        return None
    if fitted[1] <= _AXIS_RESIDUAL:
        return fitted[0]
    others = [tick for tick in ticks if tick[0] != 0]
    if 3 <= len(others) < len(ticks):
        retried = _fit(others)
        if retried is not None and retried[1] <= _AXIS_RESIDUAL:
            return retried[0]
    raise LatticeError("axis labels are not linear on the grid")


def _number(text: str) -> float:
    return float(text.replace(_MINUS, "-"))


def _tick_row(words: list[WordLike]) -> list[WordLike]:
    """The row of labels nearest the grid; an axis title further down is not a tick."""
    rows: list[list[WordLike]] = []
    for word in sorted(words, key=lambda w: w.y0):
        if rows and word.y0 - rows[-1][0].y0 <= _ROW_TOLERANCE:
            rows[-1].append(word)
        else:
            rows.append([word])
    return next((row for row in rows if len(row) >= 2), rows[0] if rows else [])


def _grid_axes(bbox: Box, words: Sequence[WordLike]) -> tuple[dict[str, float] | None, ...]:
    x0, y0, x1, y1 = bbox
    numeric = [w for w in words if _NUMERIC.match(w.text)]
    below = [
        w for w in numeric if x0 - 3 <= (w.x0 + w.x1) / 2 <= x1 + 3 and y1 - 2 <= w.y0 <= y1 + 30
    ]
    x_ticks = [(_number(w.text), (w.x0 + w.x1) / 2) for w in _tick_row(below)]
    y_ticks = [
        (_number(w.text), (w.y0 + w.y1) / 2)
        for w in numeric
        if x0 - 45 <= w.x1 <= x0 + 2 and y0 - 6 <= (w.y0 + w.y1) / 2 <= y1 + 6
    ]
    return _axis(x_ticks), _axis(y_ticks)


def _cells(
    xs: list[float], ys: list[float], words: Sequence[WordLike]
) -> tuple[tuple[Cell, ...], ...]:
    rows: list[tuple[Cell, ...]] = []
    for y_top, y_bottom in itertools.pairwise(ys):
        row: list[Cell] = []
        for x_left, x_right in itertools.pairwise(xs):
            inside = sorted(
                (
                    w
                    for w in words
                    if x_left <= (w.x0 + w.x1) / 2 <= x_right
                    and y_top <= (w.y0 + w.y1) / 2 <= y_bottom
                ),
                key=lambda w: (round((w.y0 + w.y1) / 2 / 3), w.x0),
            )
            text = " ".join(w.text for w in inside)
            row.append(Cell((x_left, y_top, x_right, y_bottom), text, fillable=not text))
        rows.append(tuple(row))
    return tuple(rows)


def detect_lattices(page: fitz.Page, words: Sequence[WordLike]) -> list[Lattice]:
    """Every grid and table on the page, top to bottom."""
    found: list[Lattice] = []
    for hs, vs in _components(*_strokes(page)):
        ys, xs = _positions([h[0] for h in hs]), _positions([v[0] for v in vs])
        if len(xs) < 3 or len(ys) < 3:
            continue
        bbox = (xs[0], ys[0], xs[-1], ys[-1])
        inside = [
            w
            for w in words
            if bbox[0] <= (w.x0 + w.x1) / 2 <= bbox[2] and bbox[1] <= (w.y0 + w.y1) / 2 <= bbox[3]
        ]
        if _is_grid(xs, ys, len(inside)):
            x_axis, y_axis = _grid_axes(bbox, words)
            grid = {
                "pitch_x": _pitch(xs),
                "pitch_y": _pitch(ys),
                "columns": len(xs) - 1,
                "rows": len(ys) - 1,
                "x_axis": x_axis,
                "y_axis": y_axis,
            }
            found.append(Lattice("grid", bbox, grid=grid))
        elif _closed_share(hs, vs, xs, ys) >= _MIN_CLOSED_SHARE:
            found.append(Lattice("table", bbox, cells=_cells(xs, ys, words)))
        # else: a circuit's connected wires close few cells, so they are art, not a table
    return sorted(found, key=lambda lat: (lat.bbox[1], lat.bbox[0]))
