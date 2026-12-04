"""Line diagrams drawn by a candidate: normals, rays, radial lines and arrows (plan section 6).

Every drawing function has a ``correct`` variant that meets its criterion and named error
variants that break exactly one. Each returns the centrelines it drew and the criterion
measurements taken from them, so the truth is computed from geometry the renderer chose,
never from pixels. A ``correct`` variant is re-drawn (from a derived seed) until the drawn
geometry, with its pen jitter, really meets the criterion, so correctness holds by
measurement and not by intent.

Angles are mathematical (counter-clockwise, 0 along +x) while page coordinates point down.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import numpy as np

from scripts.synth_written.hw import pen

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from PIL import Image

    from scripts.synth_written.hw.persona import WriterPersona

Point = tuple[float, float]
MM = pen.MM

NORMAL_TOLERANCE_DEG = 2.0
RAY_HIT_MM = 1.5
RAY_MISS_MM = 3.0
RADIAL_TOLERANCE_DEG = 3.0
RADIAL_UNEVEN_MIN_DEG = 10.0
_ARROW_WING_PT, _ARROW_WING_DEG = 8.0, 25.0
_ATTEMPTS = 60


@dataclass(frozen=True)
class Ctx:
    """The page canvas, its resolution, the writer's pen and the base seed of the drawing."""

    canvas: Image.Image
    dpi: int
    persona: WriterPersona
    seed: int


@dataclass(frozen=True)
class Shape:
    """One stroke as drawn. ``tip`` is the arrow apex for an ``arrow_head``."""

    kind: str  # "line" | "arrow_head" | "cross_arm" | "triangle"
    points: tuple[Point, ...]
    tip: Point | None = None
    width_mm: float = 0.0


@dataclass(frozen=True)
class Drawn:
    """The strokes drawn, scalar criterion ``measures`` and per-item ``series`` of them."""

    shapes: tuple[Shape, ...]
    measures: dict[str, float]
    series: dict[str, tuple[float, ...]] = field(default_factory=dict)


def _rng(seed: int, purpose: int) -> np.random.Generator:
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([seed, purpose])))


def _derive(seed: int, key: int, attempt: int) -> int:
    return int(np.random.SeedSequence([seed, key, attempt]).generate_state(1)[0])


def stroke_set(
    ctx: Ctx,
    key: int,
    paths: Sequence[Sequence[Point]],
    kind: str = "line",
    *,
    accept: Callable[[list[np.ndarray]], bool] | None = None,
    pens: Sequence[WriterPersona] | None = None,
    ruled: bool = True,
) -> list[Shape]:
    """Draw strokes together, re-seeding until ``accept`` holds for the geometry drawn.

    ``accept`` sees the centrelines the strokes will have (previewed without inking), so a
    stroke set is only inked once it meets its criterion. ``pens`` overrides the persona per
    stroke (a pencil triangle on a pen graph). ``ruled=False`` draws each as a freehand curve
    through its points.
    """
    preview = pen.ruled_path if ruled else pen.freehand_path
    for attempt in range(_ATTEMPTS):
        seeds = [_derive(ctx.seed, key, attempt * 8 + j) for j in range(len(paths))]
        if accept is not None and not accept(
            [preview(p, sd) for p, sd in zip(paths, seeds, strict=True)]
        ):
            continue
        shapes = []
        for j, (points, sd) in enumerate(zip(paths, seeds, strict=True)):
            persona = pens[j] if pens else ctx.persona
            drawn = pen.pen_path(ctx.canvas, ctx.dpi, points, persona, sd, ruled=ruled)
            shapes.append(Shape(kind, drawn.points_pt, width_mm=drawn.width_mm))
        return shapes
    raise RuntimeError(f"no drawing met its criterion in {_ATTEMPTS} attempts")


def _stroke(
    ctx: Ctx,
    key: int,
    points: Sequence[Point],
    kind: str = "line",
    *,
    accept: Callable[[np.ndarray], bool] | None = None,
) -> Shape:
    """One ruled stroke, re-seeded until ``accept`` holds for the geometry it will have."""
    joint = None if accept is None else (lambda paths: accept(paths[0]))
    return stroke_set(ctx, key, [points], kind, accept=joint)[0]


