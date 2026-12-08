"""Graphs on a ruled grid: scale, crosses, best-fit line, gradient triangle (plan section 6).

``GridMap`` is the data-to-page transform of a grid, either chosen here (blank P6 grid) or
read from printed axes (``lattice`` records it). Each drawing function takes a ``variant``:
``correct`` meets its marking criterion and the named errors break exactly one. All criterion
measurements come from the centrelines the renderer drew, never from pixels.
"""

from __future__ import annotations

import dataclasses
import itertools
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

from scripts.synth_written import diagrams, tables
from scripts.synth_written.diagrams import Ctx, Drawn, Point, Shape

if TYPE_CHECKING:
    from collections.abc import Sequence

Box = tuple[float, float, float, float]
Scale = Literal["correct", "awkward", "small"]
Plot = Literal["correct", "offset"]
Fit = Literal["correct", "dot_to_dot", "through_origin", "thick", "broken"]
Triangle = Literal["large", "small"]
AxisLabels = Literal["correct", "reversed", "no_unit", "missing", "x_missing", "y_missing"]

NICE = (1.0, 2.0, 5.0)  # mantissas of a sensible step per large square (10 small squares)
AWKWARD = (1.5, 3.0, 6.0, 7.0, 9.0)  # not the 1, 2, 5 a marker expects
PLOT_TOLERANCE_SQUARES = 0.4
PLOT_BAD_SQUARES = 1.5
THIN_MM, THICK_MM = 0.5, 1.25
_SMALL_FILL = (0.15, 0.5)
_THICK_OFFSET_MM = 0.55
_GAP_MM = (4.0, 7.0)  # the pen-lift of a broken line
_GAP_MIN_MM = 3.0
_LABEL_BAND_PT = (10.0, 36.0)  # label cells lie this far beyond the grid edge


@dataclass(frozen=True)
class GridMap:
    """``page = a * value + b`` on each axis, plus the grid it lives on."""

    bbox: Box
    pitch_x: float
    pitch_y: float
    x_a: float
    x_b: float
    y_a: float
    y_b: float

    @property
    def x_step(self) -> float:
        """Data units per large square (ten small squares)."""
        return 10.0 * self.pitch_x / abs(self.x_a)

    @property
    def y_step(self) -> float:
        return 10.0 * self.pitch_y / abs(self.y_a)

    @property
    def x_min(self) -> float:
        return (self.bbox[0] - self.x_b) / self.x_a

    @property
    def y_min(self) -> float:
        return (self.bbox[3] - self.y_b) / self.y_a

    def to_page(self, x: float, y: float) -> Point:
        return (self.x_a * x + self.x_b, self.y_a * y + self.y_b)

    def from_page(self, px: float, py: float) -> tuple[float, float]:
        return ((px - self.x_b) / self.x_a, (py - self.y_b) / self.y_a)

    @property
    def origin(self) -> Point:
        """Where the drawn axes meet: the grid's bottom-left corner."""
        return (self.bbox[0], self.bbox[3])


def from_axes(bbox: Box, grid: dict[str, Any]) -> GridMap:
    """The mapping of a grid whose printed axes were detected by ``lattice``."""
    x_axis, y_axis = grid.get("x_axis"), grid.get("y_axis")
    if not x_axis or not y_axis:
        raise ValueError("grid has no printed axes")
    return GridMap(
        bbox,
        grid["pitch_x"],
        grid["pitch_y"],
        x_axis["a"],
        x_axis["b"],
        y_axis["a"],
        y_axis["b"],
    )


def _steps(mantissas: Sequence[float]) -> list[float]:
    return sorted(m * 10.0**k for k in range(-4, 7) for m in mantissas)


def _axis_scale(lo: float, hi: float, squares: int, variant: str) -> tuple[float, float] | None:
    """(step per large square, value at the grid's low edge) or None if nothing fits."""
    mantissas = AWKWARD if variant == "awkward" else NICE
    for step in _steps(mantissas):
        span = squares / 10.0 * step
        origins = ([0.0] if lo >= 0 else []) + [
            math.floor(lo / (step / d)) * (step / d) for d in (1, 2, 5)
        ]
        for origin in origins:
            fill = (hi - lo) / span
            if hi > origin + span + 1e-9 * span:
                continue
            if variant == "small":
                if _SMALL_FILL[0] <= fill <= _SMALL_FILL[1]:
                    return step, origin
            elif fill > 0.5:
                return step, origin
    return None


