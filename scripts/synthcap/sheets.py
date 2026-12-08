"""Answer-sheet families and hard negatives for the synthcap reader tests (plan section 2.6).

Owner decision 119: a Physics 0625 Paper 2 candidate circles answers on the question paper, so
there is no separate answer sheet in the main case. These sheets exist only to produce "separate
answer sheet" captures the reader must recognise and REFUSE (``answer_sheet_unsupported``), and
look-alike pages it must not call a sheet (``not_sheet``).

Four sheet families, each blank / partly filled / filled, in pencil or pen:

1. Specimen B (Cambridge "Supplementary Multiple-Choice Answer Sheet, Form 2A") as printed,
   options A-H; only A-D is ever shaded, as 0625 would use it.
2. Specimen B with columns E-H removed (our guess at the pre-printed 0625 sheet).
3. Specimen A (Cambridge International Languages CAS, MS4), 37 questions in six blocks.
4. A sheet drawn from scratch: two columns of equal ovals, 40 questions, A-D.

The two specimens are untrusted PDFs that are not in the repo: they are checked against a
SHA-256 before use and opened with PyMuPDF only, from the verified bytes. Nothing here imports
``lemely``, calls a model, or writes to disk.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

from .common import SCHEMA, jsonable, prng, rng

if TYPE_CHECKING:
    import random

_RGB = tuple[float, float, float]
Fill = Literal["blank", "partial", "filled"]
Pen = Literal["pencil", "pen"]

FILLS: tuple[str, ...] = ("blank", "partial", "filled")
PENS: tuple[str, ...] = ("pencil", "pen")

FAMILY_NAMES: dict[int, str] = {
    1: "specimen_b_as_printed",
    2: "specimen_b_a_to_d",
    3: "specimen_a",
    4: "drawn_grid",
}
HARD_NEGATIVE_KINDS: tuple[str, ...] = (
    "circled_letters_column",
    "data_table",
    "graph_paper",
    "lined_notebook",
)

EXPECTED_SHEET_OUTCOME = "answer_sheet_unsupported"
EXPECTED_NEGATIVE_OUTCOME = "not_sheet"

_SPECIMEN_ROOT = Path.home() / ".cache" / "lemely-synth" / "scratch" / "synthcap"
SPECIMEN_PATHS: dict[str, Path] = {
    "specimen_a": _SPECIMEN_ROOT / "specimen" / "specimen.pdf",
    "specimen_b": _SPECIMEN_ROOT / "specimen-form2a" / "specimen.pdf",
}
SPECIMEN_SHA256: dict[str, str] = {
    "specimen_a": "9e13f9c0157ed8addb325513aac842749277d287cae1b0646f197574ba85326e",
    "specimen_b": "0e0156de5eca0d144805628d3bd0f3e8e54d7643d52bb6a3d58bda59596bacdc",
}
_SPECIMEN_ROWS = {"specimen_a": 37, "specimen_b": 40}
_FAMILY_SPECIMEN = {1: "specimen_b", 2: "specimen_b", 3: "specimen_a"}
_LAYOUT_SOURCE = {1: "specimen_b", 2: "specimen_b", 3: "specimen_a", 4: "drawn"}
_UNCALIBRATED = {1: False, 2: True, 3: False, 4: True}
CALIBRATION_NOTES: dict[int, str] = {
    1: (
        "real Cambridge layout, printed A-H; stays provisional until the recogniser agrees "
        "on blank and filled captures"
    ),
    2: "guess (G): Specimen B with E-H removed; the pre-printed 0625 sheet is not public",
    3: (
        "real Cambridge layout (Languages MS4); stays provisional until the recogniser agrees "
        "on blank and filled captures"
    ),
    4: "guess (G): a drawn two-column grid of equal ovals, 40 questions, A-D",
}
_ANSWER_LETTERS = {
    1: "ABCD",
    2: "ABCD",
    3: None,
    4: "ABCD",
}  # None: every printed option of the row

# Both specimens print every option as a 10.3 x 2.3 pt white bar under an orange letter.
_BAR_W, _BAR_H, _BAR_TOL = 10.3, 2.3, 0.3

A4_PT = (595.276, 841.89)

# The student's shading may spill past the printed lozenge a little: each side, drawn per mark
# in [0, OVERSHOOT_MAX_PT]. The gap between neighbouring bars on the specimens is ~3.7 pt.
OVERSHOOT_MAX_PT = 1.5  # guess (G): a hurried shader overshoots by about half a bar height
PARTIAL_SHARE = (0.30, 0.70)  # share of rows shaded in a "partial" sheet (plan section 2.6)
# Stroke width and darkness of the two media, relative to the page.
PENCIL_WIDTH_PT = 1.5  # guess (G): a soft (B/HB) pencil tip
PEN_WIDTH_PT = 1.0  # guess (G): a ballpoint tip
PENCIL_GREY = (58, 92)  # guess (G): graphite grey level range per sheet
PENCIL_STROKE_ALPHA = (0.78, 1.0)  # guess (G): pressure varies per stroke
PENCIL_GRAIN_MIN = 0.80  # guess (G): paper grain leaves a pencil mark 80-100% dense
PEN_BLUE_SHARE = 0.7  # guess (G): most pens are blue, the rest black


class SpecimenError(RuntimeError):
    """A specimen PDF is missing, altered, or does not have the expected layout."""


@dataclass(frozen=True)
class SheetImage:
    image: Image.Image
    truth: dict[str, Any]


# --------------------------------------------------------------------------- specimens


def _load_specimen(key: str) -> pymupdf.Document:
    path = SPECIMEN_PATHS[key]
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise SpecimenError(f"specimen {key} not found at {path}: {exc}") from exc
    digest = hashlib.sha256(data).hexdigest()
    if digest != SPECIMEN_SHA256[key]:
        raise SpecimenError(
            f"specimen {key} at {path} has SHA-256 {digest}, expected {SPECIMEN_SHA256[key]}"
        )
    return pymupdf.open(stream=data, filetype="pdf")


def _specimen_cells(page: pymupdf.Page, key: str) -> list[dict[str, Any]]:
    """Every answer option on a specimen page: question, letter, bar box in points."""
    bars = []
    for drawing in page.get_drawings():
        rect, fill = drawing["rect"], drawing.get("fill")
        if (
            fill is not None
            and min(fill) > 0.99
            and abs(rect.width - _BAR_W) < _BAR_TOL
            and abs(rect.height - _BAR_H) < _BAR_TOL
        ):
            bars.append(rect)
    words = page.get_text("words")
    letters = [w for w in words if len(w[4]) == 1 and w[4] in "ABCDEFGH"]
    numbers = [w for w in words if w[4].isdigit()]
    cells: list[dict[str, Any]] = []
    for bar in bars:
        centre = (bar.x0 + bar.x1) / 2
        near = [
            w
            for w in letters
            if abs((w[0] + w[2]) / 2 - centre) < 3.0 and -3.0 <= bar.y0 - w[3] <= 4.0
        ]
        if not near:
            raise SpecimenError(f"{key}: no letter above the bar at {tuple(bar)}")
        letter = min(near, key=lambda w: abs(bar.y0 - w[3]))
        y_mid = (letter[1] + letter[3]) / 2
        left = [w for w in numbers if w[2] < bar.x0 - 2 and abs((w[1] + w[3]) / 2 - y_mid) < 6.0]
        if not left:
            raise SpecimenError(f"{key}: no question number left of the bar at {tuple(bar)}")
        number = max(left, key=lambda w: w[2])
        cells.append(
            {
                "question": int(number[4]),
                "letter": letter[4],
                "box": (bar.x0, bar.y0, bar.x1, bar.y1),
                "shape": "bar",
            }
        )
    cells.sort(key=lambda c: (c["question"], c["box"][0]))
    rows = sorted({c["question"] for c in cells})
    if rows != list(range(1, _SPECIMEN_ROWS[key] + 1)):
        raise SpecimenError(f"{key}: expected questions 1..{_SPECIMEN_ROWS[key]}, found {rows}")
    for q in rows:
        text = "".join(c["letter"] for c in cells if c["question"] == q)
        if text != "ABCDEFGH"[: len(text)]:
            raise SpecimenError(f"{key}: question {q} has options {text!r}")
    return cells


def _remove_options(page: pymupdf.Page, cells: list[dict[str, Any]], letters: str) -> None:
    """Remove the printed letter and bar of every option in ``letters``: grid and worked example."""
    rects = []
    for cell in cells:
        if cell["letter"] in letters:
            x0, y0, x1, y1 = cell["box"]
            # The letter sits ~14 pt above its bar; 1 pt sideways stays clear of the neighbours.
            rects.append(pymupdf.Rect(x0 - 1.0, y0 - 15.0, x1 + 1.0, y1 + 0.7))
    # The instructions panel shows a smaller example row ("1 A B C D E F G H", 8.2 x 1.9 pt bars)
    # left of the answer grid, which starts at ~237 pt.
    left_of_grid = 200.0
    small_bars = [
        d["rect"]
        for d in page.get_drawings()
        if abs(d["rect"].width - 8.2) < 0.4 and abs(d["rect"].height - 1.9) < 0.3
    ]
    for word in page.get_text("words"):
        if word[4] in letters and len(word[4]) == 1 and word[2] < left_of_grid:
            centre = (word[0] + word[2]) / 2
            for bar in small_bars:
                if abs((bar.x0 + bar.x1) / 2 - centre) < 3.0 and -3.0 <= bar.y0 - word[3] < 4.0:
                    rects.append(
                        pymupdf.Rect(bar.x0 - 0.8, word[1] - 0.3, bar.x1 + 0.8, bar.y1 + 0.5)
                    )
    for rect in rects:
        page.add_redact_annot(rect, fill=False)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )


# --------------------------------------------------------------------------- family 4 (drawn)


def _draw_grid_page() -> tuple[pymupdf.Document, list[dict[str, Any]]]:
    doc = pymupdf.open()
    page = doc.new_page(width=A4_PT[0], height=A4_PT[1])
    shape = page.new_shape()  # one commit: per-call drawing is quadratic in page content
    ink = (0.15, 0.15, 0.15)
    shape.insert_text((62, 70), "ANSWER SHEET", fontsize=20, fontname="hebo", color=ink)
    for label, x0, x1 in (("Name", 62, 330), ("Date", 360, 530)):
        shape.draw_line((x0 + 36, 108), (x1, 108))
        shape.finish(color=ink, width=0.6)
        shape.insert_text((x0, 105), label, fontsize=10, fontname="helv", color=ink)
    shape.insert_text(
        (62, 150), "Shade ONE oval for each question.", fontsize=10, fontname="helv", color=ink
    )
    cells: list[dict[str, Any]] = []
    oval_w, oval_h = 26.0, 15.0
    for col in range(2):
        x_base = 62.0 + col * 262.0
        for row in range(20):
            question = col * 20 + row + 1
            y = 190.0 + row * 29.0
            shape.insert_text(
                (x_base, y + 11), f"{question}", fontsize=11, fontname="hebo", color=ink
            )
            for i, letter in enumerate("ABCD"):
                x = x_base + 34.0 + i * 44.0
                rect = pymupdf.Rect(x, y, x + oval_w, y + oval_h)
                shape.draw_oval(rect)
                shape.finish(color=(0.25, 0.25, 0.25), width=0.7)
                half = pymupdf.get_text_length(letter, fontname="helv", fontsize=8) / 2
                shape.insert_text(
                    (x + oval_w / 2 - half, y + oval_h / 2 + 2.8),
                    letter,
                    fontsize=8,
                    fontname="helv",
                    color=(0.45, 0.45, 0.45),
                )
                cells.append(
                    {
                        "question": question,
                        "letter": letter,
                        "box": (rect.x0, rect.y0, rect.x1, rect.y1),
                        "shape": "oval",
                    }
                )
    shape.commit()
    return doc, cells


# --------------------------------------------------------------------------- layout


def _build(family: int) -> tuple[pymupdf.Document, list[dict[str, Any]]]:
    """The page for ``family`` and every option cell on it (box in points)."""
    if family not in FAMILY_NAMES:
        raise ValueError(f"unknown family {family!r}; expected one of {sorted(FAMILY_NAMES)}")
    if family == 4:
        return _draw_grid_page()
    key = _FAMILY_SPECIMEN[family]
    doc = _load_specimen(key)
    cells = _specimen_cells(doc[0], key)
    if family == 2:
        _remove_options(doc[0], cells, "EFGH")
        cells = [c for c in cells if c["letter"] in "ABCD"]
    return doc, cells


def _to_image(page: pymupdf.Page, dpi: int) -> Image.Image:
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    if pix.stride != pix.width * 3:  # pragma: no cover - PyMuPDF packs RGB rows tightly
        raise RuntimeError("unexpected pixmap stride")
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def page_size_pt(family: int) -> tuple[float, float]:
    """Page width and height in points of ``family``."""
    doc, _ = _build(family)
    rect = doc[0].rect
    return float(rect.width), float(rect.height)


def option_cells(family: int, *, dpi: int = 300) -> list[dict[str, Any]]:
    """Every printed option of ``family``: question, letter, shape and ``box_px`` (at ``dpi``)."""
    _, cells = _build(family)
    scale = dpi / 72.0
    return [
        {
            "question": c["question"],
            "letter": c["letter"],
            "shape": c["shape"],
            "box_px": [v * scale for v in c["box"]],
        }
        for c in cells
    ]


# --------------------------------------------------------------------------- shading


def _ink_rgb(pen: str, seed: int) -> tuple[int, int, int]:
    r = rng(seed, "sheets", "ink", pen)
    if pen == "pencil":
        g = int(r.integers(PENCIL_GREY[0], PENCIL_GREY[1] + 1))
        return (g, g, min(255, g + 4))
    if r.random() < PEN_BLUE_SHARE:
        return (int(r.integers(10, 36)), int(r.integers(20, 46)), int(r.integers(90, 131)))
    k = int(r.integers(15, 36))
    return (k, k, k + 3)


def _choose_marks(
    family: int, cells: list[dict[str, Any]], fill: str, pen: str, seed: int, scale: float
) -> list[dict[str, Any]]:
    """The shaded option of each shaded row. Letters depend on (seed, family) only."""
    by_q: dict[int, list[dict[str, Any]]] = {}
    for c in cells:
        by_q.setdefault(c["question"], []).append(c)
    questions = sorted(by_q)
    n = len(questions)
    draws = rng(seed, "sheets", "letters", family).integers(0, 2**31, size=n)
    allowed_all = _ANSWER_LETTERS[family]
    chosen: dict[int, dict[str, Any]] = {}
    for q, d in zip(questions, draws, strict=True):
        options = [c for c in by_q[q] if allowed_all is None or c["letter"] in allowed_all]
        chosen[q] = options[int(d) % len(options)]
    if fill == "blank":
        rows: list[int] = []
    elif fill == "filled":
        rows = questions
    else:
        rr = rng(seed, "sheets", "rows", family, fill)
        k = round(rr.uniform(*PARTIAL_SHARE) * n)
        k = min(max(k, 1), n - 1)
        rows = sorted(questions[i] for i in rr.choice(n, size=k, replace=False))
    marks = []
    for q in rows:
        cell = chosen[q]
        x0, y0, x1, y1 = (v * scale for v in cell["box"])
        mr = rng(seed, "sheets", "mark", family, pen, q)
        left, top, right, bottom = (mr.uniform(0.0, OVERSHOOT_MAX_PT) * scale for _ in range(4))
        marks.append(
            {
                "question": q,
                "letter": cell["letter"],
                "shape": cell["shape"],
                "box_px": [x0, y0, x1, y1],
                "ink_box_px": [x0 - left, y0 - top, x1 + right, y1 + bottom],
            }
        )
    return marks


def _stroke_mask(
    mark: dict[str, Any], pen: str, seed: int, family: int, scale: float
) -> tuple[np.ndarray, int, int]:
    """Ink coverage (0..1) over a crop of the page for one shaded lozenge, and the crop origin."""
    x0, y0, x1, y1 = mark["ink_box_px"]
    ox, oy = math.floor(x0) - 1, math.floor(y0) - 1
    w, h = math.ceil(x1) + 1 - ox, math.ceil(y1) + 1 - oy
    r = rng(seed, "sheets", "stroke", family, pen, mark["question"])
    nib = (PENCIL_WIDTH_PT if pen == "pencil" else PEN_WIDTH_PT) * scale
    # Horizontal back-and-forth passes, a little crooked, each with its own pressure.
    lx0, ly0, lx1, ly1 = x0 - ox, y0 - oy, x1 - ox, y1 - oy
    passes = max(2, math.ceil((ly1 - ly0) / (0.7 * nib)))
    ys = np.linspace(ly0 + nib / 2, ly1 - nib / 2, passes) if ly1 - ly0 > nib else [(ly0 + ly1) / 2]
    canvas = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(canvas)
    for i, y in enumerate(ys):
        a, b = lx0 + r.uniform(0, nib * 0.3), lx1 - r.uniform(0, nib * 0.3)
        if i % 2:
            a, b = b, a
        mid = (a + b) / 2
        pts = [
            (a, y + r.uniform(-0.3, 0.3) * nib),
            (mid, y + r.uniform(-0.3, 0.3) * nib),
            (b, y + r.uniform(-0.3, 0.3) * nib),
        ]
        alpha = r.uniform(*PENCIL_STROKE_ALPHA) if pen == "pencil" else r.uniform(0.9, 1.0)
        draw.line(pts, fill=int(255 * alpha), width=max(1, round(nib)), joint="curve")
    cov = np.asarray(canvas, dtype=np.float32) / 255.0
    grain_min = PENCIL_GRAIN_MIN if pen == "pencil" else 0.93
    cov *= grain_min + (1.0 - grain_min) * r.random((h, w), dtype=np.float32)
    clip = Image.new("L", (w, h), 0)
    box = [lx0, ly0, lx1, ly1]
    if mark["shape"] == "oval":
        ImageDraw.Draw(clip).ellipse(box, fill=255)
    else:
        ImageDraw.Draw(clip).rectangle(box, fill=255)
    cov *= np.asarray(clip, dtype=np.float32) / 255.0
    return cov, ox, oy


def _apply_marks(
    image: Image.Image,
    marks: list[dict[str, Any]],
    pen: str,
    ink: tuple[int, int, int],
    seed: int,
    family: int,
    scale: float,
) -> Image.Image:
    """Multiply the shading into the page (ink darkens print rather than hiding it)."""
    if not marks:
        return image
    page = np.asarray(image, dtype=np.float32).copy()
    height, width = page.shape[:2]
    factor = 1.0 - np.asarray(ink, dtype=np.float32) / 255.0
    for mark in marks:
        cov, ox, oy = _stroke_mask(mark, pen, seed, family, scale)
        ch, cw = cov.shape
        x_lo, y_lo = max(ox, 0), max(oy, 0)
        x_hi, y_hi = min(ox + cw, width), min(oy + ch, height)
        if x_hi <= x_lo or y_hi <= y_lo:
            continue
        sub = cov[y_lo - oy : y_hi - oy, x_lo - ox : x_hi - ox, None]
        region = page[y_lo:y_hi, x_lo:x_hi]
        page[y_lo:y_hi, x_lo:x_hi] = region * (1.0 - sub * factor)
    return Image.fromarray(np.clip(np.rint(page), 0, 255).astype(np.uint8), "RGB")


def render_sheet(family: int, fill: Fill, pen: Pen, seed: int, *, dpi: int = 300) -> SheetImage:
    """One answer-sheet capture: the printed sheet at ``dpi`` with one option shaded per row."""
    if family not in FAMILY_NAMES:
        raise ValueError(f"unknown family {family!r}; expected one of {sorted(FAMILY_NAMES)}")
    if fill not in FILLS:
        raise ValueError(f"unknown fill {fill!r}; expected one of {FILLS}")
    if pen not in PENS:
        raise ValueError(f"unknown pen {pen!r}; expected one of {PENS}")
    doc, cells = _build(family)
    page = doc[0]
    image = _to_image(page, dpi)
    scale = dpi / 72.0
    marks = _choose_marks(family, cells, fill, pen, seed, scale)
    ink = _ink_rgb(pen, seed)
    image = _apply_marks(image, marks, pen, ink, seed, family, scale)
    rows = len({c["question"] for c in cells})
    options = {
        q: "".join(c["letter"] for c in cells if c["question"] == q) for q in range(1, rows + 1)
    }
    key = _FAMILY_SPECIMEN.get(family)
    truth = {
        "schema": SCHEMA,
        "kind": "answer_sheet",
        "family": family,
        "family_name": FAMILY_NAMES[family],
        "layout_source": _LAYOUT_SOURCE[family],
        "uncalibrated": _UNCALIBRATED[family],
        "calibration_note": CALIBRATION_NOTES[family],
        "specimen_sha256": SPECIMEN_SHA256[key] if key else None,
        "fill": fill,
        "pen": pen,
        "pen_rgb": list(ink),
        "seed": seed,
        "dpi": dpi,
        "image_size_px": [image.width, image.height],
        "rows": rows,
        "columns": max(len(v) for v in options.values()),
        "options_per_row": [len(options[q]) for q in range(1, rows + 1)],
        "shaded_rows": len(marks),
        "answers": [
            {
                "question": m["question"],
                "letter": m["letter"],
                "box_px": m["box_px"],
                "ink_box_px": m["ink_box_px"],
            }
            for m in marks
        ],
        "expected_sheet": True,
        "expected_reader_outcome": EXPECTED_SHEET_OUTCOME,
    }
    return SheetImage(image=image, truth=jsonable(truth))


# --------------------------------------------------------------------------- hard negatives

_WORDS = [
    "the",
    "force",
    "acts",
    "on",
    "a",
    "body",
    "of",
    "mass",
    "moving",
    "along",
    "a",
    "straight",
    "line",
    "with",
    "constant",
    "speed",
    "while",
    "the",
    "temperature",
    "of",
    "the",
    "liquid",
    "rises",
    "as",
    "thermal",
    "energy",
    "is",
    "transferred",
    "through",
    "the",
    "metal",
    "rod",
    "from",
    "the",
    "hot",
    "end",
    "to",
    "the",
    "cold",
    "end",
    "and",
    "the",
    "current",
    "in",
    "the",
    "circuit",
    "is",
    "measured",
    "by",
    "an",
    "ammeter",
    "connected",
    "in",
    "series",
    "with",
    "the",
    "resistor",
    "and",
    "the",
    "lamp",
]
_HEADERS = (
    "t / s",
    "v / m/s",
    "s / m",
    "I / A",
    "V / V",
    "T / K",
    "m / kg",
    "R / ohm",
    "p / Pa",
    "h / cm",
)
_MM = 72.0 / 25.4


def _sentence(rnd: random.Random, lo: int = 6, hi: int = 11) -> str:
    words = [rnd.choice(_WORDS) for _ in range(rnd.randint(lo, hi))]
    return " ".join(words).capitalize() + "."


def _pen_color(pen: str, seed: int) -> _RGB:
    r, g, b = _ink_rgb(pen, seed)
    return (r / 255.0, g / 255.0, b / 255.0)


def _stroke(
    shape: pymupdf.Shape, points: list[tuple[float, float]], color: _RGB, width: float
) -> None:
    """One open polyline (or a single segment) on ``shape``."""
    shape.draw_polyline(points)
    shape.finish(color=color, width=width, closePath=False)


def _hand_circle(
    shape: pymupdf.Shape,
    rnd: random.Random,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    color: _RGB,
    width: float,
) -> None:
    """A wobbly, slightly overlapping loop around (cx, cy): what a student's ring looks like."""
    steps = 30
    start = rnd.uniform(0, 2 * math.pi)
    turns = 1.0 + rnd.uniform(0.04, 0.16)
    pts = []
    for k in range(steps + 1):
        t = start + turns * 2 * math.pi * k / steps
        r_jit = 1.0 + rnd.uniform(-0.07, 0.07) + 0.12 * k / steps
        pts.append((cx + rx * r_jit * math.cos(t), cy + ry * r_jit * math.sin(t)))
    _stroke(shape, pts, color, width)


