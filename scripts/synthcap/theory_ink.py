"""Handwriting interference on theory pages and cover boxes (synthcap T4, plan sections 2.2, 3.1).

A real student writes on a question paper: answers on the dotted rows and ruled lines, working
in the blank space, an occasional crossing-out, an arrow into the margin, now and then a note in
the footer. The readers (B9) never need those answers to be right; they have to look past the ink.

Public API
- ``SPLIT_FAMILIES``: the frozen handwriting-font split (plan 3.1).
- ``split_persona(split, seed)``: a writer whose two fonts both belong to the split.
- ``find_regions(pdf, page_index)``: where writing may go, from the page's text layer and drawings.
- ``ink_layer(pdf, page_index, *, dpi, density, split, seed, tier)``: a transparent RGBA layer
  holding only the ink, plus a JSON-safe ``truth`` of what was drawn.
- ``cover_ink(pdf, *, dpi, split, seed)``: candidate name and numbers on a cover's boxes.
- ``composite(page, layer)``: alpha-composite a layer onto a rendered page.

Coordinates are PDF points with the origin at the page's top-left (the PyMuPDF convention);
pixels are ``points * dpi / 72``. Nothing here imports ``lemely``; every random draw comes from
``common.rng`` keyed by labelled parts, so the same inputs give byte-identical layers.

Ink is drawn with the vendored ``vendor/hw`` renderer onto small white canvases that cover only
the regions being written, then turned into transparent RGBA patches (alpha from the pen's
strongest channel, so compositing over white paper reproduces the renderer's result exactly) and
pasted into a full-size transparent canvas. That keeps a 50 % page near two seconds at 300 dpi.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from itertools import pairwise
from typing import TYPE_CHECKING, Any

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

from .common import TIERS, Tier, jsonable, rng, seed_int
from .params import Params
from .vendor.hw import ink, render
from .vendor.hw import persona as hw_persona

if TYPE_CHECKING:
    from collections.abc import Sequence

SCHEMA = "synthcap-theory-ink-1"

# ------------------------------------------------------------------ the frozen font split (3.1)

SPLIT_FAMILIES: dict[str, tuple[str, ...]] = {
    "dev": ("Caveat", "Kalam", "Patrick Hand", "Indie Flower", "Gochi Hand"),
    "heldout": ("Architects Daughter", "Reenie Beanie", "Covered By Your Grace"),
}
# "Shadows Into Light" (hairline strokes, see vendor/hw/persona.py) is in neither list.

# ------------------------------------------------------------------------------ geometry limits

TOP_FRAC = 0.06  # nothing is written in the top 6 % of a page
FOOT_FRAC = 0.93  # nor below 93 % (except the hard-tier footer note)
FOOT_NOTE_BOTTOM_FRAC = 0.985  # a footer note stays above the very edge of the sheet
MIN_LINE_WIDTH_PT = 60.0  # a dotted run shorter than this is part of a sentence, not an answer line
RULE_MIN_FRAC = 0.40  # a ruled line must span this share of the text width
MIN_WORKING_PT = 60.0  # "about 60 pt": a blank band must be taller than this after trimming
WORKING_TRIM_PT = 3.0  # trimmed off each end of a blank band
RULE_BAND_UP_PT = 12.0  # writing space above a ruled line
RULE_BAND_DOWN_PT = 3.0  # and the sliver below it
MIN_RULE_BAND_PT = 9.0
PAD_UP_PT = 18.0  # ascenders reach above the dotted row: ink canvas pad, clipped by words above
PAD_DOWN_PT = 8.0  # descenders below it
BASELINE_FRAC = 0.227  # dots sit this fraction of the word box above its bottom edge (Helvetica)
CHAR_W_XH = 1.0  # estimated width of one handwritten character, in x-heights (fit is verified)

# guess (G): per-line and per-page rates of the extra interference; not in params.toml.
CROSSING_P: dict[str, float] = {"clean": 0.0, "typical": 0.10, "hard": 0.20}  # per filled line
ARROW_P: dict[str, float] = {"clean": 0.0, "typical": 0.20, "hard": 0.45}  # per page
STRIKE_KINDS = ("single", "double", "scribble")
STRIKE_WEIGHTS = (0.5, 0.2, 0.3)  # guess (G)

# ------------------------------------------------------ built-in strings (generic, no exam content)

ANSWER_PHRASES: tuple[str, ...] = (
    "the particles vibrate about fixed positions",
    "the temperature increases",
    "the forces are balanced",
    "energy is transferred to the surroundings",
    "the speed is constant",
    "the current is the same at all points",
    "it is a good conductor of heat",
    "the volume decreases",
    "the pressure increases",
    "evaporation takes place at the surface",
    "the gas is less dense",
    "the light is reflected from the surface",
    "the wavelength is shorter",
    "the reaction is exothermic",
    "a precipitate forms",
    "no change",
    "increases",
    "decreases",
    "stays the same",
    "the mass is conserved",
    "iron is more reactive than copper",
    "the pH is less than 7",
    "it has a lower melting point",
    "12.5 m/s",
    "4.2 N",
    "0.35 A",
    "240 V",
    "1500 J",
    "6.3 kg",
    "3 x 10 = 30",
    "(a) 8.0 cm  (b) 12 cm",
    "yes because the mass is the same",
)
WORKING_BLOCKS: tuple[tuple[str, ...], ...] = (
    ("v = d / t", "v = 120 / 4.0", "v = 30 m/s"),
    ("F = m x a", "F = 2.5 x 4.0", "F = 10 N"),
    ("a = (v - u) / t", "a = (6.0 - 1.5) / 2.5", "a = 1.8 m/s2"),
    ("P = V x I", "P = 12 x 0.5", "P = 6 W"),
    ("1.5 + 2.3 = 3.8", "3.8 x 4 = 15.2"),
    ("density = m / V", "= 240 / 30", "= 8 g/cm3"),
    ("E = 0.5 x m x v", "E = 0.5 x 3 x 16", "= 24 J"),
    ("(4.2 - 1.8) / 0.6", "= 4.0"),
)
WORKING_BLOCKS_FLAT: tuple[str, ...] = tuple(s for block in WORKING_BLOCKS for s in block)
WRONG_WORDS: tuple[str, ...] = (
    "increase",
    "less",
    "heat",
    "faster",
    "expands",
    "mass",
    "reflects",
    "slower",
    "energy",
)
FOOTER_NOTES: tuple[str, ...] = (
    "check Q3",
    "see p.5",
    "revise this",
    "ask Mr T",
    "q4 not done",
    "????",
    "ok",
    "p2 ->",
)
FIRST_NAMES: tuple[str, ...] = (
    "Aisha",
    "Omar",
    "Layla",
    "Karim",
    "Nour",
    "Youssef",
    "Mariam",
    "Ahmed",
    "Sara",
    "Hana",
    "Tarek",
    "Dina",
    "Adam",
    "Maya",
    "Ziad",
    "Lina",
)
LAST_NAMES: tuple[str, ...] = (
    "Hassan",
    "Rahman",
    "Mansour",
    "Farouk",
    "Saleh",
    "Nasser",
    "Khalil",
    "Aziz",
    "Said",
    "Fahmy",
    "Ibrahim",
    "Zaki",
    "Barakat",
    "Younes",
)

# ------------------------------------------------------------------------------------- types


@dataclass(frozen=True)
class Region:
    """A rectangle of a page, in points, where writing may go. ``kind`` names why."""

    kind: str  # "answer_line" or "working_space"
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class InkLayer:
    """Ink only: ``image`` is RGBA at the page's pixel size, transparent where nothing is drawn."""

    image: Image.Image
    truth: dict[str, Any]


Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class _Band:
    """A writing band plus the baseline the writer follows."""

    kind: str
    x0: float
    y0: float
    x1: float
    y1: float
    baseline: float

    @property
    def region(self) -> Region:
        return Region(self.kind, self.x0, self.y0, self.x1, self.y1)


