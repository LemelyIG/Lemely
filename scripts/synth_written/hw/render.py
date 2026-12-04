"""Render handwritten text onto a page canvas.

``render_text`` is the only entry point. It asks a :class:`StrokeSource` for per-character
ink, lays it out with human irregularity (per-glyph affine, baseline drift, lognormal word
gaps, size variance), rasterises each row at 2x, runs the ink model, downsamples and
multiplies the ink onto the canvas in place.

Coordinates are PDF points with the origin at the page's top-left; pixels are
``points * dpi / 72``. ``origin_pt`` is the left end of the **first baseline**.

Every random draw comes from a ``numpy`` generator derived from ``(seed, purpose, index)``,
so output is a pure function of the arguments: no global random state, no clock.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import numpy as np
from PIL import Image, ImageDraw

from scripts.synth_written.hw import ink
from scripts.synth_written.hw.strokes import FontStrokeSource, GlyphInk, StrokeSource

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from scripts.synth_written.hw.persona import WriterPersona

SS = 2  # supersampling factor for the ink layers
DEFAULT_PITCH_XH = 3.3  # line pitch, in x-heights, when the caller gives none
EM_XH = 2.1  # an em is about this many x-heights in handwriting fonts

BBox = tuple[float, float, float, float]  # x0, y0, x1, y1 in points
StrikeKind = Literal["single", "double", "scribble"]
STRIKE_KINDS: tuple[str, ...] = ("single", "double", "scribble")

# streams: every purpose draws from its own generator, so editing one line or adding a
# strike never shifts the randomness of anything else
_S_SOURCE, _S_PARAMS, _S_INK, _S_BASELINE, _S_STRIKE, _S_STRIKE_INK = range(6)
_CURSIVE = frozenset({"Caveat", "Kalam", "Indie Flower", "Covered By Your Grace"})


@dataclass(frozen=True)
class Strike:
    """Cross out input line ``line``; the caller supplies the replacement as another line."""

    line: int
    kind: StrikeKind


@dataclass(frozen=True)
class GlyphRecord:
    char: str
    line: int
    row: int
    bbox_pt: BBox
    origin: str


@dataclass(frozen=True)
class RenderResult:
    """What was drawn.

    ``line_bboxes`` has one box per input line (all its rows, strikes included);
    ``row_bboxes`` one per drawn row, with ``row_lines`` giving each row's input line.
    ``overflow``: some row is wider than ``max_width_pt`` (an unbreakable word, or
    ``wrap=False``). ``clipped``: ink fell outside the canvas. Neither ever drops text.
    """

    line_bboxes: tuple[BBox, ...]
    row_bboxes: tuple[BBox, ...]
    row_lines: tuple[int, ...]
    glyph_count: int
    overflow: bool
    clipped: bool
    strikes: tuple[Strike, ...]
    glyphs: tuple[GlyphRecord, ...]


# ---------------------------------------------------------------------------- internals


def _rng(seed: int, purpose: int, index: int = 0) -> np.random.Generator:
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([seed, purpose, index])))


@dataclass(frozen=True)
class _GlyphParams:
    rot_deg: float
    scale: float
    shear: float
    dx: float  # x offset, x-heights
    dy: float  # baseline wobble, x-heights
    tone: float
    gap_noise: float
    join: bool
    blob: bool
    blob_scale: float
    blob_pick: float


@dataclass
class _Placed:
    ink: GlyphInk
    params: _GlyphParams
    factor: float  # word size factor
    x: float  # pen position in x-heights from the row start
    char_index: int


@dataclass
class _Row:
    line: int
    placed: list[_Placed]
    width: float  # x-heights, pen end of the last word


@dataclass
class _Fill:
    contours: list[np.ndarray]  # absolute supersampled pixels, y down
    signs: list[int]
    tone: float


@dataclass
class _Stroke:
    pts: np.ndarray
    width: float
    tone: float


_default_source: FontStrokeSource | None = None


def _source_or_default(source: StrokeSource | None) -> StrokeSource:
    global _default_source
    if source is not None:
        return source
    if _default_source is None:
        _default_source = FontStrokeSource()
    return _default_source


def _draw_params(rng: np.random.Generator, ch: str, sigma: float, p_join: float) -> _GlyphParams:
    cap = rng.uniform(0.9, 1.1)
    spread = min(sigma, 1.3)
    scale = 1.0 + rng.uniform(-0.08, 0.08) * spread
    if ch.isupper() or ch.isdigit():
        scale *= cap
    return _GlyphParams(
        rot_deg=float(np.clip(rng.normal(0.0, 1.5), -3.0, 3.0)) * sigma,
        scale=scale,
        shear=float(rng.uniform(-0.06, 0.06)) * sigma,
        dx=float(rng.uniform(-0.08, 0.08)) * EM_XH * 0.6 * sigma,
        dy=float(rng.normal(0.0, 0.035)) * sigma,
        tone=float(rng.uniform(-1.0, 1.0)),
        gap_noise=float(rng.normal(0.0, 0.03)) * sigma,
        join=bool(rng.random() < p_join),
        blob=bool(rng.random() < 0.35),
        blob_scale=float(rng.uniform(0.8, 1.4)),
        blob_pick=float(rng.random()),
    )


def _layout_line(
    glyphs: Sequence[GlyphInk],
    line: int,
    persona: WriterPersona,
    max_width_xh: float,
    wrap: bool,
    rng: np.random.Generator,
) -> list[_Row]:
    """Split a line's glyphs into words, draw their irregularities, and break into rows."""
    sigma = persona.neatness_sigma
    ls = persona.letter_spacing
    p_join = 0.1 if persona.primary_font in _CURSIVE else 0.02

    # tokens: ("space", gap_xh) or ("word", [(index, glyph, params)], factor)
    tokens: list[tuple] = []
    word: list[tuple[int, GlyphInk, _GlyphParams]] = []

    def close_word() -> None:
        if word:
            tokens.append(("word", list(word), float(rng.uniform(0.94, 1.06))))
            word.clear()

    for i, g in enumerate(glyphs):
        if g.char == " ":
            close_word()
            gap = float(np.clip(rng.lognormal(0.0, 0.28 * sigma), 0.55, 2.0))
            tokens.append(("space", max(0.5, g.advance * gap * ls)))
        else:
            word.append((i, g, _draw_params(rng, g.char, sigma, p_join)))
    close_word()

    rows: list[_Row] = []
    cur: list[_Placed] = []
    pen = 0.0
    pending = 0.0
    for token in tokens:
        if token[0] == "space":
            if cur:
                pending += token[1]
            else:
                pen += token[1]  # leading spaces indent the row
            continue
        _, items, factor = token
        advances = []
        for k, (_, g, p) in enumerate(items):
            adv = g.advance * factor * ls + p.gap_noise
            if p.join and k < len(items) - 1:
                adv -= 0.08  # a joined pair: the writer runs two letters together
            advances.append(max(0.15, adv))
        word_w = sum(advances)
        start = pen + pending
        if wrap and cur and start + word_w > max_width_xh:
            rows.append(_Row(line, cur, pen))
            cur, pen, pending, start = [], 0.0, 0.0, 0.0
        x = start
        for (idx, g, p), adv in zip(items, advances, strict=True):
            cur.append(_Placed(g, p, factor, x, idx))
            x += adv
        pen = x
        pending = 0.0
    rows.append(_Row(line, cur, pen))
    return rows