def _neg_circled_letters(
    shape: pymupdf.Shape, rnd: random.Random, pen: str, seed: int
) -> dict[str, Any]:
    ink = (0.13, 0.13, 0.13)
    color = _pen_color(pen, seed)
    shape.insert_text(
        (70, 56), "Physics Paper 2 Multiple Choice", fontsize=13, fontname="hebo", color=ink
    )
    count = 0
    y = 96.0
    while y < 790:
        letter = rnd.choice("ABCD")
        shape.insert_text((38, y + 4), letter, fontsize=12, fontname="helv", color=ink)
        _hand_circle(
            shape, rnd, 42.0, y, 11.0 + rnd.uniform(-1, 1), 10.0 + rnd.uniform(-1, 1), color, 1.1
        )
        shape.insert_text(
            (82, y - 6), f"{count + 1}  {_sentence(rnd)}", fontsize=10, fontname="helv", color=ink
        )
        shape.insert_text(
            (82, y + 8), _sentence(rnd, 5, 9), fontsize=10, fontname="helv", color=ink
        )
        shape.insert_text(
            (82, y + 22), _sentence(rnd, 4, 8), fontsize=10, fontname="helv", color=ink
        )
        count += 1
        y += 48.0
    return {"circled": count}


def _neg_data_table(
    shape: pymupdf.Shape, rnd: random.Random, pen: str, seed: int
) -> dict[str, Any]:
    ink = (0.13, 0.13, 0.13)
    cols, rows = rnd.randint(4, 6), rnd.randint(10, 16)
    heads = rnd.sample(_HEADERS, cols)
    shape.insert_text(
        (60, 70), "Table 3.2  Results of the experiment", fontsize=12, fontname="hebo", color=ink
    )
    x0, y0, cw, rh = 60.0, 100.0, (A4_PT[0] - 120.0) / cols, 26.0
    for i in range(rows + 2):
        thick = i in (0, 1, rows + 1)
        _stroke(
            shape, [(x0, y0 + i * rh), (x0 + cols * cw, y0 + i * rh)], ink, 1.2 if thick else 0.6
        )
    for j in range(cols + 1):
        _stroke(shape, [(x0 + j * cw, y0), (x0 + j * cw, y0 + (rows + 1) * rh)], ink, 0.8)
    for j, head in enumerate(heads):
        shape.insert_text((x0 + j * cw + 8, y0 + 17), head, fontsize=10, fontname="hebo", color=ink)
    for i in range(rows):
        for j in range(cols):
            value = f"{rnd.uniform(0.1, 99.0):.{rnd.choice((0, 1, 2, 3))}f}"
            shape.insert_text(
                (x0 + j * cw + 8, y0 + (i + 1) * rh + 17),
                value,
                fontsize=10,
                fontname="helv",
                color=ink,
            )
    return {"rows": rows, "columns": cols, "headers": heads}