@dataclass
class _Model:
    width: float
    height: float
    solids: list[tuple[float, float, float, float, str]]  # printed words that are not dots
    occupied: list[Rect]  # everything that ink must not cover: words, drawings, images
    body_left: float
    body_right: float
    bands: list[_Band]

    @property
    def top(self) -> float:
        return TOP_FRAC * self.height

    @property
    def foot(self) -> float:
        return FOOT_FRAC * self.height


# --------------------------------------------------------------------------------- parameters


@lru_cache(maxsize=1)
def _params() -> Params:
    return Params.load()


def footer_note_probability(tier: str) -> float:
    """``ink.theory_footer_note_hard_p`` in the hard tier; no footer note in any other tier."""
    if tier != "hard":
        return 0.0
    return _params().tier_range("ink.theory_footer_note_hard_p", "hard")[0]


# ----------------------------------------------------------------------------------- persona


def split_persona(split: str, seed: int) -> hw_persona.WriterPersona:
    """A writer drawn only from ``split``'s families, for both its primary and secondary font.

    The vendored ``make_persona`` picks fonts from all nine families, so this builds the
    ``WriterPersona`` directly: the two fonts are drawn without replacement from the split's
    whitelist and every other trait from the vendored module's own ranges and distributions.
    Deterministic in ``(split, seed)``; a held-out run passes fresh seeds.
    """
    if split not in SPLIT_FAMILIES:
        raise ValueError(f"split must be one of {sorted(SPLIT_FAMILIES)}, got {split!r}")
    families = SPLIT_FAMILIES[split]
    g = rng("theory_ink", "persona", split, seed)
    first, second = (int(i) for i in g.choice(len(families), size=2, replace=False))
    pen = hw_persona.PENS[int(g.choice(3, p=[0.5, 0.4, 0.1]))]
    return hw_persona.WriterPersona(
        name=f"{split}-{seed}",
        primary_font=families[first],
        secondary_font=families[second],
        slant_deg=round(float(g.uniform(*hw_persona.SLANT_RANGE)), 2),
        x_height_mm=round(float(g.uniform(*hw_persona.X_HEIGHT_MM_RANGE)), 2),
        letter_spacing=round(float(g.uniform(*hw_persona.LETTER_SPACING_RANGE)), 3),
        neatness_sigma=round(float(g.uniform(0.55, 1.5)), 3),
        pen=pen,  # type: ignore[arg-type]
        pressure=round(float(g.uniform(*hw_persona.PRESSURE_RANGE)), 3),
    )


# ----------------------------------------------------------------------------- page analysis

_DOTS_RE = re.compile(r"^([.…_]{5,})(\[\d+\]|\(\d+\))?$")
_DOT_SPAN_RE = re.compile(r"^[.…_ ]{5,}$")


def _overlap(a: Rect, b: Rect) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _page_size(page: pymupdf.Page, dpi: float) -> tuple[int, int]:
    return math.ceil(page.rect.width * dpi / 72.0), math.ceil(page.rect.height * dpi / 72.0)


def _dot_rows(page: pymupdf.Page) -> tuple[list[tuple[Rect, float | None]], list[Any]]:
    """Dot rows as ``(rect, baseline)``, plus the other printed words."""
    spans: list[tuple[Rect, float]] = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                if _DOT_SPAN_RE.match(span["text"]):
                    spans.append((tuple(span["bbox"]), float(span["origin"][1])))  # type: ignore[arg-type]
    rows: list[tuple[Rect, float | None]] = []
    solids: list[Any] = []
    for w in page.get_text("words"):
        x0, y0, x1, y1, text = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4])
        m = _DOTS_RE.match(text)
        if not m:
            solids.append((x0, y0, x1, y1, text))
            continue
        if m.group(2):  # dots immediately followed by a "[n]" mark: split the box
            cut = x0 + (x1 - x0) * len(m.group(1)) / len(text)
            solids.append((cut, y0, x1, y1, m.group(2)))
            x1 = cut
        base = next(
            (
                o
                for (sx0, sy0, sx1, sy1), o in spans
                if sx0 - 1 <= (x0 + x1) / 2 <= sx1 + 1 and sy0 - 1 <= (y0 + y1) / 2 <= sy1 + 1
            ),
            None,
        )
        rows.append(((x0, y0, x1, y1), base))
    return rows, solids


def _merge_rows(rows: list[tuple[Rect, float | None]]) -> list[tuple[Rect, float | None]]:
    """Join dot words on one printed row (a long row can arrive as several words)."""
    out: list[tuple[Rect, float | None]] = []
    for rect, base in sorted(rows, key=lambda r: (round(r[0][1]), r[0][0])):
        if out:
            (px0, py0, px1, py1), pbase = out[-1]
            if abs(rect[1] - py0) < 3 and rect[0] - px1 < 15:
                out[-1] = ((px0, min(py0, rect[1]), max(px1, rect[2]), max(py1, rect[3])), pbase)
                continue
        out.append((rect, base))
    return out


def _hlines(page: pymupdf.Page, min_w: float) -> list[tuple[float, float, float]]:
    """Horizontal ruled lines ``(y, x0, x1)`` from the page's drawings."""
    lines: list[tuple[float, float, float]] = []
    for d in page.get_drawings():
        for item in d["items"]:
            if item[0] == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) <= 0.8 and abs(p1.x - p2.x) >= min_w:
                    lines.append(((p1.y + p2.y) / 2, min(p1.x, p2.x), max(p1.x, p2.x)))
            elif item[0] == "re":
                r = item[1]
                if r.height <= 1.6 and r.width >= min_w:
                    lines.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
    lines.sort()
    merged: list[tuple[float, float, float]] = []
    for y, x0, x1 in lines:
        if (
            merged
            and abs(merged[-1][0] - y) <= 1.5
            and min(x1, merged[-1][2]) > max(x0, merged[-1][1])
        ):
            py, px0, px1 = merged[-1]
            merged[-1] = (py, min(px0, x0), max(px1, x1))
        else:
            merged.append((y, x0, x1))
    return merged