def _unit(angle_deg: float) -> np.ndarray:
    a = math.radians(angle_deg)
    return np.array([math.cos(a), -math.sin(a)])  # page y points down


def _angle(p0: Sequence[float], p1: Sequence[float]) -> float:
    return math.degrees(math.atan2(-(p1[1] - p0[1]), p1[0] - p0[0]))


def _between_lines(a_deg: float, b_deg: float) -> float:
    """Angle between two undirected lines, 0 to 90."""
    d = abs(a_deg - b_deg) % 180.0
    return min(d, 180.0 - d)


def _distance_to_segment(p: Point, a: Sequence[float], b: Sequence[float]) -> float:
    pa, ab = np.subtract(p, a), np.subtract(b, a)
    length2 = float(ab @ ab)
    t = 0.0 if length2 == 0 else min(1.0, max(0.0, float(pa @ ab) / length2))
    return float(np.hypot(*(pa - t * ab)))


def draw_normal(
    ctx: Ctx,
    at: Point,
    surface_deg: float,
    *,
    length_pt: float = 90.0,
    variant: Literal["correct", "angle"],
) -> Drawn:
    """A normal to a surface of direction ``surface_deg``, from the marked point ``at``.

    ``angle``: the error variant, drawn about 15 degrees off perpendicular.
    """
    if variant not in ("correct", "angle"):
        raise ValueError(f"variant must be 'correct' or 'angle', got {variant!r}")
    rng = _rng(ctx.seed, 1)
    off = (
        rng.uniform(-0.7, 0.7)
        if variant == "correct"
        else rng.choice([-1, 1]) * (15.0 + rng.uniform(-0.8, 0.8))
    )
    end = np.asarray(at) + length_pt * _unit(surface_deg + 90.0 + off)

    def folded(path: np.ndarray) -> float:
        return _between_lines(_angle(path[0], path[-1]), surface_deg)

    low, high = (90.0 - NORMAL_TOLERANCE_DEG, 90.0) if variant == "correct" else (72.0, 78.0)
    shape = _stroke(
        ctx, 1, [at, (float(end[0]), float(end[1]))], accept=lambda p: low <= folded(p) <= high
    )
    first, last = shape.points[0], shape.points[-1]
    measures = {
        "angle_to_surface_deg": _between_lines(_angle(first, last), surface_deg),
        "start_offset_mm": math.hypot(first[0] - at[0], first[1] - at[1]) / MM,
    }
    return Drawn((shape,), measures)


def _chevron(tail: Point, tip: Point) -> list[Point]:
    """Two wings meeting at ``tip``, for a stroke travelling from ``tail`` to ``tip``."""
    back = np.subtract(tail, tip)
    back = back / np.hypot(*back)
    wings = []
    for sign in (-1, 1):
        a = math.radians(sign * _ARROW_WING_DEG)
        rot = np.array([back[0] * math.cos(a) - back[1] * math.sin(a),
                        back[0] * math.sin(a) + back[1] * math.cos(a)])  # fmt: skip
        wings.append(np.asarray(tip) + _ARROW_WING_PT * rot)
    return [(float(wings[0][0]), float(wings[0][1])), tip, (float(wings[1][0]), float(wings[1][1]))]


def _arrow_head(ctx: Ctx, key: int, shaft: Shape) -> Shape:
    tail, tip = shaft.points[0], shaft.points[-1]
    chevron = _chevron(tail, tip)
    head = _stroke(ctx, key, chevron, "arrow_head")
    nearest = min(head.points, key=lambda p: math.hypot(p[0] - tip[0], p[1] - tip[1]))
    return Shape("arrow_head", head.points, nearest)