def _neg_graph_paper(
    shape: pymupdf.Shape, rnd: random.Random, pen: str, seed: int
) -> dict[str, Any]:
    # (colour, width) of the 1 mm, 5 mm and 10 mm lines, light to dark.
    styles = (((0.80, 0.91, 0.80), 0.25), ((0.62, 0.81, 0.62), 0.45), ((0.42, 0.68, 0.42), 0.8))
    w_mm, h_mm = int(A4_PT[0] / _MM), int(A4_PT[1] / _MM)
    for level, (color, width) in enumerate(styles):
        for i in range(max(w_mm, h_mm) + 1):
            tier = 2 if i % 10 == 0 else 1 if i % 5 == 0 else 0
            if tier != level:
                continue
            if i <= w_mm:
                shape.draw_line((i * _MM, 0), (i * _MM, A4_PT[1]))
            if i <= h_mm:
                shape.draw_line((0, i * _MM), (A4_PT[0], i * _MM))
        shape.finish(color=color, width=width, closePath=False)
    # A few plotted points, as a student's graph would have.
    color = _pen_color(pen, seed)
    x, y = 60.0 + rnd.uniform(0, 30), 700.0 - rnd.uniform(0, 30)
    points = 0
    while x < 520 and y > 200:
        _stroke(shape, [(x - 3, y - 3), (x + 3, y + 3)], color, 1.0)
        _stroke(shape, [(x - 3, y + 3), (x + 3, y - 3)], color, 1.0)
        points += 1
        x += rnd.uniform(40, 70)
        y -= rnd.uniform(25, 55)
    return {"grid_mm": [w_mm, h_mm], "points": points}