def _occupied(page: pymupdf.Page, words: Sequence[Rect]) -> list[Rect]:
    """Everything ink must stay off when looking for a blank band: words, drawings, images."""
    w, h = page.rect.width, page.rect.height
    out: list[Rect] = [tuple(x[:4]) for x in words]  # type: ignore[misc]
    for d in page.get_drawings():
        r = d["rect"]
        if r.width > 0.85 * w and r.height > 0.85 * h:
            continue  # a page border or background
        if d.get("type") == "f" and tuple(d.get("fill") or ()) == (1.0, 1.0, 1.0):
            continue
        out.append((r.x0 - 0.5, r.y0 - 0.5, r.x1 + 0.5, r.y1 + 0.5))
    for info in page.get_image_info():
        out.append(tuple(info["bbox"]))  # type: ignore[arg-type]
    return out


def _trim_to_words(rect: Rect, solids: Sequence[Any]) -> Rect | None:
    """Cut ``rect`` horizontally so no printed word overlaps it; ``None`` if too little is left."""
    x0, y0, x1, y1 = rect
    for _ in range(len(solids) + 1):
        hit = next(
            (s for s in solids if _overlap((x0, y0, x1, y1), (s[0], s[1], s[2], s[3]))), None
        )
        if hit is None:
            break
        mid = (x0 + x1) / 2
        if (hit[0] + hit[2]) / 2 >= mid:
            x1 = min(x1, hit[0] - 2.0)
        else:
            x0 = max(x0, hit[2] + 2.0)
        if x1 - x0 < MIN_LINE_WIDTH_PT:
            return None
    return (x0, y0, x1, y1)


def _build_model(page: pymupdf.Page) -> _Model:
    width, height = page.rect.width, page.rect.height
    top, foot = TOP_FRAC * height, FOOT_FRAC * height
    rows, solids = _dot_rows(page)
    rows = _merge_rows(rows)
    all_words = [s[:4] for s in solids] + [r[0] for r in rows]
    body = [r for r in all_words if r[1] >= top and r[3] <= foot]
    if len(body) >= 3:
        left = float(np.percentile([r[0] for r in body], 5))
        right = float(np.percentile([r[2] for r in body], 95))
    else:
        left, right = 0.1 * width, 0.9 * width
    text_w = max(right - left, 1.0)
    hlines = [ln for ln in _hlines(page, RULE_MIN_FRAC * text_w) if top < ln[0] < foot]
    if hlines:
        left = min(left, min(ln[1] for ln in hlines))
        right = max(right, max(ln[2] for ln in hlines))

    bands: list[_Band] = []
    for rect, base in rows:
        if rect[2] - rect[0] < MIN_LINE_WIDTH_PT or rect[1] < top or rect[3] > foot:
            continue
        trimmed = _trim_to_words(rect, solids)
        if trimmed is None:
            continue
        baseline = base if base is not None else rect[3] - BASELINE_FRAC * (rect[3] - rect[1])
        bands.append(_Band("answer_line", *trimmed, baseline))
    prev_y: dict[int, float] = {}
    for i, (y, x0, x1) in enumerate(hlines):
        y0, y1 = y - RULE_BAND_UP_PT, y + RULE_BAND_DOWN_PT
        for s in solids:
            if s[2] <= x0 + 1 or s[0] >= x1 - 1:
                continue
            if s[3] <= y + 1:
                y0 = max(y0, s[3] + 1.0)
            elif s[1] >= y - 1:
                y1 = min(y1, s[1] - 0.5)
        above = [py for j, py in prev_y.items() if j < i and abs(py - y) < RULE_BAND_UP_PT + 2]
        if above:
            y0 = max(y0, max(above) + 1.5)
        prev_y[i] = y
        if y1 - y0 < MIN_RULE_BAND_PT or y0 < top or y1 > foot or x1 - x0 < MIN_LINE_WIDTH_PT:
            continue
        trimmed = _trim_to_words((x0, y0, x1, y1), solids)
        if trimmed is not None:
            bands.append(_Band("answer_line", *trimmed, y - 0.8))

    occupied = _occupied(page, all_words)
    bands += _working_bands(occupied, left, right, top, foot)
    bands.sort(key=lambda b: (b.y0, b.x0))
    return _Model(width, height, solids, occupied, left, right, bands)


def _working_bands(
    occupied: Sequence[Rect], left: float, right: float, top: float, foot: float
) -> list[_Band]:
    """Blank bands over the full text width, taller than ``MIN_WORKING_PT``, below some content."""
    first, last = math.ceil(top), math.floor(foot)
    if last <= first:
        return []
    busy = np.zeros(last - first, dtype=bool)
    for x0, y0, x1, y1 in occupied:
        if x1 <= left or x0 >= right:
            continue
        a, b = max(first, math.floor(y0)), min(last, math.ceil(y1))
        if b > a:
            busy[a - first : b - first] = True
    out: list[_Band] = []
    i = 0
    n = len(busy)
    while i < n:
        if busy[i]:
            i += 1
            continue
        j = i
        while j < n and not busy[j]:
            j += 1
        if i > 0:  # something printed above: the very top run is not a question's working space
            y0, y1 = first + i + WORKING_TRIM_PT, first + j - WORKING_TRIM_PT
            if y1 - y0 > MIN_WORKING_PT:
                out.append(_Band("working_space", left, y0, right, y1, y0))
        i = j
    return out


def find_regions(pdf: bytes, page_index: int) -> list[Region]:
    """Where writing may go on ``page_index`` of ``pdf``.

    ``answer_line``: a row of dots or underscores in the text layer, or a ruled line at least 40 %
    of the text width (the region is the band above the line). ``working_space``: a blank band
    taller than about 60 pt below some printed content. No region overlaps a printed word, a
    ``[n]`` mark, the top 6 % of the page or the footer band (below 93 %).
    """
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        model = _build_model(doc[page_index])
    finally:
        doc.close()
    return [b.region for b in model.bands]


# ------------------------------------------------------------------------ ink as RGBA patches


def _to_rgba(canvas: Image.Image, pen: ink.PenSpec) -> np.ndarray:
    """Turn a white-paper render into transparent RGBA that reproduces it when composited on white.

    The renderer multiplies ink onto the canvas, so ``v = 255 - a * (255 - c)``. Alpha is read from
    the channel where the pen has the most contrast; colour follows from the other channels.
    """
    v = np.asarray(canvas, dtype=np.float32)
    c = np.asarray(pen.rgb, dtype=np.float32)
    k = int(np.argmax(255.0 - c))
    alpha = np.clip((255.0 - v[..., k]) / (255.0 - c[k]), 0.0, 1.0)
    a8 = np.rint(alpha * 255.0).astype(np.uint8)
    aq = np.maximum(a8.astype(np.float32), 1.0) / 255.0
    colour = np.clip(255.0 - (255.0 - v) / aq[..., None], 0.0, 255.0)
    out = np.zeros((*a8.shape, 4), np.uint8)
    out[..., :3] = np.rint(colour).astype(np.uint8)
    out[..., 3] = a8
    out[a8 == 0] = 0
    return out


