"""Statistical charts drawn by a candidate: histogram bars and pie sectors (plan section 6).

As in ``diagrams`` and ``graphs``, every function has a ``correct`` variant and a named error
variant, and every measurement is taken from the centrelines drawn. A correct chart is
re-drawn from a derived seed until its drawn geometry meets the criterion.
"""

from __future__ import annotations

import math
from functools import partial
from typing import TYPE_CHECKING, Literal

import numpy as np

from scripts.synth_written import diagrams
from scripts.synth_written.diagrams import Ctx, Drawn, Point, Shape
from scripts.synth_written.hw import pen

if TYPE_CHECKING:
    from collections.abc import Sequence

    from scripts.synth_written.graphs import GridMap

HistogramVariant = Literal["correct", "frequency", "under", "over", "wrong_width", "near_height"]
PieVariant = Literal["correct", "angles"]

BAR_TOLERANCE_SQUARES = 0.5
BAR_BAD_SQUARES = 1.0
BAR_NEAR_SQUARES = (0.6, 0.9)  # a bar that is nearly right: an SC case, never the main scheme
_BAR_SHIFT_SQUARES = (1.4, 2.6)  # how far an error variant moves a bar's top or an edge
_BAR_MIN_SQUARES = 1.0  # the least a drawn bar may stand or span
PIE_TOLERANCE_DEG = 1.5
PIE_DIVIDER_DEG = 0.7  # per divider, so any sector is within PIE_TOLERANCE_DEG
PIE_BAD_DEG = 5.0
_PIE_SHIFT_DEG = (8.0, 9.5)
_PIE_BAD_ACCEPT_DEG = 6.8


def _bar_height_error(path: np.ndarray, target_top: float, pitch_y: float) -> float:
    """Squares between the drawn top (mean over its middle three fifths) and the target.

    The middle is taken of the bar as drawn, so a wall moved inward does not pull its own points
    into the mean.
    """
    left, right = float(path[:, 0].min()), float(path[:, 0].max())
    share = right - left
    middle = path[(path[:, 0] > left + 0.2 * share) & (path[:, 0] < right - 0.2 * share)]
    return abs(float(middle[:, 1].mean()) - target_top) / pitch_y


def _bar_edge_error(path: np.ndarray, left: float, right: float, pitch_x: float) -> float:
    """Squares between the drawn side walls and the class boundaries (the larger of the two)."""
    return max(abs(float(path[0, 0]) - left), abs(float(path[-1, 0]) - right)) / pitch_x


def _bar_accepted(
    paths: list[np.ndarray],
    *,
    mode: str,
    left: float,
    right: float,
    target_top: float,
    pitch_x: float,
    pitch_y: float,
) -> bool:
    """Whether a drawn bar is as its ``mode`` asks: right, near-right, or wrong in one way."""
    height = _bar_height_error(paths[0], target_top, pitch_y)
    edge = _bar_edge_error(paths[0], left, right, pitch_x)
    if mode == "wrong_width":
        return edge >= BAR_BAD_SQUARES and height <= BAR_TOLERANCE_SQUARES
    if mode == "near_height":
        return BAR_NEAR_SQUARES[0] <= height <= BAR_NEAR_SQUARES[1]
    if mode in ("frequency", "under", "over"):
        return height >= BAR_BAD_SQUARES
    return height <= BAR_TOLERANCE_SQUARES


def _bar_plan(
    gm: GridMap,
    classes: Sequence[tuple[float, float, float]],
    variant: str,
    rng: np.random.Generator,
) -> tuple[int | None, float, float, float]:
    """The bar an error variant spoils and how: ``(index, top shift, left shift, right shift)``.

    Shifts are in page points (page y points down, so a positive top shift lowers the bar). Only
    a bar the grid can hold after the shift is chosen; none means the variant cannot be drawn.
    """
    if variant == "correct":
        return None, 0.0, 0.0, 0.0
    base = gm.to_page(0.0, 0.0)[1]
    left_edge, top_edge, right_edge, _ = gm.bbox
    options: list[tuple[int, float, float, float]] = []
    for i, (lo, hi, f) in enumerate(classes):
        left, right = gm.to_page(lo, 0.0)[0], gm.to_page(hi, 0.0)[0]
        target_top = gm.to_page(0.0, f / (hi - lo))[1]
        room_down = (base - target_top) / gm.pitch_y - _BAR_MIN_SQUARES  # squares it may shrink
        room_up = (target_top - top_edge) / gm.pitch_y  # squares it may grow
        if variant in ("under", "over"):
            lo_s, hi_s = _BAR_SHIFT_SQUARES
            if variant == "under" and room_down >= lo_s:
                span = min(hi_s, room_down)
                options.append((i, float(rng.uniform(lo_s, span)) * gm.pitch_y, 0.0, 0.0))
            if variant == "over" and room_up >= lo_s:
                span = min(hi_s, room_up)
                options.append((i, -float(rng.uniform(lo_s, span)) * gm.pitch_y, 0.0, 0.0))
        elif variant == "near_height":
            shift = float(rng.uniform(0.7, 0.8)) * gm.pitch_y
            if room_down >= 0.9:
                options.append((i, shift, 0.0, 0.0))
            if room_up >= 0.9:
                options.append((i, -shift, 0.0, 0.0))
        elif variant == "wrong_width":
            lo_s, hi_s = _BAR_SHIFT_SQUARES
            move = float(rng.uniform(lo_s, hi_s)) * gm.pitch_x
            span = right - left
            if right + move <= right_edge:  # the right wall too far right
                options.append((i, 0.0, 0.0, move))
            if left - move >= left_edge:  # the left wall too far left
                options.append((i, 0.0, -move, 0.0))
            if span - move >= _BAR_MIN_SQUARES * gm.pitch_x:  # the right wall too far left
                options.append((i, 0.0, 0.0, -move))
    if not options:
        raise ValueError(f"no bar can be drawn {variant!r} on the grid")
    return options[int(rng.integers(len(options)))]