def _row_baseline(
    rng: np.random.Generator, y0: float, ox: float, sigma: float
) -> tuple[Callable[[float], float], float]:
    """Baseline y (points) as a function of x (points): low-frequency drift plus tilt."""
    s = float(np.clip(sigma, 0.55, 1.3))
    amp1, amp2 = rng.uniform(0.5, 2.0) * s, rng.uniform(0.2, 0.8) * s
    wl1, wl2 = rng.uniform(80.0, 200.0), rng.uniform(80.0, 200.0)
    ph1, ph2 = rng.uniform(0.0, 2 * math.pi, 2)
    tilt = math.radians(rng.uniform(-1.2, 1.2))

    def baseline(x: float) -> float:
        u = x - ox
        return (
            y0
            + amp1 * math.sin(2 * math.pi * u / wl1 + ph1)
            + amp2 * math.sin(2 * math.pi * u / wl2 + ph2)
            + math.tan(tilt) * u
        )

    return baseline, math.degrees(tilt)


def _xform(
    pts: np.ndarray, adv: float, p: _GlyphParams, shear: float, theta_deg: float
) -> np.ndarray:
    """Per-glyph affine in x-height units (slant, scale and rotation about the glyph centre)."""
    x = pts[:, 0] + shear * pts[:, 1]
    y = pts[:, 1]
    cx, cy = adv / 2.0, 0.5
    x, y = (x - cx) * p.scale, (y - cy) * p.scale
    th = math.radians(theta_deg)
    c, s = math.cos(th), math.sin(th)
    return np.stack([x * c - y * s + cx + p.dx, x * s + y * c + cy + p.dy], axis=1)