def choose_scale(
    bbox: Box,
    grid: dict[str, Any],
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    variant: Scale,
) -> GridMap:
    """Pick a scale for the data.

    ``correct``: a nice step, data filling over half the grid in both directions.
    ``awkward``: a step a marker does not expect (3, 6, 9, 1.5 or 7 per large square).
    ``small``: a nice step but the data fills under half the grid.
    """
    if variant not in ("correct", "awkward", "small"):
        raise ValueError(f"variant must be 'correct', 'awkward' or 'small', got {variant!r}")
    if max(xs) == min(xs) or max(ys) == min(ys):
        raise ValueError("data cannot fill the grid: no spread in one direction")
    sx = _axis_scale(min(xs), max(xs), int(grid["columns"]), variant)
    sy = _axis_scale(min(ys), max(ys), int(grid["rows"]), variant)
    if sx is None or sy is None:
        raise ValueError("data cannot fill the grid with that scale")
    pitch_x, pitch_y = float(grid["pitch_x"]), float(grid["pitch_y"])
    x_a = 10.0 * pitch_x / sx[0]
    y_a = -10.0 * pitch_y / sy[0]
    return GridMap(bbox, pitch_x, pitch_y, x_a, bbox[0] - x_a * sx[1], y_a, bbox[3] - y_a * sy[1])


def _mantissa(step: float) -> float:
    return round(step / 10.0 ** math.floor(math.log10(step)), 6)


def scale_measures(gm: GridMap, xs: Sequence[float], ys: Sequence[float]) -> dict[str, float]:
    """Share of the grid the plotted data spans in each direction, and whether steps are nice."""
    px = [gm.to_page(x, y)[0] for x, y in zip(xs, ys, strict=True)]
    py = [gm.to_page(x, y)[1] for x, y in zip(xs, ys, strict=True)]
    nice = all(_mantissa(s) in NICE for s in (gm.x_step, gm.y_step))
    return {
        "fill_x": (max(px) - min(px)) / (gm.bbox[2] - gm.bbox[0]),
        "fill_y": (max(py) - min(py)) / (gm.bbox[3] - gm.bbox[1]),
        "nice": 1.0 if nice else 0.0,
    }