def draw_histogram(
    ctx: Ctx,
    gm: GridMap,
    classes: Sequence[tuple[float, float, float]],
    *,
    variant: HistogramVariant,
) -> Drawn:
    """One bar per ``(lower, upper, frequency)`` class, on a grid with printed axes.

    ``correct``: bar height is the frequency density, within half a small square, and the walls
    stand on the class boundaries. Each error spoils one bar:

    - ``frequency``: drawn at its frequency instead (a class whose width is not 1; the bar may
      stand off the printed axis, as the candidate's would);
    - ``under`` and ``over``: 1.4 to 2.6 small squares too short or too tall, on the grid;
    - ``wrong_width``: one wall 1.4 to 2.6 squares from its class boundary, the height right;
    - ``near_height``: the right width and a height 0.6 to 0.9 of a small square off, which is a
      near miss and not a wrong bar (``bad_bars`` does not count it).

    ``bad_bars`` counts the bars a square or more wrong in height or in width.
    """
    if variant not in ("correct", "frequency", "under", "over", "wrong_width", "near_height"):
        raise ValueError(f"variant must be a HistogramVariant, got {variant!r}")
    rng = diagrams._rng(ctx.seed, 7)
    densities = [f / (hi - lo) for lo, hi, f in classes]
    chosen: int | None = None
    top_shift = left_shift = right_shift = 0.0
    modes = ["correct"] * len(classes)
    if variant == "frequency":
        fits = [
            i
            for i, (lo, hi, f) in enumerate(classes)
            if abs(hi - lo - 1.0) > 1e-9 and gm.to_page(0.0, f)[1] >= gm.bbox[1]
        ]
        if not fits:
            raise ValueError("no class has a width other than 1 and a frequency that fits")
        chosen = int(rng.choice(fits))
    else:
        chosen, top_shift, left_shift, right_shift = _bar_plan(gm, classes, variant, rng)
    if chosen is not None:
        modes[chosen] = variant
    base = gm.to_page(0.0, 0.0)[1]
    shapes: list[Shape] = []
    height_errors: list[float] = []
    edge_errors: list[float] = []
    for i, (lo, hi, f) in enumerate(classes):
        left, right = gm.to_page(lo, 0.0)[0], gm.to_page(hi, 0.0)[0]
        target_top = gm.to_page(0.0, densities[i])[1]
        top = gm.to_page(0.0, f if modes[i] == "frequency" else densities[i])[1]
        if i == chosen:
            top += top_shift
        jitter = (
            float(rng.uniform(-0.25, 0.25)) * gm.pitch_y
        )  # drawn for every bar: a steady stream
        if modes[i] in ("correct", "frequency"):  # an error variant is placed, not jittered
            top += jitter
        drawn_left, drawn_right = left, right
        if i == chosen:
            drawn_left, drawn_right = left + left_shift, right + right_shift
        corners = [(drawn_left, base), (drawn_left, top), (drawn_right, top), (drawn_right, base)]

        accept = partial(
            _bar_accepted,
            mode=modes[i],
            left=left,
            right=right,
            target_top=target_top,
            pitch_x=gm.pitch_x,
            pitch_y=gm.pitch_y,
        )
        shape = diagrams.stroke_set(ctx, 400 + i, [corners], "bar", accept=accept)[0]
        shapes.append(shape)
        drawn_path = np.asarray(shape.points)
        height_errors.append(_bar_height_error(drawn_path, target_top, gm.pitch_y))
        edge_errors.append(_bar_edge_error(drawn_path, left, right, gm.pitch_x))
    wrong = [
        i
        for i, (h, e) in enumerate(zip(height_errors, edge_errors, strict=True))
        if h >= BAR_BAD_SQUARES or e >= BAR_BAD_SQUARES
    ]
    good = [h for h in height_errors if h < BAR_BAD_SQUARES]
    near = [i for i, h in enumerate(height_errors) if BAR_NEAR_SQUARES[0] <= h < BAR_BAD_SQUARES]
    return Drawn(
        tuple(shapes),
        {
            "max_height_error_squares": max(good) if good else 0.0,
            "max_edge_error_squares": max(edge_errors),
            "bad_bars": float(len(wrong)),
        },
        {
            "height_error_squares": tuple(height_errors),
            "edge_error_squares": tuple(edge_errors),
            "bad_index": tuple(float(i) for i in wrong),
            "near_index": tuple(float(i) for i in near),
        },
    )