def _poly_area(c: np.ndarray) -> float:
    nxt = np.roll(c, -1, axis=0)
    return 0.5 * float(np.sum(c[:, 0] * nxt[:, 1] - nxt[:, 0] * c[:, 1]))


def _glyph_geometry(
    placed: _Placed,
    shear: float,
    tilt_deg: float,
    gx: float,
    gy: float,
    scale_px: float,
) -> tuple[list[_Fill], list[_Stroke], list[tuple[float, float, float]]]:
    """Transform one glyph to absolute supersampled pixels (y down) and pick its ink blob."""
    g, p, f = placed.ink, placed.params, placed.factor
    k = scale_px * f

    def to_px(pts: np.ndarray) -> np.ndarray:
        t = _xform(pts, g.advance, p, shear, p.rot_deg + tilt_deg)
        return np.stack([gx + t[:, 0] * k, gy - t[:, 1] * k], axis=1)

    fills: list[_Fill] = []
    strokes: list[_Stroke] = []
    blobs: list[tuple[float, float, float]] = []
    if g.outlines:
        areas = [_poly_area(c) for c in g.outlines]
        ref = 1 if areas[int(np.argmax(np.abs(areas)))] > 0 else -1
        signs = [1 if (a > 0) == (ref > 0) else -1 for a in areas]
        contours = [to_px(c) for c in g.outlines]
        fills.append(_Fill(contours, signs, p.tone))
        if p.blob:
            big = contours[int(np.argmax(np.abs(areas)))]
            top = big[:, 1] <= big[:, 1].min() + 0.35 * (np.ptp(big[:, 1]) + 1e-9)
            cand = big[top]
            pick = cand[min(len(cand) - 1, int(p.blob_pick * len(cand)))]
            blobs.append((float(pick[0]), float(pick[1]), p.blob_scale))
    for s in g.strokes:
        pts = to_px(s)
        strokes.append(_Stroke(pts, g.stroke_w * p.scale * k, p.tone))
    if p.blob and not g.outlines and strokes:
        s0 = strokes[min(len(strokes) - 1, int(p.blob_pick * len(strokes)))]
        blobs.append((float(s0.pts[0, 0]), float(s0.pts[0, 1]), p.blob_scale))
    return fills, strokes, blobs


