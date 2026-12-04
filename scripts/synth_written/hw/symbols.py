"""Characters handwriting fonts usually lack, drawn as jittered cubic Bezier strokes.

Coordinates are in x-height units: the lowercase x-height is 1.0, the baseline is 0,
y points up, and x starts at the glyph origin. Every primitive is a list of strokes; a
stroke is a chain of cubic Bezier control points (3n + 1 of them). The ink model (pen
width, pressure, blobs, skips) is applied later by the renderer, exactly as it is for
font glyphs.
"""

from __future__ import annotations

import math
import string
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable

Point = tuple[float, float]
Stroke = tuple[Point, ...]  # 3n + 1 cubic Bezier control points

JITTER_XH = 0.03  # control-point wobble (x-height units) for a writer of sigma 1.0
_SAMPLES_PER_SEGMENT = 9


@dataclass(frozen=True)
class PrimitiveSpec:
    advance: float
    strokes: tuple[Stroke, ...]


# ---------------------------------------------------------------- Bezier helpers


def _line(p0: Point, p1: Point) -> Stroke:
    """A straight cubic from p0 to p1."""
    a = (p0[0] + (p1[0] - p0[0]) / 3, p0[1] + (p1[1] - p0[1]) / 3)
    b = (p0[0] + 2 * (p1[0] - p0[0]) / 3, p0[1] + 2 * (p1[1] - p0[1]) / 3)
    return (p0, a, b, p1)


def _chain(*parts: Stroke) -> Stroke:
    """Join cubic chains end to start into one stroke."""
    out: list[Point] = list(parts[0])
    for part in parts[1:]:
        out.extend(part[1:])
    return tuple(out)


def _poly(*pts: Point) -> Stroke:
    return _chain(*(_line(a, b) for a, b in pairwise(pts)))


def _arc(cx: float, cy: float, rx: float, ry: float, t0: float, t1: float, n: int = 4) -> Stroke:
    """Elliptical arc from angle t0 to t1 (degrees, counter-clockwise) as n cubics."""
    a0, a1 = math.radians(t0), math.radians(t1)
    step = (a1 - a0) / n
    k = 4.0 / 3.0 * math.tan(step / 4.0)
    pts: list[Point] = []
    for i in range(n):
        s, e = a0 + i * step, a0 + (i + 1) * step
        p0 = (cx + rx * math.cos(s), cy + ry * math.sin(s))
        p3 = (cx + rx * math.cos(e), cy + ry * math.sin(e))
        c1 = (p0[0] - k * rx * math.sin(s), p0[1] + k * ry * math.cos(s))
        c2 = (p3[0] + k * rx * math.sin(e), p3[1] - k * ry * math.cos(e))
        pts.extend([p0, c1, c2, p3] if i == 0 else [c1, c2, p3])
    return tuple(pts)


def _curve(*pts: Point) -> Stroke:
    if (len(pts) - 1) % 3:
        raise ValueError("a cubic chain needs 3n + 1 points")
    return tuple(pts)


def _flip_x(stroke: Stroke, width: float) -> Stroke:
    return tuple((width - x, y) for x, y in stroke)


def _xform(stroke: Stroke, sx: float, sy: float, dx: float, dy: float) -> Stroke:
    return tuple((x * sx + dx, y * sy + dy) for x, y in stroke)


# ---------------------------------------------------------------- digit skeletons (box 0.6 x 1.0)