def _wrap(angle_deg: float) -> float:
    return (angle_deg + 180.0) % 360.0 - 180.0


def draw_pie(
    ctx: Ctx,
    centre: Point,
    fractions: Sequence[float],
    *,
    radius_pt: float = 80.0,
    variant: PieVariant,
) -> Drawn:
    """A pie chart: a freehand circle and one ruled radius per sector boundary.

    ``correct``: every sector within 1.5 degrees of ``360 * fraction``. ``angles``: one or two
    boundaries drawn 8 to 9.5 degrees off, so the sectors beside them miss by at least 6.
    """
    if variant not in ("correct", "angles"):
        raise ValueError(f"variant must be 'correct' or 'angles', got {variant!r}")
    if abs(sum(fractions) - 1.0) > 1e-6:
        raise ValueError("fractions must sum to 1")
    n = len(fractions)
    sectors = [360.0 * f for f in fractions]
    rng = diagrams._rng(ctx.seed, 8)
    targets = [90.0 + float(rng.uniform(-5.0, 5.0))]
    for sector in sectors[:-1]:
        targets.append(targets[-1] - sector)  # clockwise on the page
    shift = [0.0] * n
    if variant == "angles":
        eligible = [j for j in range(n) if sectors[j - 1] > 25.0 and sectors[j] > 25.0]
        if not eligible:
            raise ValueError("no boundary has two sectors wider than 25 degrees")
        count = min(int(rng.choice([1, 2])), len(eligible))
        for j in rng.choice(eligible, size=count, replace=False):
            shift[int(j)] = float(rng.choice([-1, 1]) * rng.uniform(*_PIE_SHIFT_DEG))
    circle = [
        (
            centre[0] + radius_pt * math.cos(2.0 * math.pi * k / 12),
            centre[1] + radius_pt * math.sin(2.0 * math.pi * k / 12),
        )
        for k in range(12)
    ]
    outline = pen.pen_path(
        ctx.canvas,
        ctx.dpi,
        [*circle, circle[0]],
        ctx.persona,
        diagrams._derive(ctx.seed, 500, 0),
        ruled=False,
    )
    shapes = [Shape("pie_outline", outline.points_pt, width_mm=outline.width_mm)]
    measured: list[float] = []
    c = np.asarray(centre)
    for j in range(n):
        angle = targets[j] + shift[j] + (0.0 if shift[j] else float(rng.uniform(-0.3, 0.3)))
        rim = c + radius_pt * diagrams._unit(angle)
        ends = [centre, (float(rim[0]), float(rim[1]))]

        def accept(
            paths: list[np.ndarray], t: float = targets[j], shifted: bool = bool(shift[j])
        ) -> bool:
            err = abs(_wrap(diagrams._angle(paths[0][0], paths[0][-1]) - t))
            return err >= _PIE_BAD_ACCEPT_DEG if shifted else err <= PIE_DIVIDER_DEG

        divider = diagrams.stroke_set(ctx, 501 + j, [ends], "pie_divider", accept=accept)[0]
        shapes.append(divider)
        measured.append(diagrams._angle(divider.points[0], divider.points[-1]))
    sector_deg = [(measured[j] - measured[(j + 1) % n]) % 360.0 for j in range(n)]
    sector_err = [sector_deg[j] - sectors[j] for j in range(n)]
    divider_err = [abs(_wrap(measured[j] - targets[j])) for j in range(n)]
    return Drawn(
        tuple(shapes),
        {
            "max_angle_error_deg": max(abs(e) for e in sector_err),
            "bad_dividers": float(sum(e >= PIE_BAD_DEG for e in divider_err)),
        },
        {"sector_angle_deg": tuple(sector_deg), "sector_error_deg": tuple(sector_err)},
    )