def draw_ray(
    ctx: Ctx,
    start: Point,
    target: Point,
    *,
    variant: Literal["correct", "misses"],
    arrow: bool = False,
) -> Drawn:
    """A ray from ``start`` that ends on ``target`` (``correct``) or misses it by 4 mm or more."""
    if variant not in ("correct", "misses"):
        raise ValueError(f"variant must be 'correct' or 'misses', got {variant!r}")
    rng = _rng(ctx.seed, 2)
    direction = np.subtract(target, start)
    direction = direction / np.hypot(*direction)
    perp = np.array([-direction[1], direction[0]])
    if variant == "correct":
        a, r = rng.uniform(0.0, 2.0 * math.pi), 0.7 * MM * math.sqrt(rng.uniform())
        aim = np.asarray(target) + r * np.array([math.cos(a), math.sin(a)])
    else:
        aim = np.asarray(target) + rng.choice([-1, 1]) * rng.uniform(4.0, 7.0) * MM * perp

    def miss(path: np.ndarray) -> float:
        return _distance_to_segment(target, path[0], path[-1]) / MM

    ok = (
        (lambda p: miss(p) <= RAY_HIT_MM)
        if variant == "correct"
        else (lambda p: miss(p) >= RAY_MISS_MM)
    )
    shaft = _stroke(ctx, 2, [start, (float(aim[0]), float(aim[1]))], accept=ok)
    shapes = [shaft]
    if arrow:
        shapes.append(_arrow_head(ctx, 3, shaft))
    return Drawn(tuple(shapes), {"miss_mm": miss(np.asarray(shaft.points))})


def _gap_error(angles: list[float]) -> float:
    ordered = sorted(a % 360.0 for a in angles)
    gaps = [b - a for a, b in itertools.pairwise(ordered)]
    gaps.append(ordered[0] + 360.0 - ordered[-1])
    return max(abs(g - 360.0 / len(angles)) for g in gaps)


def draw_radial_lines(
    ctx: Ctx,
    centre: Point,
    n: int,
    *,
    inner_pt: float = 16.0,
    outer_pt: float = 70.0,
    variant: Literal["correct", "missing", "uneven"],
    arrows: Literal["inward", "outward"] | None = None,
) -> Drawn:
    """``n`` radial lines about ``centre``, evenly spaced (``correct``).

    ``missing`` draws one line fewer; ``uneven`` shifts one line 12 to 16 degrees. With
    ``arrows`` every line is an arrow pointing in or out.
    """
    if variant not in ("correct", "missing", "uneven"):
        raise ValueError(f"variant must be 'correct', 'missing' or 'uneven', got {variant!r}")
    if n < 3:
        raise ValueError("a radial set needs at least three lines")
    rng = _rng(ctx.seed, 4)
    base = float(rng.uniform(0.0, 360.0 / n))
    angles = [base + i * 360.0 / n + float(rng.uniform(-1.0, 1.0)) for i in range(n)]
    if variant == "missing":
        angles.pop(int(rng.integers(n)))
    elif variant == "uneven":
        angles[int(rng.integers(n))] += float(rng.choice([-1, 1]) * rng.uniform(12.0, 16.0))
    c = np.asarray(centre)
    shapes: list[Shape] = []
    drawn_angles: list[float] = []
    for i, a in enumerate(angles):
        inner, outer = c + inner_pt * _unit(a), c + outer_pt * _unit(a)
        ends = (outer, inner) if arrows == "inward" else (inner, outer)
        line = _stroke(ctx, 10 + 2 * i, [(float(p[0]), float(p[1])) for p in ends])
        shapes.append(line)
        mid = np.mean(np.asarray(line.points), axis=0)
        drawn_angles.append(_angle(centre, (float(mid[0]), float(mid[1]))))
        if arrows:
            shapes.append(_arrow_head(ctx, 11 + 2 * i, line))
    measures = {"count": float(len(angles)), "max_gap_error_deg": _gap_error(drawn_angles)}
    if arrows:
        heads = [s for s in shapes if s.kind == "arrow_head"]
        shafts = [s for s in shapes if s.kind == "line"]
        inward = 0
        for head, shaft in zip(heads, shafts, strict=True):
            tip = head.tip or head.points[0]
            tail = max((shaft.points[0], shaft.points[-1]), key=lambda p, t=tip: math.dist(p, t))
            inward += math.dist(tip, centre) < math.dist(tail, centre)
        measures["inward_fraction"] = inward / len(heads)
    return Drawn(tuple(shapes), measures)