_DIGITS: dict[str, tuple[Stroke, ...]] = {
    "0": (_arc(0.3, 0.5, 0.27, 0.5, 80, 80 + 380),),
    "1": (
        _curve(
            (0.1, 0.76),
            (0.2, 0.84),
            (0.28, 0.94),
            (0.32, 1.0),
            (0.32, 0.7),
            (0.31, 0.3),
            (0.3, 0.0),
        ),
    ),
    "2": (
        _curve(
            (0.04, 0.76),
            (0.1, 1.02),
            (0.55, 1.06),
            (0.52, 0.66),
            (0.5, 0.42),
            (0.2, 0.2),
            (0.03, 0.0),
            (0.2, 0.0),
            (0.4, 0.01),
            (0.6, 0.0),
        ),
    ),
    "3": (
        _curve(
            (0.04, 0.86),
            (0.18, 1.06),
            (0.56, 1.04),
            (0.5, 0.75),
            (0.47, 0.58),
            (0.3, 0.53),
            (0.2, 0.53),
            (0.42, 0.53),
            (0.64, 0.4),
            (0.55, 0.2),
            (0.5, -0.03),
            (0.15, -0.06),
            (0.02, 0.15),
        ),
    ),
    "4": (
        _poly((0.46, 1.0), (0.03, 0.3), (0.62, 0.3)),
        _line((0.46, 0.78), (0.45, 0.0)),
    ),
    "5": (
        _chain(
            _line((0.53, 1.0), (0.13, 0.99)),
            _line((0.13, 0.99), (0.1, 0.56)),
            _curve(
                (0.1, 0.56),
                (0.3, 0.72),
                (0.62, 0.6),
                (0.58, 0.3),
                (0.55, -0.02),
                (0.2, -0.04),
                (0.02, 0.12),
            ),
        ),
    ),
    "6": (
        _chain(
            _curve((0.5, 0.96), (0.28, 0.9), (0.05, 0.62), (0.05, 0.3)),
            _curve(
                (0.05, 0.3),
                (0.04, -0.06),
                (0.56, -0.06),
                (0.56, 0.27),
                (0.56, 0.56),
                (0.1, 0.6),
                (0.06, 0.3),
            ),
        ),
    ),
    "7": (
        _chain(
            _line((0.02, 0.98), (0.58, 0.99)),
            _curve((0.58, 0.99), (0.46, 0.7), (0.3, 0.3), (0.2, 0.0)),
        ),
    ),
    "8": (
        _arc(0.3, 0.76, 0.22, 0.24, 90, 90 + 370),
        _arc(0.3, 0.27, 0.27, 0.27, 90, 90 - 372),
    ),
    "9": (
        _chain(
            _arc(0.3, 0.72, 0.26, 0.27, 20, 20 + 370),
            _curve((0.56, 0.72), (0.57, 0.4), (0.4, 0.1), (0.2, 0.0)),
        ),
    ),
}

_SUPERSCRIPTS = {
    "\u2070": "0",
    "\u00b9": "1",
    "\u00b2": "2",
    "\u00b3": "3",
    "\u2074": "4",
    "\u2075": "5",
    "\u2076": "6",
    "\u2077": "7",
    "\u2078": "8",
    "\u2079": "9",
}
_SUP_SCALE = 0.62
_SUP_BASE = 0.95


def _superscript(digit: str) -> PrimitiveSpec:
    strokes = tuple(_xform(s, _SUP_SCALE, _SUP_SCALE, 0.04, _SUP_BASE) for s in _DIGITS[digit])
    return PrimitiveSpec(0.5, strokes)


# ---------------------------------------------------------------- the registry

_DELTA = PrimitiveSpec(1.05, (_poly((0.08, 0.0), (0.52, 1.45), (0.97, 0.0), (0.05, 0.02)),))

