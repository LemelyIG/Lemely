"""Pen paths for diagrams, graphs and tables (plan section 6).

``pen_path`` is the one drawing primitive. A *ruled* line is straight, its two ends jittered
by up to 0.3 mm and its wobble 0.05 mm or less. A *freehand* line passes through the given
points with a smooth wobble whose peak is 0.2 to 0.6 mm, and is wider the slower it was drawn.
The returned centreline is the geometry the renderer actually chose: every drawing criterion
is measured from it, never from pixels afterwards.

Coordinates are PDF points with the origin at the page's top-left, as in ``render``.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from scripts.synth_written.hw import ink, render

if TYPE_CHECKING:
    from collections.abc import Sequence

    from PIL import Image

    from scripts.synth_written.hw.persona import WriterPersona

MM = 72.0 / 25.4  # points per millimetre
Point = tuple[float, float]

RULED_END_JITTER_MM = 0.3
RULED_WOBBLE_MM = 0.05
FREEHAND_WOBBLE_MM = (0.2, 0.6)
BASE_WIDTH_MM = 0.35
SPEED_RANGE = (0.5, 1.0)
_SAMPLE_MM = 0.5  # spacing of the drawn centreline
_NOISE_CELL_MM = 12.0  # wobble varies on this scale
_S_GEOMETRY, _S_WOBBLE, _S_SPEED, _S_INK = 10, 11, 12, 13


@dataclass(frozen=True)
class PenResult:
    """The centreline drawn, the ink's box (``bbox_pt`` is zero-size if nothing inked)."""

    points_pt: tuple[Point, ...]
    bbox_pt: tuple[float, float, float, float]
    width_mm: float
    clipped: bool


def _rng(seed: int, purpose: int, index: int = 0) -> np.random.Generator:
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([seed, purpose, index])))


def _smooth(n: int, length_pt: float, rng: np.random.Generator) -> np.ndarray:
    """Value noise over ``n`` samples, smoothstep-interpolated, peak magnitude exactly 1."""
    cells = max(2, round(length_pt / (_NOISE_CELL_MM * MM)) + 1)
    knots = rng.normal(0.0, 1.0, cells)
    t = np.linspace(0.0, cells - 1.0, n)
    i = np.minimum(t.astype(int), cells - 2)
    f = t - i
    f = f * f * (3.0 - 2.0 * f)
    noise = knots[i] * (1.0 - f) + knots[i + 1] * f
    peak = float(np.abs(noise).max())
    return noise / peak if peak > 0 else noise


def _samples(length_pt: float) -> int:
    return max(8, math.ceil(length_pt / (_SAMPLE_MM * MM)) + 1)


def _normals(path: np.ndarray) -> np.ndarray:
    tangent = np.gradient(path, axis=0)
    norm = np.hypot(tangent[:, 0], tangent[:, 1])
    norm[norm == 0] = 1.0
    return np.stack([tangent[:, 1] / norm, -tangent[:, 0] / norm], axis=1)


def _wobbled(path: np.ndarray, peak_pt: float, rng: np.random.Generator) -> np.ndarray:
    """``path`` offset along its normals; zero at both ends, peak magnitude ``peak_pt``."""
    n = len(path)
    length = float(np.hypot(*np.diff(path, axis=0).T).sum())
    offsets = _smooth(n, length, rng) * np.sin(np.pi * np.linspace(0.0, 1.0, n))
    top = float(np.abs(offsets).max())
    if top > 0:
        offsets *= peak_pt / top
    return path + offsets[:, None] * _normals(path)


def _check(points: Sequence[Point]) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape != (len(points), 2) or len(points) < 2:
        raise ValueError("a path needs at least two points")
    return pts


