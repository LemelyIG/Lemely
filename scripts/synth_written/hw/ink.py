"""The ink model, applied to a rasterised stroke layer at 2x supersampling.

Order, as in the plan (5.3, step 5): pressure erosion/dilation by a smooth noise field,
ink skips on about 0.5% of stroke length, blobs at stroke starts for ballpoint, then
opacity (near-solid for ballpoint, light and grainy for pencil) and per-cluster colour
jitter. Pure numpy and Pillow; every draw comes from the generator passed in.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image

if TYPE_CHECKING:
    from collections.abc import Sequence

WIDTH_RANGE = (0.7, 1.3)  # stroke-width multiplier produced by pressure
SKIP_RATE = 0.005  # fraction of stroke length lost to ink skips (ballpoint)


@dataclass(frozen=True)
class PenSpec:
    name: str
    rgb: tuple[int, int, int]
    opacity: tuple[float, float]
    grain: float  # 0 = none; pencil texture strength
    blobs: bool  # ballpoint ink blobs at stroke starts
    skip_rate: float
    jitter: float  # colour jitter amplitude per channel at sigma 1


PENS: dict[str, PenSpec] = {
    "blue": PenSpec("blue", (30, 55, 165), (0.9, 0.98), 0.0, True, SKIP_RATE, 12.0),
    "black": PenSpec("black", (28, 28, 32), (0.9, 0.98), 0.0, True, SKIP_RATE, 8.0),
    "pencil": PenSpec("pencil", (72, 72, 78), (0.55, 0.75), 0.45, False, 0.002, 6.0),
}


def smooth_noise(shape: tuple[int, int], cell: float, rng: np.random.Generator) -> np.ndarray:
    """Low-frequency noise (float32, std about 0.7) varying on a scale of ``cell`` pixels."""
    h, w = shape
    gh = max(2, round(h / cell) + 1)
    gw = max(2, round(w / cell) + 1)
    grid = rng.normal(0.0, 1.0, (gh, gw)).astype(np.float32)
    img = Image.fromarray(grid, mode="F").resize((w, h), Image.Resampling.BICUBIC)
    return np.asarray(img, dtype=np.float32)


def width_field(
    shape: tuple[int, int], cell: float, rng: np.random.Generator, pressure: float
) -> np.ndarray:
    """Per-pixel stroke-width multiplier in 0.7-1.3; higher ``pressure`` presses wider."""
    mean = 0.9 + 0.4 * (pressure - 0.5)
    field = mean + 0.17 * smooth_noise(shape, cell, rng)
    return np.clip(field, *WIDTH_RANGE).astype(np.float32)


def _blur(a: np.ndarray, sigma: float) -> np.ndarray:
    """Separable Gaussian blur of a 2-D float array (edge-replicated)."""
    r = max(1, math.ceil(3.0 * sigma))
    x = np.arange(-r, r + 1, dtype=np.float32)
    k = np.exp(-(x**2) / (2.0 * sigma**2))
    k /= k.sum()
    h, w = a.shape
    padded = np.pad(a, ((0, 0), (r, r)), mode="edge")
    tmp = np.zeros_like(a, dtype=np.float32)
    for i, kv in enumerate(k):
        tmp += kv * padded[:, i : i + w]
    padded = np.pad(tmp, ((r, r), (0, 0)), mode="edge")
    out = np.zeros_like(tmp)
    for i, kv in enumerate(k):
        out += kv * padded[i : i + h, :]
    return out


def erode_dilate(alpha: np.ndarray, mult: np.ndarray, stroke_w_px: float) -> np.ndarray:
    """Grow or shrink strokes by ``mult`` (0.7-1.3) via a blurred, locally thresholded mask."""
    blurred = _blur(alpha.astype(np.float32), max(0.8, 0.35 * stroke_w_px))
    thresh = 0.5 - 0.55 * (mult - 1.0)
    soft = 0.1
    return np.clip((blurred - thresh) / (2.0 * soft) + 0.5, 0.0, 1.0).astype(np.float32)


def _smoothstep(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def ink_skips(
    alpha: np.ndarray, stroke_w_px: float, rng: np.random.Generator, rate: float = SKIP_RATE
) -> np.ndarray:
    """Cut gaps across the stroke so that about ``rate`` of its length is missing."""
    ys, xs = np.nonzero(alpha > 0.5)
    if len(ys) == 0 or stroke_w_px <= 0:
        return alpha
    radius = 1.0 * stroke_w_px  # a disc this big severs the stroke from any point on it
    stroke_len = float(alpha.sum()) / stroke_w_px
    gap_len = 1.85 * stroke_w_px  # mean length of stroke a severing disc removes
    count = int(rng.poisson(rate * stroke_len / gap_len))
    if count == 0:
        return alpha
    out = alpha.copy()
    h, w = out.shape
    pick = rng.integers(0, len(ys), size=count)
    reach = math.ceil(radius) + 1
    for i in pick:
        y, x = int(ys[i]), int(xs[i])
        y0, y1, x0, x1 = (
            max(0, y - reach),
            min(h, y + reach + 1),
            max(0, x - reach),
            min(w, x + reach + 1),
        )
        yy, xx = np.mgrid[y0:y1, x0:x1]
        d = np.hypot(yy - y, xx - x)
        keep = _smoothstep((d - 0.85 * radius) / (0.15 * radius))
        out[y0:y1, x0:x1] *= keep.astype(np.float32)
    return out


def add_blobs(
    alpha: np.ndarray, points: Sequence[tuple[float, float, float]], stroke_w_px: float
) -> np.ndarray:
    """Add small ink discs at ``(x, y, scale)`` points (a ballpoint's stroke starts)."""
    if not points:
        return alpha
    out = alpha.copy()
    h, w = out.shape
    for x, y, scale in points:
        radius = 0.6 * stroke_w_px * scale
        if radius <= 0:
            continue
        r = math.ceil(1.3 * radius) + 1
        y0, y1 = max(0, int(y) - r), min(h, int(y) + r + 1)
        x0, x1 = max(0, int(x) - r), min(w, int(x) + r + 1)
        if y0 >= y1 or x0 >= x1:
            continue
        yy, xx = np.mgrid[y0:y1, x0:x1]
        d = np.hypot(yy - y, xx - x)
        disc = 0.97 * _smoothstep((1.1 * radius - d) / (0.4 * radius))
        out[y0:y1, x0:x1] = np.maximum(out[y0:y1, x0:x1], disc.astype(np.float32))
    return out


def ink_layer(
    mask: np.ndarray,
    tone: np.ndarray,
    blob_points: Sequence[tuple[float, float, float]],
    stroke_w_px: float,
    pen: PenSpec,
    pressure: float,
    sigma: float,
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray]:
    """Turn a binary stroke mask into ``(alpha, rgb)`` layers.

    ``tone`` holds a per-stroke-cluster colour offset in [-1, 1] aligned with ``mask``.
    ``alpha`` is in [0, 1]; ``rgb`` is float32 in 0-255 per pixel.
    """
    shape = (mask.shape[0], mask.shape[1])
    cell = max(8.0, 12.0 * stroke_w_px)
    alpha = erode_dilate(mask, width_field(shape, cell, rng, pressure), stroke_w_px)
    alpha = ink_skips(alpha, stroke_w_px, rng, pen.skip_rate)
    if pen.blobs:
        alpha = add_blobs(alpha, blob_points, stroke_w_px)

    opacity = float(rng.uniform(*pen.opacity))
    density = smooth_noise(shape, cell * 1.7, rng)  # slow ink-density drift
    alpha = alpha * opacity * (1.0 - 0.05 * np.clip(density, -1.5, 1.5) * 0.5 - 0.02)
    if pen.grain > 0:
        noise = _blur(rng.random(shape).astype(np.float32), 0.7)
        noise = (noise - noise.mean()) / (noise.std() + 1e-6)
        grain = np.clip(0.5 + 0.25 * noise, 0.0, 1.0)
        alpha = alpha * (1.0 - pen.grain * grain)
    alpha = np.clip(alpha, 0.0, opacity).astype(np.float32)

    amp = pen.jitter * sigma
    weights = np.array([0.5, 0.7, 1.0], dtype=np.float32)
    drift = smooth_noise(shape, cell * 2.0, rng)[..., None] * (0.3 * amp)
    rgb = np.asarray(pen.rgb, dtype=np.float32) + tone[..., None] * (amp * weights) + drift
    return alpha, np.clip(rgb, 0.0, 255.0).astype(np.float32)