PRIMITIVES: dict[str, PrimitiveSpec] = {
    "\u2212": PrimitiveSpec(1.0, (_curve((0.08, 0.5), (0.35, 0.52), (0.65, 0.49), (0.92, 0.5)),)),
    "\u00d7": PrimitiveSpec(
        1.0,
        (
            _curve((0.14, 0.84), (0.35, 0.62), (0.62, 0.38), (0.86, 0.16)),
            _curve((0.86, 0.84), (0.64, 0.62), (0.38, 0.4), (0.14, 0.18)),
        ),
    ),
    "\u00f7": PrimitiveSpec(
        1.0,
        (
            _curve((0.1, 0.5), (0.35, 0.52), (0.65, 0.49), (0.9, 0.5)),
            _line((0.5, 0.9), (0.51, 0.86)),
            _line((0.5, 0.14), (0.51, 0.1)),
        ),
    ),
    "\u2206": _DELTA,
    "\u0394": _DELTA,
    "\u03a9": PrimitiveSpec(
        1.1,
        (
            _line((0.02, 0.07), (0.36, 0.06)),
            _arc(0.55, 0.72, 0.42, 0.72, -120, 300, 5),
            _line((0.74, 0.06), (1.08, 0.07)),
        ),
    ),
    "\u03bc": PrimitiveSpec(
        0.95,
        (
            _curve((0.14, 0.95), (0.12, 0.4), (0.1, -0.2), (0.1, -0.5)),
            _curve(
                (0.14, 0.9),
                (0.12, 0.45),
                (0.2, 0.0),
                (0.4, 0.02),
                (0.55, 0.04),
                (0.65, 0.3),
                (0.66, 0.9),
                (0.66, 0.5),
                (0.68, 0.15),
                (0.74, 0.08),
            ),
        ),
    ),
    "\u00b0": PrimitiveSpec(0.45, (_arc(0.22, 1.28, 0.18, 0.19, 90, 90 + 375),)),
    "\u207b": PrimitiveSpec(
        0.42, (_curve((0.04, 1.25), (0.14, 1.26), (0.24, 1.24), (0.36, 1.25)),)
    ),
    "\u221a": PrimitiveSpec(
        0.72,
        (
            _chain(
                _line((0.0, 0.55), (0.14, 0.64)),
                _line((0.14, 0.64), (0.34, -0.04)),
                _line((0.34, -0.04), (0.72, 1.42)),
                _curve((0.72, 1.42), (1.4, 1.43), (2.0, 1.41), (2.7, 1.42)),
            ),
        ),
    ),
    "\u03c0": PrimitiveSpec(
        1.0,
        (
            _curve((0.04, 0.96), (0.35, 1.0), (0.7, 0.97), (0.96, 0.95)),
            _curve((0.32, 0.97), (0.3, 0.65), (0.28, 0.3), (0.27, 0.0)),
            _curve(
                (0.7, 0.97),
                (0.7, 0.6),
                (0.7, 0.3),
                (0.72, 0.1),
                (0.74, -0.03),
                (0.88, -0.02),
                (0.94, 0.08),
            ),
        ),
    ),
    "\u2264": PrimitiveSpec(
        1.0,
        (
            _poly((0.88, 0.97), (0.12, 0.68), (0.88, 0.39)),
            _curve((0.12, 0.1), (0.4, 0.11), (0.65, 0.09), (0.88, 0.1)),
        ),
    ),
    "\u2265": PrimitiveSpec(
        1.0,
        (
            _poly((0.12, 0.97), (0.88, 0.68), (0.12, 0.39)),
            _curve((0.12, 0.1), (0.4, 0.11), (0.65, 0.09), (0.88, 0.1)),
        ),
    ),
    "\u2248": PrimitiveSpec(
        1.0,
        (
            _curve(
                (0.08, 0.72),
                (0.25, 0.96),
                (0.4, 0.97),
                (0.5, 0.76),
                (0.6, 0.57),
                (0.75, 0.56),
                (0.92, 0.8),
            ),
            _curve(
                (0.08, 0.34),
                (0.25, 0.58),
                (0.4, 0.59),
                (0.5, 0.38),
                (0.6, 0.19),
                (0.75, 0.18),
                (0.92, 0.42),
            ),
        ),
    ),
    "\u2192": PrimitiveSpec(
        1.5,
        (
            _curve((0.0, 0.5), (0.45, 0.52), (0.95, 0.49), (1.4, 0.5)),
            _poly((1.05, 0.8), (1.42, 0.5), (1.05, 0.2)),
        ),
    ),
    "\u00bd": PrimitiveSpec(
        1.4,
        (
            *(_xform(s, 0.75, 0.75, 0.0, 0.76) for s in _DIGITS["1"]),
            _line((0.42, 0.0), (0.92, 1.5)),
            *(_xform(s, 0.75, 0.75, 0.8, -0.03) for s in _DIGITS["2"]),
        ),
    ),
    "%": PrimitiveSpec(
        1.05,
        (
            _arc(0.22, 1.15, 0.19, 0.2, 90, 90 + 375),
            _curve((0.84, 1.44), (0.66, 0.96), (0.36, 0.44), (0.18, -0.02)),
            _arc(0.8, 0.27, 0.19, 0.2, 90, 90 + 375),
        ),
    ),
    "\u2015": PrimitiveSpec(0.9, (_curve((-0.05, 0.5), (0.25, 0.52), (0.6, 0.49), (0.95, 0.5)),)),
}
for _sup, _digit in _SUPERSCRIPTS.items():
    PRIMITIVES.setdefault(_sup, _superscript(_digit))