def _intersection(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Where the chord of path ``a`` crosses the chord of path ``b``."""
    p, r = a[0], a[-1] - a[0]
    q, s = b[0], b[-1] - b[0]
    denominator = r[0] * s[1] - r[1] * s[0]
    t = ((q[0] - p[0]) * s[1] - (q[1] - p[1]) * s[0]) / denominator
    return p + t * r


def _squares(gm: GridMap, dx: float, dy: float) -> float:
    return math.hypot(dx / gm.pitch_x, dy / gm.pitch_y)


def plot_crosses(
    ctx: Ctx, gm: GridMap, xs: Sequence[float], ys: Sequence[float], *, variant: Plot
) -> Drawn:
    """A small cross at every data point.

    ``correct``: every centre within 0.4 of a small square. ``offset``: one or two points
    (their indices in ``series['bad_index']``) at least 1.5 squares off, the rest as correct.
    """
    if variant not in ("correct", "offset"):
        raise ValueError(f"variant must be 'correct' or 'offset', got {variant!r}")
    rng = diagrams._rng(ctx.seed, 5)
    n = len(xs)
    bad = (
        set(rng.choice(n, size=int(rng.choice([1, 2])), replace=False).tolist())
        if variant == "offset"
        else set()
    )
    half = 0.55 * gm.pitch_x
    shapes: list[Shape] = []
    offsets: list[float] = []
    for i, (x, y) in enumerate(zip(xs, ys, strict=True)):
        target = np.asarray(gm.to_page(x, y))
        angle = rng.uniform(0.0, 2.0 * math.pi)
        squares = rng.uniform(1.7, 2.3) if i in bad else 0.2 * math.sqrt(rng.uniform())
        centre = target + squares * np.array(
            [math.cos(angle) * gm.pitch_x, math.sin(angle) * gm.pitch_y]
        )
        arms = [
            [(centre[0] - half, centre[1] - half), (centre[0] + half, centre[1] + half)],
            [(centre[0] - half, centre[1] + half), (centre[0] + half, centre[1] - half)],
        ]

        def offset_of(paths: list[np.ndarray], target: np.ndarray = target) -> float:
            c = _intersection(paths[0], paths[1])
            return _squares(gm, c[0] - target[0], c[1] - target[1])

        accept = (
            (lambda paths, f=offset_of: f(paths) >= PLOT_BAD_SQUARES)
            if i in bad
            else (lambda paths, f=offset_of: f(paths) <= PLOT_TOLERANCE_SQUARES)
        )
        pair = diagrams.stroke_set(ctx, 100 + i, arms, "cross_arm", accept=accept)
        shapes += pair
        c = _intersection(np.asarray(pair[0].points), np.asarray(pair[1].points))
        offsets.append(_squares(gm, c[0] - target[0], c[1] - target[1]))
    good = [o for o in offsets if o < PLOT_BAD_SQUARES]
    return Drawn(
        tuple(shapes),
        {
            "max_offset_squares": max(good) if good else 0.0,
            "bad_points": float(sum(o >= PLOT_BAD_SQUARES for o in offsets)),
        },
        {
            "offset_squares": tuple(offsets),
            "bad_index": tuple(float(i) for i in sorted(bad)),
        },
    )


def cross_centres(shapes: Sequence[Shape]) -> list[Point]:
    """Where each cross's two arms meet, from the strokes as drawn: the candidate's own plots."""
    arms = [shape for shape in shapes if shape.kind == "cross_arm"]
    if len(arms) % 2:
        raise ValueError("every cross has two arms")
    centres = (
        _intersection(np.asarray(a.points), np.asarray(b.points))
        for a, b in zip(arms[::2], arms[1::2], strict=True)
    )
    return [(float(c[0]), float(c[1])) for c in centres]


def fit_measures(
    gm: GridMap, strokes: Sequence[np.ndarray], centres: Sequence[Point], *, straight: bool
) -> dict[str, float]:
    """How the drawn line (or curve) lies on the candidate's own crosses, and how it was drawn.

    ``strokes`` are the centrelines of one line's strokes in drawing order (one for a continuous
    line). ``max_residual_squares`` and ``rms_residual_squares`` are the crosses' distances from the
    line (from the infinite chord for a ``straight`` line, from the drawn path otherwise) in small
    squares; ``max_gap_mm`` is the longest pen-lift between strokes (0 for one stroke);
    ``curvature_squares`` is how far the drawn path strays from its own chord (0 if it is straight).
    """
    joined = np.vstack(strokes)
    chord = np.array([strokes[0][0], strokes[-1][-1]])
    if straight:
        distances = [_distance_to_line(chord, c) for c in centres]
    else:
        distances = [
            min(
                diagrams._distance_to_segment(c, joined[i], joined[i + 1])
                for i in range(len(joined) - 1)
            )
            for c in centres
        ]
    squares = np.asarray(distances) / gm.pitch_x
    gaps = [float(np.hypot(*(b[0] - a[-1]))) / diagrams.MM for a, b in itertools.pairwise(strokes)]
    return {
        "max_residual_squares": float(squares.max()),
        "rms_residual_squares": float(np.sqrt((squares**2).mean())),
        "max_gap_mm": max(gaps, default=0.0),
        "curvature_squares": max(_distance_to_line(chord, p) for p in joined) / gm.pitch_x,
    }


def _fit(gm: GridMap, xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float]:
    """Least-squares slope with the intercept set so points split evenly about the line."""
    slope = float(np.polyfit(xs, ys, 1)[0])
    intercept = float(np.median([y - slope * x for x, y in zip(xs, ys, strict=True)]))
    return slope, intercept


def _side_counts(path: np.ndarray, gm: GridMap, xs: Sequence[float], ys: Sequence[float]) -> int:
    """|points above - points below| the drawn line, in page space."""
    a, d = path[0], path[-1] - path[0]
    above = below = 0
    for x, y in zip(xs, ys, strict=True):
        px, py = gm.to_page(x, y)
        cross = d[0] * (py - a[1]) - d[1] * (px - a[0])
        if cross < 0:
            above += 1  # page y points down, so a negative cross product is above the line
        else:
            below += 1
    return abs(above - below)


def _distance_to_line(path: np.ndarray, p: Point) -> float:
    a, d = path[0], path[-1] - path[0]
    return abs(d[0] * (p[1] - a[1]) - d[1] * (p[0] - a[0])) / float(np.hypot(*d))


def draw_fit_line(
    ctx: Ctx,
    gm: GridMap,
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    variant: Fit,
    crosses: Sequence[Shape] | None = None,
) -> Drawn:
    """A line through the plotted points.

    ``correct``: one thin ruled line, best fit, points balanced either side. Errors:
    ``dot_to_dot`` joins consecutive points, ``through_origin`` is forced through the axes'
    crossing, ``thick`` is drawn over several times, ``broken`` lifts the pen part way along.
    With the ``crosses`` the candidate drew (``plot_crosses(...).shapes``) the residuals are
    measured against those, not against the data they were meant to show.
    """
    if variant not in ("correct", "dot_to_dot", "through_origin", "thick", "broken"):
        raise ValueError(f"variant must be a Fit variant, got {variant!r}")
    slope, intercept = _fit(gm, xs, ys)
    lo, hi = min(xs), max(xs)
    ends = [gm.to_page(x, slope * x + intercept) for x in (lo, hi)]
    if variant == "dot_to_dot":
        order = sorted(range(len(xs)), key=lambda i: xs[i])
        path: list[Point] = [gm.to_page(xs[i], ys[i]) for i in order]
    elif variant == "through_origin":
        px = [gm.to_page(x, y) for x, y in zip(xs, ys, strict=True)]
        cx, cy = np.mean([p[0] for p in px]), np.mean([p[1] for p in px])
        ox, oy = gm.origin
        reach = (ends[1][0] - ox) / (cx - ox)
        path = [gm.origin, (float(ox + reach * (cx - ox)), float(oy + reach * (cy - oy)))]
    else:
        path = ends
    if variant == "thick":
        shift = np.array([0.0, _THICK_OFFSET_MM * diagrams.MM])
        passes = [[(p[0] + k * shift[0], p[1] + k * shift[1]) for p in path] for k in (-1, 0, 1)]
    elif variant == "broken":
        passes = _broken(ctx, path)
    else:
        passes = [path]

    def accept(paths: list[np.ndarray]) -> bool:
        whole = np.array([paths[0][0], paths[-1][-1]])  # a broken line is judged as one line
        if variant == "correct":
            return _side_counts(paths[0], gm, xs, ys) <= 1
        if variant == "through_origin":
            return _distance_to_line(paths[0], gm.origin) / gm.pitch_x <= 0.5
        if variant == "broken":
            gap = float(np.hypot(*(paths[1][0] - paths[0][-1]))) / diagrams.MM
            return _side_counts(whole, gm, xs, ys) <= 1 and gap >= _GAP_MIN_MM
        return True

    shapes = diagrams.stroke_set(ctx, 200, passes, "line", accept=accept)
    strokes = (
        [np.asarray(s.points) for s in shapes]
        if variant == "broken"
        else [np.asarray(shapes[len(shapes) // 2].points)]
    )
    centre = np.array([strokes[0][0], strokes[-1][-1]])
    spread = 2 * _THICK_OFFSET_MM if variant == "thick" else 0.0
    own = (
        cross_centres(crosses)
        if crosses is not None
        else [gm.to_page(x, y) for x, y in zip(xs, ys, strict=True)]
    )
    measures = {
        "balance_difference": float(_side_counts(centre, gm, xs, ys)),
        "width_mm": spread + max(s.width_mm for s in shapes),
        "segments": float(len(path) - 1),
        "origin_distance_squares": _distance_to_line(centre, gm.origin) / gm.pitch_x,
        **fit_measures(gm, strokes, own, straight=variant != "dot_to_dot"),
    }
    return Drawn(tuple(shapes), measures)


def _broken(ctx: Ctx, path: Sequence[Point]) -> list[list[Point]]:
    """``path`` (two end points) as two collinear strokes with a pen-lift between them."""
    rng = diagrams._rng(ctx.seed, 13)
    a, b = np.asarray(path[0]), np.asarray(path[-1])
    length = float(np.hypot(*(b - a)))
    unit = (b - a) / length
    gap = float(rng.uniform(*_GAP_MM)) * diagrams.MM
    mid = float(rng.uniform(0.4, 0.6)) * length
    first_end, second_start = a + unit * (mid - gap / 2), a + unit * (mid + gap / 2)
    return [
        [(float(a[0]), float(a[1])), (float(first_end[0]), float(first_end[1]))],
        [(float(second_start[0]), float(second_start[1])), (float(b[0]), float(b[1]))],
    ]


def draw_gradient_triangle(
    ctx: Ctx, gm: GridMap, xs: Sequence[float], ys: Sequence[float], *, variant: Triangle
) -> Drawn:
    """A pencil gradient triangle on the best-fit line.

    ``large`` spans 80% of the data's width, ``small`` 15%. ``gradient`` is the data gradient
    its drawn legs give.
    """
    if variant not in ("large", "small"):
        raise ValueError(f"variant must be 'large' or 'small', got {variant!r}")
    slope, intercept = _fit(gm, xs, ys)
    lo, hi = min(xs), max(xs)
    share = 0.8 if variant == "large" else 0.15
    x0 = lo + (0.5 - share / 2) * (hi - lo)
    x1 = x0 + share * (hi - lo)
    a, b = gm.to_page(x0, slope * x0 + intercept), gm.to_page(x1, slope * x1 + intercept)
    corner = (b[0], a[1])
    paths = [[a, b], [a, corner], [corner, b]]
    pencil = dataclasses.replace(ctx.persona, pen="pencil")
    shapes = diagrams.stroke_set(ctx, 300, paths, "triangle", pens=[pencil] * 3)
    run = abs(shapes[1].points[-1][0] - shapes[1].points[0][0])
    rise = abs(shapes[2].points[-1][1] - shapes[2].points[0][1])
    data_width = max(gm.to_page(x, 0.0)[0] for x in xs) - min(gm.to_page(x, 0.0)[0] for x in xs)
    return Drawn(
        tuple(shapes),
        {
            "span_fraction": run / data_width,
            "gradient": (rise / abs(gm.y_a)) / (run / abs(gm.x_a)),
        },
    )


def axis_label_texts(
    x: tuple[str, str], y: tuple[str, str], variant: AxisLabels
) -> tuple[str | None, str | None]:
    """The ``(x axis, y axis)`` label text for ``(quantity, unit)`` pairs.

    ``correct`` is ``quantity / unit`` on each axis; ``reversed`` swaps the two labels;
    ``no_unit`` gives the quantity alone; ``missing`` gives no label; ``x_missing`` and
    ``y_missing`` leave only that axis unlabelled.
    """
    if variant == "correct":
        return tables.heading(*x, "slash"), tables.heading(*y, "slash")
    if variant == "reversed":
        return tables.heading(*y, "slash"), tables.heading(*x, "slash")
    if variant == "no_unit":
        return tables.heading(*x, "no_unit"), tables.heading(*y, "no_unit")
    if variant == "missing":
        return None, None
    if variant == "x_missing":
        return None, tables.heading(*y, "slash")
    if variant == "y_missing":
        return tables.heading(*x, "slash"), None
    raise ValueError(f"variant must be an AxisLabels variant, got {variant!r}")


def label_ok(text: str | None, quantity: str, unit: str) -> bool:
    """Whether ``text`` labels an axis of ``quantity`` in ``unit``: that quantity with that unit."""
    if text is None:
        return False
    forms = {tables.heading(quantity, unit, style) for style in ("slash", "brackets", "bare")}
    return text.strip() in forms


def draw_axis_labels(
    ctx: Ctx,
    gm: GridMap,
    x: tuple[str, str],
    y: tuple[str, str],
    *,
    variant: AxisLabels,
    cells: tuple[Box | None, Box | None] | None = None,
) -> Drawn:
    """Write the x label centred under the grid and the y label above its left edge.

    ``cells`` gives the ``(x label, y label)`` boxes in page points where the question paper has
    room for them (the default bands beside the grid can run into printed text); ``None`` in
    either place keeps that label's default band.
    """
    x_text, y_text = axis_label_texts(x, y, variant)
    left, top, right, bottom = gm.bbox
    near, far = _LABEL_BAND_PT
    bands = (
        (left + 0.2 * (right - left), bottom + near, left + 0.8 * (right - left), bottom + far),
        (left, top - far, left + 0.6 * (right - left), top - near),
    )
    boxes = [(c or band) for c, band in zip(cells or (None, None), bands, strict=True)]
    written = [
        tables.write_cell(ctx, box, text, index=i)
        for i, (text, box) in enumerate(zip((x_text, y_text), boxes, strict=True))
        if text is not None
    ]
    return Drawn(
        (),
        {
            "labels_drawn": float(len(written)),
            "x_label_ok": float(label_ok(x_text, *x)),
            "y_label_ok": float(label_ok(y_text, *y)),
        },
    )