def _over(dst: np.ndarray, src: np.ndarray) -> None:
    """``src`` over ``dst`` in place (both HxWx4 uint8; dst is a view into the layer)."""
    inked = src[..., 3] > 0
    if not inked.any():
        return
    if not (dst[..., 3] > 0).any():
        dst[...] = src
        return
    sa = src[..., 3:4].astype(np.float32) / 255.0
    da = dst[..., 3:4].astype(np.float32) / 255.0
    oa = sa + da * (1.0 - sa)
    oc = (src[..., :3] * sa + dst[..., :3] * da * (1.0 - sa)) / np.maximum(oa, 1e-6)
    dst[..., :3] = np.rint(np.clip(oc, 0, 255)).astype(np.uint8)
    dst[..., 3] = np.rint(oa[..., 0] * 255.0).astype(np.uint8)


def _xh_pt(persona: hw_persona.WriterPersona) -> float:
    return persona.x_height_mm * 72.0 / 25.4


@dataclass(frozen=True)
class _Written:
    ink_rect: Rect  # points, union of what was drawn
    crossing: tuple[str, str, Rect] | None  # (struck word, kind, rect)


def _canvas_box(rect: Rect, dpi: float, size: tuple[int, int]) -> tuple[int, int, int, int]:
    s = dpi / 72.0
    return (
        max(0, math.floor(rect[0] * s)),
        max(0, math.floor(rect[1] * s)),
        min(size[0], math.ceil(rect[2] * s)),
        min(size[1], math.ceil(rect[3] * s)),
    )


def _write_pieces(
    arr: np.ndarray,
    *,
    dpi: float,
    rect: Rect,
    baseline: float,
    x_start: float,
    pieces: Sequence[tuple[str, str | None]],
    persona: hw_persona.WriterPersona,
    seed: int,
) -> _Written | None:
    """Write ``pieces`` left to right on the baseline, inside ``rect``; ``None`` if they overflow.

    ``rect`` clips the ink, so nothing can land outside it. A piece with a strike kind is crossed
    out. Pieces after the first start one word gap after the previous piece's ink.
    """
    size = (arr.shape[1], arr.shape[0])
    px0, py0, px1, py1 = _canvas_box(rect, dpi, size)
    if px1 - px0 < 4 or py1 - py0 < 4:
        return None
    s = dpi / 72.0
    canvas = Image.new("RGB", (px1 - px0, py1 - py0), (255, 255, 255))
    width_pt = (px1 - px0) / s
    cursor = x_start - px0 / s
    oy = baseline - py0 / s
    gap = 0.7 * _xh_pt(persona)
    union: Rect | None = None
    crossing: tuple[str, str, Rect] | None = None
    for i, (text, kind) in enumerate(pieces):
        remaining = width_pt - cursor - 1.0
        if remaining < gap:
            return None
        res = render.render_text(
            canvas,
            int(dpi),
            [text],
            (cursor, oy),
            remaining,
            persona,
            seed_int(seed, "piece", i),
            wrap=False,
            strikes=(render.Strike(0, kind),) if kind else (),  # type: ignore[arg-type]
        )
        if res.overflow:
            return None
        bx0, by0, bx1, by1 = res.line_bboxes[0]
        box = (bx0 + px0 / s, by0 + py0 / s, bx1 + px0 / s, by1 + py0 / s)
        union = (
            box
            if union is None
            else (
                min(union[0], box[0]),
                min(union[1], box[1]),
                max(union[2], box[2]),
                max(union[3], box[3]),
            )
        )
        if kind:
            crossing = (text, kind, box)
        cursor = bx1 + gap
    patch = _to_rgba(canvas, ink.PENS[persona.pen])
    _over(arr[py0:py1, px0:px1], patch)
    if union is None:  # no pieces given
        return None
    return _Written(union, crossing)


def _fit_words(words: Sequence[str], avail: float, persona: hw_persona.WriterPersona) -> list[int]:
    """Word counts to try, largest first, starting at the biggest estimate that should fit."""
    per_char = CHAR_W_XH * _xh_pt(persona) * persona.letter_spacing / 1.1
    best = 0
    for k in range(1, len(words) + 1):
        if len(" ".join(words[:k])) * per_char <= avail:
            best = k
    return list(range(max(best, 1), 0, -1))


def _write_answer(
    arr: np.ndarray,
    band: _Band,
    rect: Rect,
    *,
    dpi: float,
    persona: hw_persona.WriterPersona,
    seed: int,
    g: np.random.Generator,
    crossing_p: float,
) -> tuple[str, str, _Written] | None:
    """One answer on one line: ``(surviving text, everything written, ink)``.

    A short phrase, sometimes with a word written wrongly and struck out; the surviving text leaves
    the struck word out.
    """
    phrase = ANSWER_PHRASES[int(g.integers(len(ANSWER_PHRASES)))]
    words = phrase.split()
    x_start = band.x0 + float(g.uniform(1.0, 12.0))
    baseline = band.baseline + float(g.uniform(-1.0, 1.0))
    avail = band.x1 - x_start - 2.0
    strike_here = len(words) >= 3 and bool(g.random() < crossing_p)
    kind = str(g.choice(STRIKE_KINDS, p=STRIKE_WEIGHTS))
    wrong = WRONG_WORDS[int(g.integers(len(WRONG_WORDS)))]
    cut_u = float(g.random())
    for attempt, k in enumerate(_fit_words(words, avail, persona)):
        use = words[:k]
        if strike_here and len(use) >= 2:
            cut = 1 + int(cut_u * (len(use) - 1))
            pieces = [(" ".join(use[:cut]), None), (wrong, kind), (" ".join(use[cut:]), None)]
        else:
            pieces = [(" ".join(use), None)]
        done = _write_pieces(
            arr, dpi=dpi, rect=rect, baseline=baseline, x_start=x_start, pieces=pieces,
            persona=persona, seed=seed_int(seed, "attempt", attempt),
        )  # fmt: skip
        if done is not None:
            surviving = " ".join(p[0] for p in pieces if p[1] is None)
            return surviving, " ".join(p[0] for p in pieces), done
    return None


