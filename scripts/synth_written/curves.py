"""Curves and tangents drawn on printed axes (plan section 6, 0580 and P4 graphs).

A curve is a freehand line through points of the true curve (``smooth``) or through points two
of which are pulled off it (``sag``). A tangent is a ruled line through the point of contact at
the curve's gradient, or with one error: the wrong gradient or a miss of the point. Measures come
from the centrelines drawn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import numpy as np

from scripts.synth_written import diagrams, graphs
from scripts.synth_written.diagrams import Ctx, Drawn

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from scripts.synth_written.diagrams import Shape
    from scripts.synth_written.graphs import GridMap

CurveVariant = Literal["smooth", "sag", "thick"]
TangentVariant = Literal["correct", "slope", "offset"]

CURVE_TOLERANCE_SQUARES = 0.5
SAG_MIN_SQUARES = 1.2
TOUCH_TOLERANCE_SQUARES = 0.4
TOUCH_MISS_SQUARES = 1.5
GRADIENT_TOLERANCE = 0.08
GRADIENT_BAD = 0.3
_CONTROLS = 13
_DENSE = 200
_HALF_LENGTH_SQUARES = 8.0
_THICK_OFFSET_MM = 0.55  # a thick curve is three passes this far apart, as a thick line is


def _page_curve(gm: GridMap, f: Callable[[float], float], xs: np.ndarray) -> np.ndarray:
    page = np.array([gm.to_page(float(x), f(float(x))) for x in xs])
    left, top, right, bottom = gm.bbox
    if (page[:, 0] < left).any() or (page[:, 0] > right).any():
        raise ValueError("the curve leaves the grid")
    if (page[:, 1] < top).any() or (page[:, 1] > bottom).any():
        raise ValueError("the curve leaves the grid")
    return page


def _deviation_squares(drawn: np.ndarray, true: np.ndarray, gm: GridMap) -> float:
    """Largest distance from a drawn sample to the true curve, in small squares."""
    scale = np.array([gm.pitch_x, gm.pitch_y])
    gaps = (drawn[:, None, :] - true[None, :, :]) / scale
    return float(np.sqrt((gaps**2).sum(axis=2)).min(axis=1).max())


def draw_curve(
    ctx: Ctx,
    gm: GridMap,
    f: Callable[[float], float],
    x0: float,
    x1: float,
    *,
    variant: CurveVariant,
    crosses: Sequence[Shape] | None = None,
) -> Drawn:
    """``f`` from ``x0`` to ``x1`` as one freehand stroke.

    ``smooth`` stays within half a small square of ``f``. ``sag`` pulls two neighbouring control
    points 1.7 to 2.3 squares off, so the drawn curve misses ``f`` by at least 1.2 squares.
    ``thick`` is ``smooth`` drawn over three times. With the ``crosses`` the candidate drew
    (``plot_crosses(...).shapes``) the curve is also measured against them, as a fitted line is
    (``graphs.fit_measures``).
    """
    if variant not in ("smooth", "sag", "thick"):
        raise ValueError(f"variant must be 'smooth', 'sag' or 'thick', got {variant!r}")
    true = _page_curve(gm, f, np.linspace(x0, x1, _DENSE))
    controls = _page_curve(gm, f, np.linspace(x0, x1, _CONTROLS))
    rng = diagrams._rng(ctx.seed, 11)
    if variant == "sag":
        k = int(rng.integers(2, _CONTROLS - 3))
        shift = float(rng.choice([-1, 1]) * rng.uniform(1.7, 2.3)) * gm.pitch_y
        if not gm.bbox[1] <= controls[k, 1] + shift <= gm.bbox[3]:
            shift = -shift
        controls[k : k + 2, 1] += shift

    def accept(paths: list[np.ndarray]) -> bool:
        deviation = _deviation_squares(paths[len(paths) // 2], true, gm)
        if variant == "sag":
            return deviation >= SAG_MIN_SQUARES
        return deviation <= CURVE_TOLERANCE_SQUARES

    path = [(float(x), float(y)) for x, y in controls]
    if variant == "thick":
        shift = _THICK_OFFSET_MM * diagrams.MM
        passes = [[(px, py + k * shift) for px, py in path] for k in (-1, 0, 1)]
    else:
        passes = [path]
    shapes = diagrams.stroke_set(ctx, 700, passes, "curve", accept=accept, ruled=False)
    middle = np.asarray(shapes[len(shapes) // 2].points)
    spread = 2 * _THICK_OFFSET_MM if variant == "thick" else 0.0
    measures = {
        "max_deviation_squares": _deviation_squares(middle, true, gm),
        "width_mm": spread + max(s.width_mm for s in shapes),
    }
    if crosses is not None:
        own = graphs.cross_centres(crosses)
        measures.update(graphs.fit_measures(gm, [middle], own, straight=False))
    return Drawn(tuple(shapes), measures)


def draw_tangent(
    ctx: Ctx,
    gm: GridMap,
    f: Callable[[float], float],
    dfdx: Callable[[float], float],
    x: float,
    *,
    variant: TangentVariant,
) -> Drawn:
    """A ruled tangent to ``f`` at ``x``, eight squares either side of the point of contact.

    ``correct``: touches ``f`` there (within 0.4 squares) at the gradient (within 8%).
    ``slope``: gradient 30% to 60% off. ``offset``: right gradient, line 2 to 2.6 squares away.
    """
    if variant not in ("correct", "slope", "offset"):
        raise ValueError(f"variant must be 'correct', 'slope' or 'offset', got {variant!r}")
    gradient = dfdx(x)
    if abs(gradient) < 1e-9:
        raise ValueError("a tangent needs a nonzero gradient")
    rng = diagrams._rng(ctx.seed, 12)
    drawn_gradient = gradient * (1.0 + float(rng.uniform(-0.03, 0.03)))
    if variant == "slope":
        drawn_gradient = gradient * float(
            rng.choice([rng.uniform(0.5, 0.65), rng.uniform(1.4, 1.6)])
        )
    contact = np.asarray(gm.to_page(x, f(x)))
    direction = np.array([gm.x_a, gm.y_a * drawn_gradient])
    direction /= np.hypot(*direction)
    if variant == "offset":
        normal = np.array([-direction[1], direction[0]])
        contact = contact + float(rng.choice([-1, 1]) * rng.uniform(2.0, 2.6)) * gm.pitch_x * normal
    reach = _HALF_LENGTH_SQUARES * gm.pitch_x
    ends = [contact - reach * direction, contact + reach * direction]
    origin = np.asarray(gm.to_page(x, f(x)))

    def measure(path: np.ndarray) -> tuple[float, float]:
        a, d = path[0], path[-1] - path[0]
        touch = abs(d[0] * (origin[1] - a[1]) - d[1] * (origin[0] - a[0])) / float(np.hypot(*d))
        slope = (d[1] / gm.y_a) / (d[0] / gm.x_a)
        return touch / gm.pitch_x, slope

    def accept(paths: list[np.ndarray]) -> bool:
        touch, slope = measure(paths[0])
        error = abs(slope - gradient) / abs(gradient)
        if variant == "correct":
            return touch <= TOUCH_TOLERANCE_SQUARES and error <= GRADIENT_TOLERANCE
        if variant == "slope":
            return touch <= TOUCH_TOLERANCE_SQUARES and error >= GRADIENT_BAD
        return touch >= TOUCH_MISS_SQUARES and error <= GRADIENT_TOLERANCE

    path = [(float(p[0]), float(p[1])) for p in ends]
    (shape,) = diagrams.stroke_set(ctx, 710, [path], "tangent", accept=accept)
    touch, slope = measure(np.asarray(shape.points))
    return Drawn(
        (shape,),
        {
            "touch_offset_squares": touch,
            "gradient": slope,
            "gradient_error": abs(slope - gradient) / abs(gradient),
        },
    )