def _extent(fills: list[_Fill], strokes: list[_Stroke]) -> tuple[float, float, float, float]:
    xs0, ys0, xs1, ys1 = [], [], [], []
    for fl in fills:
        for c in fl.contours:
            xs0.append(c[:, 0].min())
            xs1.append(c[:, 0].max())
            ys0.append(c[:, 1].min())
            ys1.append(c[:, 1].max())
    for s in strokes:
        h = s.width / 2.0
        xs0.append(s.pts[:, 0].min() - h)
        xs1.append(s.pts[:, 0].max() + h)
        ys0.append(s.pts[:, 1].min() - h)
        ys1.append(s.pts[:, 1].max() + h)
    return min(xs0), min(ys0), max(xs1), max(ys1)


def _stamp(
    mask: np.ndarray, tone: np.ndarray, patch: np.ndarray, x0: int, y0: int, t: float
) -> None:
    """OR ``patch`` into ``mask`` at (x0, y0), clipped to the layer, writing ``t`` into tone."""
    h, w = mask.shape
    py0, px0 = max(0, -y0), max(0, -x0)
    py1, px1 = min(patch.shape[0], h - y0), min(patch.shape[1], w - x0)
    if py0 >= py1 or px0 >= px1:
        return
    sub = patch[py0:py1, px0:px1]
    ys, xs = y0 + py0, x0 + px0
    window = (slice(ys, ys + sub.shape[0]), slice(xs, xs + sub.shape[1]))
    mask[window][sub] = 1.0
    tone[window][sub] = t


def _raster_fill(fill: _Fill, mask: np.ndarray, tone: np.ndarray, ox: int, oy: int) -> None:
    allp = np.concatenate(fill.contours)
    x0, y0 = math.floor(allp[:, 0].min()) - 1, math.floor(allp[:, 1].min()) - 1
    x1, y1 = math.ceil(allp[:, 0].max()) + 2, math.ceil(allp[:, 1].max()) + 2
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0 or w > 4000 or h > 4000:
        return
    acc = np.zeros((h, w), np.int16)
    for c, s in zip(fill.contours, fill.signs, strict=True):
        img = Image.new("L", (w, h), 0)
        ImageDraw.Draw(img).polygon([(float(x - x0), float(y - y0)) for x, y in c], fill=1)
        acc += s * np.asarray(img, dtype=np.int16)
    _stamp(mask, tone, acc != 0, x0 - ox, y0 - oy, fill.tone)


def _raster_stroke(stroke: _Stroke, mask: np.ndarray, tone: np.ndarray, ox: int, oy: int) -> None:
    pts = stroke.pts
    seg = np.hypot(*np.diff(pts, axis=0).T) if len(pts) > 1 else np.zeros(0)
    length = float(seg.sum())
    step = max(0.5, 0.3 * stroke.width)
    n = max(2, int(length / step) + 1)
    if length > 0:
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        tt = np.linspace(0.0, length, n)
        xs, ys = np.interp(tt, cum, pts[:, 0]), np.interp(tt, cum, pts[:, 1])
        frac = tt / length
    else:
        xs, ys, frac = pts[:1, 0].repeat(2), pts[:1, 1].repeat(2), np.array([0.0, 1.0])
    radius = 0.5 * stroke.width * (0.82 + 0.28 * np.sin(np.pi * frac))  # pressure along the stroke
    pad = float(radius.max()) + 2
    x0, y0 = math.floor(xs.min() - pad), math.floor(ys.min() - pad)
    x1, y1 = math.ceil(xs.max() + pad), math.ceil(ys.max() + pad)
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0 or w > 6000 or h > 4000:
        return
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    for x, y, r in zip(xs - x0, ys - y0, radius, strict=True):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=1)
    _stamp(mask, tone, np.asarray(img, dtype=bool), x0 - ox, y0 - oy, stroke.tone)