def has_primitive(ch: str) -> bool:
    return ch in PRIMITIVES


def use_primitive(ch: str, font_has_glyph: bool) -> bool:
    """Whether to draw ``ch`` as a stroke primitive rather than from the font.

    Symbols outside ASCII are always drawn as primitives, so they look alike in every
    persona's hand. An ASCII primitive (percent) only fills a gap in a font that lacks it.
    """
    return ch in PRIMITIVES and (ord(ch) > 127 or not font_has_glyph)


def _flatten(ctrl: np.ndarray) -> np.ndarray:
    segs = (len(ctrl) - 1) // 3
    t = np.linspace(0.0, 1.0, _SAMPLES_PER_SEGMENT, endpoint=False)[:, None]
    parts = []
    for i in range(segs):
        p0, p1, p2, p3 = ctrl[3 * i : 3 * i + 4]
        parts.append(
            (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t**2 * p2 + t**3 * p3
        )
    parts.append(ctrl[-1][None, :])
    return np.concatenate(parts, axis=0)


def draw_primitive(
    ch: str, rng: np.random.Generator, sigma: float = 1.0
) -> tuple[float, tuple[np.ndarray, ...]]:
    """Jittered strokes for ``ch``: ``(advance, polylines)`` in x-height units.

    ``sigma`` scales the control-point wobble (0 gives the exact skeleton). The number of
    random draws does not depend on ``sigma``, so a neater writer does not shift the stream.
    """
    spec = PRIMITIVES.get(ch)
    if spec is None:
        raise KeyError(f"no stroke primitive for {ch!r}")
    out: list[np.ndarray] = []
    for stroke in spec.strokes:
        ctrl = np.asarray(stroke, dtype=np.float64)
        ctrl = ctrl + rng.normal(0.0, 1.0, ctrl.shape) * (JITTER_XH * sigma)
        out.append(_flatten(ctrl))
    return spec.advance, tuple(out)


# ---------------------------------------------------------------- text normalisation + coverage

_ALIASES = {
    "\u00b5": "\u03bc",  # micro sign -> Greek mu
    "\u2126": "\u03a9",  # ohm sign -> Greek Omega
    "\u2010": "-",
    "\u2011": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u00a0": " ",
    "\u2044": "/",
    "\u2215": "/",
}
_TRANSLATION = str.maketrans(_ALIASES)


def normalise_text(text: str) -> str:
    """Map typographic variants (curly quotes, en dash, micro sign...) to drawable characters."""
    return text.translate(_TRANSLATION)


_BASE = frozenset(string.ascii_letters + string.digits + "+-=/().,%")
_SHARED_SYMBOLS = frozenset(
    "\u2212\u00d7\u00f7\u2206\u0394\u03a9\u03bc\u00b0\u00b2\u00b3\u207b\u00b9"
    "\u221a\u03c0\u2264\u2265\u2248\u2192\u00bd\u2015"
)
_SUBJECT_EXTRAS = {
    "physics": frozenset(":;'"),
    "maths": frozenset("<>:;'"),
}


def required_charset(subject: str) -> frozenset[str]:
    """Characters a script of ``subject`` ('physics' or 'maths') may need drawn."""
    try:
        extras = _SUBJECT_EXTRAS[subject]
    except KeyError:
        raise ValueError(
            f"unknown subject {subject!r}; expected one of {sorted(_SUBJECT_EXTRAS)}"
        ) from None
    return _BASE | _SHARED_SYMBOLS | extras


def coverage_gaps(subject: str, has_glyph: Callable[[str], bool]) -> frozenset[str]:
    """Required characters with neither a stroke primitive nor a glyph per ``has_glyph``."""
    return frozenset(
        c for c in required_charset(subject) if c not in PRIMITIVES and not has_glyph(c)
    )