def _neg_lined_notebook(
    shape: pymupdf.Shape, rnd: random.Random, pen: str, seed: int
) -> dict[str, Any]:
    color = _pen_color(pen, seed)
    pitch, top, margin = 8.0 * _MM, 96.0, 72.0
    rules = 0
    y = top
    while y < A4_PT[1] - 40:
        _stroke(shape, [(0, y), (A4_PT[0], y)], (0.62, 0.74, 0.90), 0.6)
        rules += 1
        y += pitch
    _stroke(shape, [(margin, 0), (margin, A4_PT[1])], (0.86, 0.35, 0.35), 0.9)
    for r in range(rules - 1):
        if rnd.random() > 0.72:
            continue
        base = top + (r + 1) * pitch - 3.0
        x = margin + 10.0
        end = A4_PT[0] - 40.0 - rnd.uniform(0, 140)
        while x < end:  # one jittered squiggle per "word"
            length = rnd.uniform(14, 52)
            pts = [
                (
                    x + k * 2.5,
                    base - abs(math.sin(k * 1.3 + rnd.uniform(0, 1))) * rnd.uniform(2.0, 9.0),
                )
                for k in range(int(length / 2.5) + 2)
            ]
            _stroke(shape, pts, color, rnd.uniform(0.7, 1.1))
            x += length + rnd.uniform(5, 11)
    return {"rules": rules, "margin_x_pt": margin}