def _ink_onto_canvas(
    canvas: Image.Image,
    fills: list[_Fill],
    strokes: list[_Stroke],
    blobs: list[tuple[float, float, float]],
    w_ref: float,
    persona: WriterPersona,
    rng: np.random.Generator,
) -> tuple[tuple[int, int, int, int] | None, bool]:
    """Ink one layer onto ``canvas``; returns (changed pixel box or None, clipped)."""
    if not fills and not strokes:
        return None, False
    cw, ch = canvas.size
    ex0, ey0, ex1, ey1 = _extent(fills, strokes)
    clipped = ex0 < 0 or ey0 < 0 or ex1 > cw * SS or ey1 > ch * SS
    margin = math.ceil(4.0 * w_ref / SS) + 3
    px0, py0 = max(0, math.floor(ex0 / SS) - margin), max(0, math.floor(ey0 / SS) - margin)
    px1, py1 = min(cw, math.ceil(ex1 / SS) + margin), min(ch, math.ceil(ey1 / SS) + margin)
    if px0 >= px1 or py0 >= py1:
        return None, True
    ox, oy = px0 * SS, py0 * SS
    h2, w2 = (py1 - py0) * SS, (px1 - px0) * SS
    mask = np.zeros((h2, w2), np.float32)
    tone = np.zeros((h2, w2), np.float32)
    for fl in fills:
        _raster_fill(fl, mask, tone, ox, oy)
    for st in strokes:
        _raster_stroke(st, mask, tone, ox, oy)
    local_blobs = [(x - ox, y - oy, s) for x, y, s in blobs]
    pen = ink.PENS[persona.pen]
    alpha, rgb = ink.ink_layer(
        mask, tone, local_blobs, w_ref, pen, persona.pressure, persona.neatness_sigma, rng
    )
    h1, w1 = h2 // SS, w2 // SS
    a_d = alpha.reshape(h1, SS, w1, SS).mean(axis=(1, 3))
    prem = (alpha[..., None] * rgb).reshape(h1, SS, w1, SS, 3).mean(axis=(1, 3))
    rgb_d = prem / np.maximum(a_d[..., None], 1e-6)
    box = (px0, py0, px1, py1)
    before = np.asarray(canvas.crop(box), dtype=np.uint8)
    a3 = a_d[..., None]
    out = before.astype(np.float32) * (1.0 - a3 + a3 * rgb_d / 255.0)
    after = np.clip(np.rint(out), 0, 255).astype(np.uint8)
    changed = (after != before).any(axis=2)
    if not changed.any():
        return None, clipped
    canvas.paste(Image.fromarray(after, "RGB"), box)
    ys, xs = np.nonzero(changed)
    return (
        px0 + int(xs.min()),
        py0 + int(ys.min()),
        px0 + int(xs.max()) + 1,
        py0 + int(ys.max()) + 1,
    ), clipped


PixBox = tuple[int, int, int, int]


def _union(a: PixBox | None, b: PixBox | None) -> PixBox | None:
    if a is None or b is None:
        return a or b
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _strike_strokes(
    kind: str,
    x0: float,
    x1: float,
    baseline: Callable[[float], float],
    xh: float,
    sigma: float,
    rng: np.random.Generator,
) -> list[np.ndarray]:
    """Strike geometry in points, centred on the x-height band of one row."""
    s = float(np.clip(sigma, 0.55, 1.3))
    span = max(x1 - x0, xh)

    def wavy(xa: float, xb: float, yc: float, amp: float) -> np.ndarray:
        n = max(4, int(abs(xb - xa) / (0.5 * xh)))
        xs = np.linspace(xa, xb, n)
        ph = rng.uniform(0, 2 * math.pi)
        slope = rng.uniform(-0.05, 0.05)
        ys = [
            baseline(x) - yc + amp * s * math.sin(6.0 * (x - xa) / span + ph) + slope * (x - xa)
            for x in xs
        ]
        return np.stack([xs, np.asarray(ys)], axis=1)

    left, right = x0 - 0.35 * xh, x1 + 0.35 * xh
    mid = 0.5 * xh
    if kind == "single":
        return [wavy(left, right, mid, 0.06 * xh)]
    if kind == "double":
        return [
            wavy(left, right, mid + 0.22 * xh, 0.05 * xh),
            wavy(left + rng.uniform(0, 0.6) * xh, right, mid - 0.22 * xh, 0.05 * xh),
        ]
    # scribble: a dense zigzag back and forth across the x-height band
    pts = []
    sweeps = [(left, right), (right, left), (left, right)]
    flip = 1.0
    for xa, xb in sweeps:
        n = max(6, int(abs(xb - xa) / (0.32 * xh)))
        for x in np.linspace(xa, xb, n):
            amp = rng.uniform(0.35, 0.75) * xh
            pts.append((x, baseline(x) - mid - flip * amp))
            flip = -flip
    return [np.asarray(pts)]