def ruled_path(points_pt: Sequence[Point], seed: int) -> np.ndarray:
    """A ruled polyline: straight segments, jittered ends, wobble of 0.05 mm or less."""
    pts = _check(points_pt)
    rng = _rng(seed, _S_GEOMETRY)
    for end in (0, -1):  # the two free ends only: interior corners are where lines meet
        angle, radius = (
            rng.uniform(0.0, 2.0 * math.pi),
            RULED_END_JITTER_MM * MM * math.sqrt(rng.uniform()),
        )
        pts[end] += radius * np.array([math.cos(angle), math.sin(angle)])
    wobble = _rng(seed, _S_WOBBLE)
    parts: list[np.ndarray] = []
    for k, (a, b) in enumerate(itertools.pairwise(pts)):
        n = _samples(float(np.hypot(*(b - a))))
        seg = a + np.linspace(0.0, 1.0, n)[:, None] * (b - a)
        seg = _wobbled(seg, RULED_WOBBLE_MM * MM * wobble.uniform(0.4, 1.0), wobble)
        parts.append(seg if k == 0 else seg[1:])
    return np.concatenate(parts)


def _spline(pts: np.ndarray) -> np.ndarray:
    """Catmull-Rom curve through ``pts`` (a straight line for two points), sampled evenly."""
    if len(pts) == 2:
        n = _samples(float(np.hypot(*(pts[1] - pts[0]))))
        return pts[0] + np.linspace(0.0, 1.0, n)[:, None] * (pts[1] - pts[0])
    ext = np.vstack([2 * pts[0] - pts[1], pts, 2 * pts[-1] - pts[-2]])
    dense: list[np.ndarray] = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        steps = _samples(float(np.hypot(*(p2 - p1)))) - 1
        t = np.linspace(0.0, 1.0, steps, endpoint=False)[:, None]
        dense.append(
            0.5
            * (
                2 * p1
                + (-p0 + p2) * t
                + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t**2
                + (-p0 + 3 * p1 - 3 * p2 + p3) * t**3
            )
        )
    curve = np.vstack([*dense, pts[-1:]])
    seg = np.hypot(*np.diff(curve, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    even = np.linspace(0.0, cum[-1], _samples(float(cum[-1])))
    return np.stack([np.interp(even, cum, curve[:, 0]), np.interp(even, cum, curve[:, 1])], axis=1)


def freehand_path(points_pt: Sequence[Point], seed: int) -> np.ndarray:
    """A smooth hand-drawn curve through ``points_pt``, wobbling 0.2 to 0.6 mm at its peak."""
    pts = _check(points_pt)
    rng = _rng(seed, _S_WOBBLE)
    peak = float(rng.uniform(*FREEHAND_WOBBLE_MM)) * MM
    return _wobbled(_spline(pts), peak, rng)


def pen_path(
    canvas: Image.Image,
    dpi: int,
    points_pt: Sequence[Point],
    persona: WriterPersona,
    seed: int,
    *,
    ruled: bool,
    speed: float | None = None,
) -> PenResult:
    """Draw one stroke onto ``canvas`` in place, in ``persona``'s pen.

    ``speed`` (0.5 fast to 1.0 careful, freehand only; drawn from the seed when omitted)
    sets the width: slow strokes are wider. Deterministic in ``(arguments, seed)``.
    """
    if dpi <= 0:
        raise ValueError("dpi must be positive")
    if ruled:
        centre, speed = ruled_path(points_pt, seed), 1.0
    else:
        centre = freehand_path(points_pt, seed)
        if speed is None:
            speed = float(_rng(seed, _S_SPEED).uniform(*SPEED_RANGE))
    if not SPEED_RANGE[0] <= speed <= SPEED_RANGE[1]:
        raise ValueError(f"speed {speed} outside {SPEED_RANGE}")
    width_mm = BASE_WIDTH_MM * (1.6 - 0.6 * speed)
    k = dpi / 72.0 * render.SS  # points -> supersampled pixels
    width_px = width_mm * MM * k
    stroke = render._Stroke(centre * k, width_px, 0.0)
    start = (float(stroke.pts[0, 0]), float(stroke.pts[0, 1]), 1.0)
    box, clipped = render._ink_onto_canvas(
        canvas,
        [],
        [stroke],
        [start] if ink.PENS[persona.pen].blobs else [],
        width_px,
        persona,
        _rng(seed, _S_INK),
    )
    ppp = dpi / 72.0
    if box is None:
        x, y = float(centre[0, 0]), float(centre[0, 1])
        bbox = (x, y, x, y)
    else:
        bbox = (box[0] / ppp, box[1] / ppp, box[2] / ppp, box[3] / ppp)
    return PenResult(tuple((float(x), float(y)) for x, y in centre), bbox, width_mm, clipped)