def _ink_rect(model: _Model, band: _Band) -> Rect:
    """The canvas for an answer line: the band plus pads, cut off at printed words."""
    top, bottom = band.y0 - PAD_UP_PT, band.y1 + PAD_DOWN_PT
    for wx0, wy0, wx1, wy1, _t in model.solids:
        if wx1 <= band.x0 or wx0 >= band.x1:
            continue
        if wy1 <= band.y0 + 0.5:
            top = max(top, wy1 + 0.5)
        elif wy0 >= band.y1 - 0.5:
            bottom = min(bottom, wy0 - 0.5)
    return (band.x0, max(top, model.top), band.x1, min(bottom, model.foot))


def _write_working(
    arr: np.ndarray,
    band: _Band,
    *,
    dpi: float,
    persona: hw_persona.WriterPersona,
    seed: int,
    g: np.random.Generator,
) -> tuple[list[str], Rect] | None:
    """Some lines of working at the top of a blank band; the band clips the ink."""
    block = WORKING_BLOCKS[int(g.integers(len(WORKING_BLOCKS)))]
    pitch = float(g.uniform(22.0, 28.0))
    first = band.y0 + float(g.uniform(18.0, 24.0))
    max_lines = int((band.y1 - first - 8.0) // pitch) + 1
    n = min(len(block), max_lines, 1 + int(g.integers(len(block))))
    if n < 1:
        return None
    lines = list(block[:n])
    x_start = band.x0 + float(g.uniform(4.0, 40.0))
    size = (arr.shape[1], arr.shape[0])
    px0, py0, px1, py1 = _canvas_box((band.x0, band.y0, band.x1, band.y1), dpi, size)
    s = dpi / 72.0
    canvas = Image.new("RGB", (px1 - px0, py1 - py0), (255, 255, 255))
    res = render.render_text(
        canvas,
        int(dpi),
        lines,
        (x_start - px0 / s, first - py0 / s),
        band.x1 - x_start - 2.0,
        persona,
        seed_int(seed, "working"),
        pitch_pt=pitch,
        wrap=False,
    )
    if res.overflow:
        return None
    _over(arr[py0:py1, px0:px1], _to_rgba(canvas, ink.PENS[persona.pen]))
    boxes = [b for b in res.line_bboxes]
    rect = (
        min(b[0] for b in boxes) + px0 / s,
        min(b[1] for b in boxes) + py0 / s,
        max(b[2] for b in boxes) + px0 / s,
        max(b[3] for b in boxes) + py0 / s,
    )
    return lines, rect


# --------------------------------------------------------------------------- margin arrows


def _draw_arrow(
    arr: np.ndarray,
    *,
    dpi: float,
    persona: hw_persona.WriterPersona,
    tail: tuple[float, float],
    tip: tuple[float, float],
    g: np.random.Generator,
) -> Rect:
    """A wobbly arrow from ``tail`` to ``tip`` (points) in the pen's colour; returns its box."""
    ss = 3
    s = dpi / 72.0
    pen = ink.PENS[persona.pen]
    sigma = 0.5 * persona.neatness_sigma
    t = np.linspace(0.0, 1.0, 7)
    dx, dy = tip[0] - tail[0], tip[1] - tail[1]
    length = math.hypot(dx, dy)
    nx, ny = -dy / length, dx / length
    bend = float(g.normal(0.0, 1.5)) * persona.neatness_sigma
    pts = [
        (
            tail[0] + dx * u + nx * (bend * math.sin(math.pi * u) + g.normal(0, sigma)),
            tail[1] + dy * u + ny * (bend * math.sin(math.pi * u) + g.normal(0, sigma)),
        )
        for u in t
    ]
    pts[0], pts[-1] = tail, tip
    head = 5.5 + float(g.uniform(0.0, 1.5))
    ang = math.atan2(dy, dx)
    wings = [
        (tip[0] - head * math.cos(ang + math.radians(sign * (26 + g.uniform(-4, 4)))),
         tip[1] - head * math.sin(ang + math.radians(sign * (26 + g.uniform(-4, 4)))))
        for sign in (1, -1)
    ]  # fmt: skip
    pad = 4.0
    xs = [p[0] for p in (*pts, *wings)]
    ys = [p[1] for p in (*pts, *wings)]
    box = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    px0, py0 = max(0, math.floor(box[0] * s)), max(0, math.floor(box[1] * s))
    px1, py1 = min(arr.shape[1], math.ceil(box[2] * s)), min(arr.shape[0], math.ceil(box[3] * s))
    mask = Image.new("L", ((px1 - px0) * ss, (py1 - py0) * ss), 0)
    draw = ImageDraw.Draw(mask)
    width = max(2, round(0.13 * _xh_pt(persona) * s * ss))

    def local(p: tuple[float, float]) -> tuple[float, float]:
        return ((p[0] * s - px0) * ss, (p[1] * s - py0) * ss)

    draw.line([local(p) for p in pts], fill=255, width=width, joint="curve")
    for wing in wings:
        draw.line([local(tip), local(wing)], fill=255, width=width)
    alpha = (
        np.asarray(mask.resize((px1 - px0, py1 - py0), Image.Resampling.BOX), dtype=np.float32)
        / 255.0
    )
    opacity = float(g.uniform(*pen.opacity))
    patch = np.zeros((py1 - py0, px1 - px0, 4), np.uint8)
    patch[..., :3] = pen.rgb
    patch[..., 3] = np.rint(alpha * opacity * 255.0).astype(np.uint8)
    patch[patch[..., 3] == 0] = 0
    _over(arr[py0:py1, px0:px1], patch)
    return box


def _place_arrows(
    arr: np.ndarray,
    model: _Model,
    written: Sequence[tuple[Rect, float]],
    *,
    dpi: float,
    persona: hw_persona.WriterPersona,
    g: np.random.Generator,
) -> list[dict[str, Any]]:
    """One or two arrows from the text edge into a margin, level with a line that was written."""
    out: list[dict[str, Any]] = []
    if not written:
        return out
    count = 1 + int(g.integers(2))
    order = [int(i) for i in g.permutation(len(written))][:count]
    for i in order:
        _rect, y = written[i]
        side = "left" if g.random() < 0.5 else "right"
        length = float(g.uniform(16.0, 30.0))
        rise = float(g.uniform(-6.0, 6.0))
        if side == "left":
            tail = (model.body_left - 8.0, y)
            tip = (tail[0] - length, y + rise)
        else:
            tail = (model.body_right + 8.0, y)
            tip = (tail[0] + length, y + rise)
        lo, hi = min(tail[0], tip[0]) - 5.0, max(tail[0], tip[0]) + 5.0
        if lo < 4.0 or hi > model.width - 4.0:
            continue
        probe = (lo, min(tail[1], tip[1]) - 6.0, hi, max(tail[1], tip[1]) + 6.0)
        if probe[1] < model.top or probe[3] > model.foot:
            continue
        if any(_overlap(probe, o) for o in model.occupied):
            continue
        box = _draw_arrow(arr, dpi=dpi, persona=persona, tail=tail, tip=tip, g=g)
        out.append({"side": side, "rect": [box[0], box[1], box[2], box[3]]})
    return out


# ---------------------------------------------------------------------------- footer note


def _footer_free_rect(model: _Model) -> Rect | None:
    """The largest free rectangle in the footer band that no printed mark touches."""
    band_top = model.foot + 2.0
    band_bottom = FOOT_NOTE_BOTTOM_FRAC * model.height
    lo_x, hi_x = 0.07 * model.width, 0.93 * model.width
    inside = [
        o
        for o in model.occupied
        if o[3] > band_top and o[1] < band_bottom and o[2] > lo_x and o[0] < hi_x
    ]
    cands: list[Rect] = []
    cut = min((o[1] for o in inside), default=band_bottom)
    cands.append((lo_x, band_top, hi_x, min(cut - 1.0, band_bottom)))
    spans = sorted((max(o[0], lo_x), min(o[2], hi_x)) for o in inside)
    merged: list[list[float]] = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    edge = lo_x
    for a, b in [*merged, [hi_x, hi_x]]:
        if a - edge >= 90.0:
            cands.append((edge + 3.0, band_top, a - 3.0, band_bottom))
        edge = max(edge, b)
    cands = [c for c in cands if c[2] - c[0] >= 90.0 and c[3] - c[1] >= 18.0]
    if not cands:
        return None
    return max(cands, key=lambda c: (c[2] - c[0]) * (c[3] - c[1]))


def _write_footer_note(
    arr: np.ndarray,
    model: _Model,
    *,
    dpi: float,
    persona: hw_persona.WriterPersona,
    seed: int,
    g: np.random.Generator,
) -> tuple[str, Rect, Rect] | None:
    free = _footer_free_rect(model)
    if free is None:
        return None
    text = FOOTER_NOTES[int(g.integers(len(FOOTER_NOTES)))]
    est = len(text) * CHAR_W_XH * _xh_pt(persona) * persona.letter_spacing / 1.1
    x_start = free[0] + float(g.uniform(0.0, max(0.0, (free[2] - free[0]) - est - 4.0)))
    baseline = free[1] + 0.62 * (free[3] - free[1])
    words = text.split()
    for attempt, k in enumerate(range(len(words), 0, -1)):
        done = _write_pieces(
            arr,
            dpi=dpi,
            rect=free,
            baseline=baseline,
            x_start=x_start,
            pieces=[(" ".join(words[:k]), None)],
            persona=persona,
            seed=seed_int(seed, "note", attempt),
        )
        if done is not None:
            return " ".join(words[:k]), free, done.ink_rect
    return None


# ------------------------------------------------------------------------------- ink_layer


def _check_common(split: str, dpi: float) -> None:
    if split not in SPLIT_FAMILIES:
        raise ValueError(f"split must be one of {sorted(SPLIT_FAMILIES)}, got {split!r}")
    if dpi <= 0:
        raise ValueError("dpi must be positive")


def ink_layer(
    pdf: bytes,
    page_index: int,
    *,
    dpi: int,
    density: float,
    split: str,
    seed: int,
    tier: Tier = "typical",
    arrow_p: float | None = None,
    crossing_p: float | None = None,
    footer_note_p: float | None = None,
) -> InkLayer:
    """Handwriting on ``page_index``: answers on its lines, working, crossings-out, margin arrows.

    ``density`` in [0, 1] is the chance each answer line is filled (0: an empty layer, with no
    interference at all); a blank working band is filled with the same chance. ``tier`` sets how
    much extra interference appears; in the hard tier an occasional short note may sit in the
    footer margin (``ink.theory_footer_note_hard_p``), the only ink allowed there. The writer is
    ``split_persona(split, seed)``: pass the same ``seed`` for every page of one student. The
    ``arrow_p``, ``crossing_p`` and ``footer_note_p`` keywords override the per-tier rates (tests
    use them); the footer note stays hard-tier only.
    """
    _check_common(split, dpi)
    if not 0.0 <= density <= 1.0:
        raise ValueError("density must be within [0, 1]")
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {TIERS}, got {tier!r}")
    persona = split_persona(split, seed)
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        page = doc[page_index]
        wpx, hpx = _page_size(page, dpi)
        model = _build_model(page)
    finally:
        doc.close()
    arr = np.zeros((hpx, wpx, 4), np.uint8)
    cross_p = CROSSING_P[tier] if crossing_p is None else crossing_p
    arrow_rate = ARROW_P[tier] if arrow_p is None else arrow_p
    note_p = footer_note_probability(tier) if footer_note_p is None else footer_note_p
    if tier != "hard":
        note_p = 0.0

    answers = [b for b in model.bands if b.kind == "answer_line"]
    entries: list[dict[str, Any]] = []
    written_rows: list[tuple[Rect, float]] = []
    strings: list[str] = []
    crossings: list[dict[str, Any]] = []
    fill = rng("theory_ink", seed, page_index, "fill").random(len(model.bands)) < density
    n_filled = 0
    n_working = 0
    for idx, band in enumerate(model.bands):
        entry: dict[str, Any] = {
            "kind": band.kind, "x0": band.x0, "y0": band.y0, "x1": band.x1, "y1": band.y1,
            "filled": False, "text": "",
        }  # fmt: skip
        entries.append(entry)
        if not fill[idx]:
            continue
        g = rng("theory_ink", seed, page_index, band.kind, idx)
        base_seed = seed_int(seed, "theory_ink", page_index, band.kind, idx)
        if band.kind == "answer_line":
            res = _write_answer(
                arr, band, _ink_rect(model, band), dpi=dpi, persona=persona, seed=base_seed, g=g,
                crossing_p=cross_p,
            )  # fmt: skip
            if res is None:
                continue
            text, everything, done = res
            entry.update(filled=True, text=text, written=everything)
            strings.append(text)
            n_filled += 1
            written_rows.append((done.ink_rect, band.baseline))
            if done.crossing is not None:
                word, kind, rect = done.crossing
                crossings.append({"word": word, "kind": kind, "rect": list(rect), "region": idx})
        else:
            working = _write_working(arr, band, dpi=dpi, persona=persona, seed=base_seed, g=g)
            if working is None:
                continue
            lines, rect = working
            entry.update(filled=True, text="\n".join(lines), lines=lines)
            strings.extend(lines)
            n_working += 1
            written_rows.append((rect, rect[1] + 0.5 * (rect[3] - rect[1])))

    arrows: list[dict[str, Any]] = []
    if n_filled + n_working and rng("theory_ink", seed, page_index, "arrow").random() < arrow_rate:
        arrows = _place_arrows(
            arr, model, written_rows, dpi=dpi, persona=persona,
            g=rng("theory_ink", seed, page_index, "arrow", "geometry"),
        )  # fmt: skip
    note: tuple[str, Rect, Rect] | None = None
    if n_filled + n_working and rng("theory_ink", seed, page_index, "note").random() < note_p:
        note = _write_footer_note(
            arr,
            model,
            dpi=dpi,
            persona=persona,
            seed=seed_int(seed, "theory_ink", page_index, "note"),
            g=rng("theory_ink", seed, page_index, "note", "geometry"),
        )
        if note is not None:
            strings.append(note[0])

    truth: dict[str, Any] = {
        "schema": SCHEMA,
        "page_index": page_index,
        "dpi": dpi,
        "tier": tier,
        "split": split,
        "seed": seed,
        "persona": asdict(persona),
        "fonts_used": sorted({persona.primary_font, persona.secondary_font}),
        "density_requested": float(density),
        "density_achieved": (n_filled / len(answers)) if answers else 0.0,
        "answer_lines_total": len(answers),
        "answer_lines_filled": n_filled,
        "working_spaces_total": len(model.bands) - len(answers),
        "working_spaces_filled": n_working,
        "regions": entries,
        "strings": strings,
        "crossings_out": crossings,
        "margin_arrows": arrows,
        "footer_note": note is not None,
        "footer_note_text": note[0] if note else None,
        "footer_note_rect": list(note[1]) if note else None,
        "footer_note_ink_rect": list(note[2]) if note else None,
    }
    return InkLayer(Image.fromarray(arr, "RGBA"), jsonable(truth))


# ------------------------------------------------------------------------------------ cover

_LABELS = {
    ("candidate", "name"): "name",
    ("candidate", "number"): "candidate_number",
    ("centre", "number"): "centre_number",
    ("center", "number"): "centre_number",
}
_MAX_LABEL_LINE_WORDS = 6
_STROKE = ("s", "fs", "sf")


@dataclass(frozen=True)
class _Field:
    name: str  # "name" | "centre_number" | "candidate_number"
    rect: Rect  # the area that is written in
    baseline: float | None  # None: centre the x-height band in the rect
    cells: tuple[Rect, ...] = ()  # one rect per digit when the box is divided into cells


def _norm(word: str) -> str:
    return re.sub(r"[^a-z]", "", word.lower())


def _stroked_rects(page: pymupdf.Page) -> tuple[list[Rect], list[tuple[float, float, float]]]:
    """Axis-aligned boxes drawn with strokes, and the vertical lines ``(x, y0, y1)`` on the page."""
    rects: list[Rect] = []
    verticals: list[tuple[float, float, float]] = []
    for d in page.get_drawings():
        stroked = d.get("type") in _STROKE
        items = d["items"]
        for item in items:
            if item[0] == "re" and stroked and item[1].width >= 12 and item[1].height >= 8:
                r = item[1]
                rects.append((r.x0, r.y0, r.x1, r.y1))
            elif (
                item[0] == "l"
                and abs(item[1].x - item[2].x) <= 0.8
                and abs(item[1].y - item[2].y) >= 8
            ):
                verticals.append(
                    (
                        (item[1].x + item[2].x) / 2,
                        min(item[1].y, item[2].y),
                        max(item[1].y, item[2].y),
                    )
                )
        if stroked and len(items) == 4 and all(i[0] == "l" for i in items):
            r = d["rect"]
            if r.width >= 12 and r.height >= 8:
                rects.append((r.x0, r.y0, r.x1, r.y1))
    return rects, verticals


def _label_fields(page: pymupdf.Page, rects: Sequence[Rect]) -> list[_Field]:
    """Boxes located from printed label words ("Candidate name", "Centre number", ...)."""
    height = page.rect.height
    lines: dict[tuple[int, int], list[Any]] = {}
    for w in page.get_text("words"):
        lines.setdefault((int(w[5]), int(w[6])), []).append(w)
    fields: dict[str, _Field] = {}
    for words in lines.values():
        words.sort(key=lambda w: w[7])
        if len(words) > _MAX_LABEL_LINE_WORDS:
            continue  # a sentence that mentions the fields, not a label
        for a, b in pairwise(words):
            name = _LABELS.get((_norm(a[4]), _norm(b[4])))
            if name is None or name in fields or a[1] > 0.6 * height:
                continue
            label = (float(a[0]), float(min(a[1], b[1])), float(b[2]), float(max(a[3], b[3])))
            base = label[3] - BASELINE_FRAC * (label[3] - label[1])
            found = _box_for_label(label, base, rects, name)
            if found is not None:
                fields[name] = found
    return [fields[k] for k in ("name", "centre_number", "candidate_number") if k in fields]


def _box_for_label(label: Rect, base: float, rects: Sequence[Rect], name: str) -> _Field | None:
    lh = label[3] - label[1]
    mid = (label[1] + label[3]) / 2
    right = [
        r for r in rects
        if r[0] >= label[2] - 2 and r[0] - label[2] <= 120 and r[1] - 4 <= mid <= r[3] + 4
    ]  # fmt: skip
    if right:
        box = min(right, key=lambda r: r[0] - label[2])
        return _Field(name, _inset(box, 2.0), None)
    inside = [
        r
        for r in rects
        if r[0] < label[0] and r[2] > label[2] and r[1] < label[1] and r[3] > label[3]
    ]
    if inside:
        box = min(inside, key=lambda r: (r[2] - r[0]) * (r[3] - r[1]))
        zone = (
            label[2] + 8.0,
            max(box[1] + 2.0, label[1] - 12.0),
            box[2] - 4.0,
            min(box[3] - 2.0, label[3] + 6.0),
        )
        if zone[2] - zone[0] >= 40 and zone[3] - zone[1] >= max(12.0, lh):
            return _Field(name, zone, base)
        return None
    below = [
        r for r in rects
        if 0 <= r[1] - label[3] <= 40
        and min(r[2], label[2]) - max(r[0], label[0]) >= 0.5 * (label[2] - label[0])
    ]  # fmt: skip
    if below:
        box = min(below, key=lambda r: r[1] - label[3])
        return _Field(name, _inset(box, 2.0), None)
    return None


def _inset(r: Rect, d: float) -> Rect:
    return (r[0] + d, r[1] + d, r[2] - d, r[3] - d)


def _geometry_fields(
    page: pymupdf.Page, rects: Sequence[Rect], verticals: Sequence[tuple[float, float, float]]
) -> list[_Field]:
    """2024-style covers draw the labels as outlines, so only the boxes are found.

    Requires the whole pattern: one wide name box, then exactly two cell boxes (three or more
    cells separated by vertical rules) below it; the left one is the centre number, the right one
    the candidate number. Anything else is not guessed at.
    """
    height = page.rect.height
    upper = [
        r
        for r in rects
        if 0.05 * height <= r[1] and r[3] <= 0.45 * height and 18 <= r[3] - r[1] <= 60
    ]
    names = [r for r in upper if r[2] - r[0] >= 250]
    if len(names) != 1:
        return []
    name = names[0]
    cell_boxes: list[tuple[Rect, tuple[Rect, ...]]] = []
    for r in upper:
        if r is name or not 60 <= r[2] - r[0] <= 200 or not 0 <= r[1] - name[3] <= 80:
            continue
        xs = sorted(
            x for x, y0, y1 in verticals
            if r[0] + 2 < x < r[2] - 2 and y0 <= r[1] + 2 and y1 >= r[3] - 2
        )  # fmt: skip
        if len(xs) < 2:
            continue
        edges = [r[0], *xs, r[2]]
        cells = tuple((edges[i], r[1], edges[i + 1], r[3]) for i in range(len(edges) - 1))
        cell_boxes.append((r, cells))
    if len(cell_boxes) != 2:
        return []
    cell_boxes.sort(key=lambda c: c[0][0])
    (centre, centre_cells), (cand, cand_cells) = cell_boxes
    return [
        _Field("name", _inset(name, 2.0), None),
        _Field("centre_number", centre, None, centre_cells),
        _Field("candidate_number", cand, None, cand_cells),
    ]


def _write_name(
    arr: np.ndarray,
    field: _Field,
    text: str,
    *,
    dpi: float,
    persona: hw_persona.WriterPersona,
    seed: int,
    g: np.random.Generator,
) -> bool:
    x0, y0, _x1, y1 = field.rect
    xh = _xh_pt(persona)
    baseline = field.baseline if field.baseline is not None else (y0 + y1) / 2 + 0.5 * xh
    x_start = x0 + 3.0 + float(g.uniform(0.0, 6.0))
    words = text.split()
    for attempt, k in enumerate(range(len(words), 0, -1)):
        done = _write_pieces(
            arr,
            dpi=dpi,
            rect=field.rect,
            baseline=baseline,
            x_start=x_start,
            pieces=[(" ".join(words[:k]), None)],
            persona=persona,
            seed=seed_int(seed, "name", attempt),
        )
        if done is not None:
            return True
    return False


def _write_number(
    arr: np.ndarray,
    field: _Field,
    digits: str,
    *,
    dpi: float,
    persona: hw_persona.WriterPersona,
    seed: int,
    g: np.random.Generator,
) -> bool:
    xh = _xh_pt(persona)
    if field.cells and len(field.cells) == len(digits):
        ok = True
        for i, (cell, digit) in enumerate(zip(field.cells, digits, strict=True)):
            box = _inset(cell, 1.5)
            width = box[2] - box[0]
            x_start = box[0] + max(0.5, (width - 0.9 * xh) / 2.0) + float(g.uniform(-1.0, 1.0))
            baseline = (box[1] + box[3]) / 2 + 0.55 * xh + float(g.uniform(-1.0, 1.0))
            done = _write_pieces(
                arr, dpi=dpi, rect=box, baseline=baseline, x_start=x_start, pieces=[(digit, None)],
                persona=persona, seed=seed_int(seed, "digit", i),
            )  # fmt: skip
            ok &= done is not None
        return ok
    box = field.rect
    baseline = (box[1] + box[3]) / 2 + 0.5 * xh
    done = _write_pieces(
        arr,
        dpi=dpi,
        rect=box,
        baseline=baseline,
        x_start=box[0] + 3.0 + float(g.uniform(0.0, 4.0)),
        pieces=[(digits, None)],
        persona=persona,
        seed=seed_int(seed, "number"),
    )
    return done is not None


def _pick(options: Sequence[str], g: np.random.Generator) -> str:
    return options[int(g.integers(len(options)))]


def cover_ink(pdf: bytes, *, dpi: int, split: str, seed: int) -> InkLayer:
    """Fill the candidate name and number boxes of page 1 with made-up values.

    Boxes are found from the printed label words (``Candidate name``, ``Centre number``,
    ``Candidate number``) and the rectangles around them. Covers whose labels are drawn outlines
    are found from the box pattern alone. When no box is found the layer is empty and the truth is
    exactly ``{"filled": False}``: nothing is guessed.
    """
    _check_common(split, dpi)
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        page = doc[0]
        wpx, hpx = _page_size(page, dpi)
        rects, verticals = _stroked_rects(page)
        fields = _label_fields(page, rects)
        route = "labels"
        if not fields:
            fields = _geometry_fields(page, rects, verticals)
            route = "geometry"
    finally:
        doc.close()
    arr = np.zeros((hpx, wpx, 4), np.uint8)
    if not fields:
        return InkLayer(Image.fromarray(arr, "RGBA"), {"filled": False})
    persona = split_persona(split, seed)
    g = rng("theory_ink", "cover", seed)
    values = {
        "name": f"{_pick(FIRST_NAMES, g)} {_pick(LAST_NAMES, g)}",
        "candidate_number": f"{int(g.integers(1000, 10000))}",
        "centre_number": f"{int(g.integers(10000, 100000))}",
    }
    strings: dict[str, str] = {}
    boxes: list[dict[str, Any]] = []
    for field in fields:
        fg = rng("theory_ink", "cover", seed, field.name)
        fseed = seed_int(seed, "theory_ink", "cover", field.name)
        if field.name == "name":
            ok = _write_name(arr, field, values["name"], dpi=dpi, persona=persona, seed=fseed, g=fg)
        else:
            ok = _write_number(
                arr, field, values[field.name], dpi=dpi, persona=persona, seed=fseed, g=fg
            )
        boxes.append(
            {
                "field": field.name,
                "rect": list(field.rect),
                "cells": len(field.cells),
                "written": ok,
            }
        )
        if ok:
            strings[field.name] = values[field.name]
    if not strings:
        return InkLayer(Image.fromarray(np.zeros_like(arr), "RGBA"), {"filled": False})
    truth = {
        "schema": SCHEMA,
        "filled": True,
        "route": route,
        "dpi": dpi,
        "split": split,
        "seed": seed,
        "persona": asdict(persona),
        "fonts_used": sorted({persona.primary_font, persona.secondary_font}),
        "boxes": boxes,
        "strings": strings,
    }
    return InkLayer(Image.fromarray(arr, "RGBA"), jsonable(truth))


# ------------------------------------------------------------------------------- composite


def composite(page: Image.Image, layer: InkLayer) -> Image.Image:
    """``layer`` composited onto ``page`` (RGB, same size); alpha 0 leaves a pixel untouched."""
    if page.size != layer.image.size:
        raise ValueError(f"page size {page.size} differs from layer size {layer.image.size}")
    return Image.alpha_composite(page.convert("RGBA"), layer.image).convert("RGB")


__all__ = [
    "ANSWER_PHRASES",
    "FOOTER_NOTES",
    "SPLIT_FAMILIES",
    "WORKING_BLOCKS",
    "WORKING_BLOCKS_FLAT",
    "InkLayer",
    "Region",
    "composite",
    "cover_ink",
    "find_regions",
    "footer_note_probability",
    "ink_layer",
    "split_persona",
]