def _validate(
    canvas: Image.Image,
    dpi: int,
    lines: Sequence[str],
    max_width_pt: float,
    seed: int,
    strikes: Sequence[Strike],
) -> None:
    if canvas.mode != "RGB":
        raise ValueError(f"canvas must be RGB, got {canvas.mode}")
    if dpi <= 0 or max_width_pt <= 0:
        raise ValueError("dpi and max_width_pt must be positive")
    if seed < 0:
        raise ValueError("seed must be non-negative")
    for s in strikes:
        if s.kind not in STRIKE_KINDS:
            raise ValueError(f"unknown strike kind {s.kind!r}; expected one of {STRIKE_KINDS}")
        if not 0 <= s.line < len(lines):
            raise IndexError(f"strike line {s.line} out of range for {len(lines)} lines")
        if not lines[s.line].strip():
            raise ValueError(f"cannot strike blank line {s.line}")


# ---------------------------------------------------------------------------- public


def render_text(
    canvas: Image.Image,
    dpi: int,
    lines: Sequence[str],
    origin_pt: tuple[float, float],
    max_width_pt: float,
    persona: WriterPersona,
    seed: int,
    *,
    pitch_pt: float | None = None,
    strikes: Sequence[Strike] = (),
    source: StrokeSource | None = None,
    wrap: bool = True,
) -> RenderResult:
    """Draw ``lines`` onto ``canvas`` in place, in ``persona``'s hand.

    ``origin_pt`` is the left end of the first baseline. Each input line starts a new row
    ``pitch_pt`` below the last (default ``DEFAULT_PITCH_XH`` x-heights); a line wider than
    ``max_width_pt`` wraps at spaces when ``wrap`` is true. A single word wider than the box
    is drawn whole and sets ``overflow``. ``strikes`` cross out whole input lines; supply the
    corrected text as another line. Deterministic in ``(arguments, seed)``.
    """
    _validate(canvas, dpi, lines, max_width_pt, seed, strikes)
    src = _source_or_default(source)
    ppp = dpi / 72.0
    xh_pt = persona.x_height_mm * 72.0 / 25.4
    scale_px = xh_pt * ppp * SS  # x-height units -> supersampled pixels
    pitch = pitch_pt if pitch_pt is not None else DEFAULT_PITCH_XH * xh_pt
    ox, oy = origin_pt
    shear = math.tan(math.radians(persona.slant_deg))
    sigma = persona.neatness_sigma

    rows: list[_Row] = []
    for i, text in enumerate(lines):
        glyphs = list(src.line_ink(text, persona, _rng(seed, _S_SOURCE, i)))
        if len(glyphs) != len(text):
            raise ValueError(
                f"a StrokeSource must return one GlyphInk per character: got {len(glyphs)} for "
                f"{len(text)} characters in line {i}"
            )
        rows.extend(
            _layout_line(glyphs, i, persona, max_width_pt / xh_pt, wrap, _rng(seed, _S_PARAMS, i))
        )

    row_boxes: list[tuple[int, int, int, int] | None] = []
    baselines: list[Callable[[float], float]] = []
    records: list[GlyphRecord] = []
    overflow = clipped = False
    glyph_count = 0
    for r, row in enumerate(rows):
        y0 = oy + r * pitch
        baseline, tilt_deg = _row_baseline(_rng(seed, _S_BASELINE, r), y0, ox, sigma)
        baselines.append(baseline)
        fills: list[_Fill] = []
        strokes: list[_Stroke] = []
        blobs: list[tuple[float, float, float]] = []
        widths: list[float] = []
        pending: list[tuple[_Placed, tuple[float, float, float, float]]] = []
        for pl in row.placed:
            if pl.ink.is_blank:
                continue
            gx_pt = ox + pl.x * xh_pt
            gx, gy = gx_pt * ppp * SS, baseline(gx_pt) * ppp * SS
            f, s, b = _glyph_geometry(pl, shear, tilt_deg, gx, gy, scale_px)
            fills += f
            strokes += s
            blobs += b
            widths.append(pl.ink.stroke_w * pl.factor * pl.params.scale * scale_px)
            pending.append((pl, _extent(f, s)))
        w_ref = float(np.median(widths)) if widths else 1.0
        box, was_clipped = _ink_onto_canvas(
            canvas, fills, strokes, blobs if ink.PENS[persona.pen].blobs else [], w_ref, persona,
            _rng(seed, _S_INK, r),
        )  # fmt: skip
        clipped |= was_clipped
        row_boxes.append(box)
        glyph_count += len(pending)
        if row.width * xh_pt > max_width_pt + 1e-6:
            overflow = True
        for pl, (ex0, ey0, ex1, ey1) in pending:
            k = ppp * SS
            records.append(
                GlyphRecord(
                    pl.ink.char, row.line, r, (ex0 / k, ey0 / k, ex1 / k, ey1 / k), pl.ink.origin
                )
            )

    # strikes: every row of a struck line, each with its own ink stream
    applied: list[Strike] = []
    for k, strike in enumerate(strikes):
        geo = _rng(seed, _S_STRIKE, k)
        for r, row in enumerate(rows):
            if row.line != strike.line:
                continue
            box = row_boxes[r]
            if box is None:
                continue
            x0, x1 = box[0] / ppp, box[2] / ppp
            lines_pt = _strike_strokes(strike.kind, x0, x1, baselines[r], xh_pt, sigma, geo)
            w = 0.12 * scale_px * (1.15 if strike.kind == "scribble" else 1.0)
            st = [_Stroke(p * (ppp * SS), w, 0.0) for p in lines_pt]
            starts = [(float(p[0, 0]) * ppp * SS, float(p[0, 1]) * ppp * SS, 1.0) for p in lines_pt]
            sbox, sclip = _ink_onto_canvas(
                canvas, [], st, starts, w, persona, _rng(seed, _S_STRIKE_INK, k * 100_000 + r)
            )
            clipped |= sclip
            row_boxes[r] = _union(box, sbox)
        applied.append(strike)

    def to_pt(box: tuple[int, int, int, int] | None, r: int) -> BBox:
        if box is None:  # a blank row: a zero-size box at the start of its baseline
            return (ox, baselines[r](ox), ox, baselines[r](ox))
        return (box[0] / ppp, box[1] / ppp, box[2] / ppp, box[3] / ppp)

    row_bboxes = tuple(to_pt(b, r) for r, b in enumerate(row_boxes))
    line_boxes: list[BBox | None] = [None] * len(lines)
    for r, row in enumerate(rows):
        cur = line_boxes[row.line]
        bb = row_bboxes[r]
        line_boxes[row.line] = (
            bb
            if cur is None
            else (min(cur[0], bb[0]), min(cur[1], bb[1]), max(cur[2], bb[2]), max(cur[3], bb[3]))
        )
    return RenderResult(
        line_bboxes=tuple(b if b is not None else (ox, oy, ox, oy) for b in line_boxes),
        row_bboxes=row_bboxes,
        row_lines=tuple(row.line for row in rows),
        glyph_count=glyph_count,
        overflow=overflow,
        clipped=clipped,
        strikes=tuple(applied),
        glyphs=tuple(records),
    )