_NEGATIVES = {
    "circled_letters_column": _neg_circled_letters,
    "data_table": _neg_data_table,
    "graph_paper": _neg_graph_paper,
    "lined_notebook": _neg_lined_notebook,
}


def hard_negative(kind: str, seed: int, *, dpi: int = 300) -> SheetImage:
    """A page that looks a little like an answer sheet but is not one (expected ``not_sheet``)."""
    if kind not in _NEGATIVES:
        raise ValueError(f"unknown kind {kind!r}; expected one of {HARD_NEGATIVE_KINDS}")
    doc = pymupdf.open()
    page = doc.new_page(width=A4_PT[0], height=A4_PT[1])
    rnd = prng(seed, "sheets", "negative", kind)
    pen = "pencil" if rnd.random() < 0.5 else "pen"
    shape = page.new_shape()
    detail = _NEGATIVES[kind](shape, rnd, pen, seed)
    shape.commit()
    image = _to_image(page, dpi)
    truth = {
        "schema": SCHEMA,
        "kind": kind,
        "layout_source": "drawn",
        "pen": pen,
        "seed": seed,
        "dpi": dpi,
        "image_size_px": [image.width, image.height],
        "expected_sheet": False,
        "expected_reader_outcome": EXPECTED_NEGATIVE_OUTCOME,
        **detail,
    }
    return SheetImage(image=image, truth=jsonable(truth))
