"""Multiple-choice marks drawn on the question paper itself (plan section 2.2, task T3).

0625 papers 1 and 2 have no separate answer sheet in this model (owner decision 119): the student
circles the answer on the question paper. ``plan_truth`` draws what each student did, before any
drawing and from ``common.rng`` only; ``draw`` then puts those marks on the PDF as PyMuPDF vector
shapes and returns the marked PDF with a record of every mark's page and extent.

The truth for a question is a dict of plain JSON types:

``q``           question number as a string, "1".."40"
``status``      single | blank | double | changed | eliminated | ghost
``chosen``      the final answer letters: ``[]`` blank, one letter, or two for a double mark
``style``       circle_letter | circle_text | tick | cross | letter_margin | highlighter |
                elimination, or ``None`` when blank
``deleted``     letters circled and then scribbled out (a changed answer; ``chosen`` is final)
``eliminated``  wrong options struck through while the final answer is circled elsewhere. Struck
                letters are NEVER in ``chosen``: striking an option is not selecting it.
``ghost``       letter of an erased pencil circle (15-35% of a normal mark's ink), else ``None``;
                the erased answer is not the answer.

Chosen options never look at the answer key except through ``p_correct``: the key only decides
which single answers are moved so that an exact count of them equals the key.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal, cast

import fitz  # PyMuPDF
import numpy as np

from .common import SCHEMA, jsonable, prng, rng
from .params import Params
from .vendor.mall_marks import (
    LETTERS,
    N_QUESTIONS,
    PENS,
    Box,
    OptionBoxes,
    _jit,
    _page_words,
    _stroke,
    draw_circle,
    draw_cross,
    draw_tick,
    locate_options,
)

if TYPE_CHECKING:
    import random
    from collections.abc import Sequence

Split = Literal["dev", "heldout"]
SPLITS: tuple[str, ...] = ("dev", "heldout")

STYLES: tuple[str, ...] = (
    "circle_letter",
    "circle_text",
    "tick",
    "cross",
    "letter_margin",
    "highlighter",
    "elimination",
)
STATUSES: tuple[str, ...] = ("single", "blank", "double", "changed", "eliminated", "ghost")

#: The mark kind a style leaves in ``draw``'s record (an elimination also circles the answer).
STYLE_KIND: dict[str, str] = {
    "circle_letter": "circle_letter",
    "circle_text": "circle_text",
    "tick": "tick",
    "cross": "cross",
    "letter_margin": "letter_margin",
    "highlighter": "highlighter",
    "elimination": "strike",
}

# Per-paper counts of unusual answers, as inclusive (low, high) ranges.
# guess (G): the M-ALL smoke plans used 0-3 blanks, 0-1 doubles and 1-4 changes per paper; no
# published number exists for any of them (capture-stats.md), so doubles go to 2 and changes to 0.
BLANKS_RANGE = (0, 3)
DOUBLES_RANGE = (0, 2)
CHANGES_RANGE = (0, 4)
# guess (G): a student who erases a pencil circle does it a few times a paper at most.
GHOSTS_RANGE = (0, 3)
# guess (G): "one or two wrong options struck through" (plan 2.2); two are as common as one.
ELIMINATION_STRIKES = (1, 2)
# guess (G): a changed answer is usually one scribbled-out circle, sometimes two.
SECOND_DELETION_P = 0.15
# guess (G): in an elimination question the surviving option is circled around the letter more
# often than around its words.
ELIMINATION_CIRCLE_LETTER_P = 0.6

#: Sizes and colours of the highlighter bands (RGB 0-1, band opacity range).
HIGHLIGHTERS: tuple[tuple[float, float, float], ...] = ((1.0, 0.93, 0.15), (0.55, 0.95, 0.35))
HIGHLIGHT_OPACITY = (0.35, 0.5)

_NON_ELIMINATION = tuple(s for s in STYLES if s != "elimination")
_CIRCLE_STYLES = ("circle_letter", "circle_text")
#: Page inset (pt) added to a mark's recorded box: half a stroke plus anti-aliasing.
_BBOX_PAD = 2.0
# guess (G): how far (pt) option words may sit from the letter, and from each other, before they
# stop being the option's text (Cambridge sets the first word about 13 pt after the letter).
_FIRST_WORD_GAP = 30.0
_NEXT_WORD_GAP = 16.0
# guess (G): a wrapped option is circled whole, but the words box follows at most this many lines.
_MAX_WRAPPED_LINES = 3


@lru_cache(maxsize=1)
def _params() -> Params:
    return Params.load()


def _weights(split: str) -> tuple[np.ndarray, np.ndarray]:
    """``(over all styles, over the styles without elimination)``, each summing to 1."""
    values = _params().param(f"marks.style_weights_{split}").values
    if set(values) != set(STYLES):
        raise ValueError(f"marks.style_weights_{split} must name exactly {', '.join(STYLES)}")
    w = np.array([float(values[s]) for s in STYLES])
    w2 = np.array([float(values[s]) for s in _NON_ELIMINATION])
    return w / w.sum(), w2 / w2.sum()


def _count(gen: np.random.Generator, bounds: tuple[int, int], n: int) -> int:
    """An inclusive-range count, capped so a short paper is not mostly special cases."""
    hi = min(bounds[1], n // 8)
    lo = min(bounds[0], hi)
    return int(gen.integers(lo, hi + 1))


def realised_p_correct(truth: Sequence[dict[str, Any]], key: dict[str, str]) -> float:
    """The share of single-letter answers equal to the key (0.0 when there are none)."""
    singles = [t for t in truth if len(t["chosen"]) == 1]
    if not singles:
        return 0.0
    return sum(1 for t in singles if t["chosen"] == [key[t["q"]]]) / len(singles)


# ------------------------------------------------------------------------------ truth


def plan_truth(
    seed: int,
    split: Split,
    *,
    key: dict[str, str] | None = None,
    n_questions: int = N_QUESTIONS,
    p_correct: float | None = None,
) -> list[dict[str, Any]]:
    """What the student did on every question, drawn before any mark is drawn.

    Every random stream is labelled (``common.rng(seed, "marks", split, label)``), so the
    structure (statuses, styles, how many letters) is the same with any key or none. Options
    start as a uniform draw that never sees the key. With a ``key``, ``p_correct`` (default: drawn
    from ``marks.p_correct``) fixes the exact number of single answers that equal it, and only
    as many answers as that needs are moved, to the key or to another letter.
    """
    if split not in SPLITS:
        raise ValueError(f"split must be one of {', '.join(SPLITS)}, not {split!r}")
    if not 1 <= n_questions <= N_QUESTIONS:
        raise ValueError(f"n_questions must be 1..{N_QUESTIONS}, not {n_questions}")
    if p_correct is not None and not 0.0 <= p_correct <= 1.0:
        raise ValueError(f"p_correct must be within 0..1, not {p_correct}")
    qids = [str(i) for i in range(1, n_questions + 1)]
    if key is not None:
        bad = [q for q in qids if key.get(q) not in tuple(LETTERS)]
        if bad:
            raise ValueError(f"key has no letter A-D for questions {', '.join(bad)}")
    n = n_questions
    w_all, w_plain = _weights(split)

    def stream(label: str) -> np.random.Generator:
        return rng(seed, "marks", split, label)

    counts = stream("counts")
    n_blank = _count(counts, BLANKS_RANGE, n)
    n_double = _count(counts, DOUBLES_RANGE, n)
    n_changed = _count(counts, CHANGES_RANGE, n)
    n_ghost = _count(counts, GHOSTS_RANGE, n)
    order = [int(i) for i in stream("order").permutation(n)]
    blank = set(order[:n_blank])
    double = set(order[n_blank : n_blank + n_double])
    changed = set(order[n_blank + n_double : n_blank + n_double + n_changed])
    rest = order[n_blank + n_double + n_changed :]

    styles = stream("style")
    first = [STYLES[int(i)] for i in styles.choice(len(STYLES), size=n, p=w_all)]
    plain = [
        _NON_ELIMINATION[int(i)] for i in styles.choice(len(_NON_ELIMINATION), size=n, p=w_plain)
    ]

    status = ["single"] * n
    style: list[str | None] = list(first)
    for i in range(n):
        if i in blank:
            status[i], style[i] = "blank", None
        elif i in double or i in changed:
            status[i] = "double" if i in double else "changed"
            style[i] = plain[i] if first[i] == "elimination" else first[i]
    ghosts = [i for i in rest if first[i] in _CIRCLE_STYLES][:n_ghost]
    for i in ghosts:
        status[i] = "ghost"
    for i in rest:
        if status[i] == "single" and first[i] == "elimination":
            status[i] = "eliminated"

    base = stream("base").integers(0, len(LETTERS), size=n)
    pair_gen = stream("double")
    chosen: list[list[str]] = []
    for i in range(n):
        pair = sorted(int(j) for j in pair_gen.permutation(len(LETTERS))[:2])
        if status[i] == "blank":
            chosen.append([])
        elif status[i] == "double":
            chosen.append([LETTERS[j] for j in pair])
        else:
            chosen.append([LETTERS[int(base[i])]])

    if key is not None:
        p = p_correct if p_correct is not None else _draw_p_correct(stream("p_correct"))
        _meet_p_correct(chosen, qids, key, p, stream("adjust"))

    aux = stream("aux")
    out: list[dict[str, Any]] = []
    for i, q in enumerate(qids):
        letters = [LETTERS[int(j)] for j in aux.permutation(len(LETTERS))]
        n_deleted = 2 if aux.random() < SECOND_DELETION_P else 1
        n_struck = int(aux.integers(ELIMINATION_STRIKES[0], ELIMINATION_STRIKES[1] + 1))
        others = [c for c in letters if c not in chosen[i]]
        out.append(
            {
                "q": q,
                "status": status[i],
                "chosen": list(chosen[i]),
                "style": style[i],
                "deleted": others[:n_deleted] if status[i] == "changed" else [],
                "eliminated": others[:n_struck] if status[i] == "eliminated" else [],
                "ghost": others[0] if status[i] == "ghost" else None,
            }
        )
    return cast("list[dict[str, Any]]", jsonable(out))


def _draw_p_correct(gen: np.random.Generator) -> float:
    lo, hi = _params().tier_range("marks.p_correct", "range")
    return float(gen.uniform(lo, hi))


def _meet_p_correct(
    chosen: list[list[str]],
    qids: list[str],
    key: dict[str, str],
    p: float,
    gen: np.random.Generator,
) -> None:
    """Move just enough single answers so that exactly round(p * singles) equal the key."""
    singles = [i for i, c in enumerate(chosen) if len(c) == 1]
    target = round(p * len(singles))
    agree = [i for i in singles if chosen[i] == [key[qids[i]]]]
    if len(agree) > target:
        for pos in gen.permutation(len(agree))[: len(agree) - target]:
            i = agree[int(pos)]
            wrong = [c for c in LETTERS if c != key[qids[i]]]
            chosen[i] = [wrong[int(gen.integers(len(wrong)))]]
    elif len(agree) < target:
        disagree = [i for i in singles if chosen[i] != [key[qids[i]]]]
        for pos in gen.permutation(len(disagree))[: target - len(agree)]:
            chosen[disagree[int(pos)]] = [key[qids[disagree[int(pos)]]]]


# ------------------------------------------------------------------------------ drawing


class _Ink:
    """A stand-in for ``fitz.Shape`` that remembers where its strokes went.

    The vendored ``draw_*`` functions only call ``draw_polyline`` and ``finish``; this forwards
    both, records every point (so the mark's extent is known), and can pin the stroke opacity.
    """

    def __init__(self, shape: fitz.Shape, *, opacity: float | None = None) -> None:
        self._shape = shape
        self._opacity = opacity
        self.points: list[tuple[float, float]] = []

    def draw_polyline(self, points: Sequence[fitz.Point]) -> None:
        self.points.extend((float(p.x), float(p.y)) for p in points)
        self._shape.draw_polyline(list(points))

    def finish(self, **kwargs: object) -> None:
        if self._opacity is not None:
            kwargs["stroke_opacity"] = self._opacity
        self._shape.finish(**kwargs)  # type: ignore[arg-type]

    def band(self, rect: fitz.Rect, colour: tuple[float, float, float], opacity: float) -> None:
        self.points.extend([(rect.x0, rect.y0), (rect.x1, rect.y1)])
        self._shape.draw_rect(rect)
        self._shape.finish(color=None, fill=colour, fill_opacity=opacity, width=0, closePath=True)

    def as_shape(self) -> fitz.Shape:
        return cast("fitz.Shape", self)

    def bbox(self) -> list[float]:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return [
            round(min(xs) - _BBOX_PAD, 2),
            round(min(ys) - _BBOX_PAD, 2),
            round(max(xs) + _BBOX_PAD, 2),
            round(max(ys) + _BBOX_PAD, 2),
        ]


def _luma(rgb: tuple[float, float, float]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _ink_mass(pen: str) -> float:
    """Darkness times stroke width times opacity: proportional to the ink a stroke lays down."""
    colour, width, opacity = PENS[pen]
    return (1.0 - _luma(colour)) * width * opacity


def _ghost_opacity(pen: str, contrast: float) -> float:
    """Opacity of a pencil stroke whose ink is ``contrast`` times a normal mark's in ``pen``."""
    _colour, _width, _opacity = PENS["pencil"]
    full_pencil = (1.0 - _luma(_colour)) * _width  # at opacity 1
    return min(1.0, contrast * _ink_mass(pen) / full_pencil)


def _wrapped_lines(
    words: Sequence[Any], left: float, centre: float, height: float, limit: float
) -> list[list[Any]]:
    """Continuation lines of an option's words, each starting under ``left``.

    ``centre`` is the vertical centre of the line above and ``limit`` the centre line no
    continuation may pass (the next option's letter). Centres, not box edges, are compared: the
    word boxes of tightly spaced lines overlap.
    """
    lines: list[list[Any]] = []
    for _ in range(_MAX_WRAPPED_LINES):
        below = [
            w
            for w in words
            if centre + 0.55 * height <= (w[1] + w[3]) / 2 <= min(centre + 1.9 * height, limit)
        ]
        if not below:
            break
        top = min((w[1] + w[3]) / 2 for w in below)
        row = sorted(
            (w for w in below if (w[1] + w[3]) / 2 < top + 0.4 * height), key=lambda w: w[0]
        )
        if abs(float(row[0][0]) - left) > 6.0:
            break
        chain = [row[0]]
        for w in row[1:]:
            if w[0] - chain[-1][2] > _NEXT_WORD_GAP:
                break
            chain.append(w)
        lines.append(chain)
        centre = sum((float(w[1]) + float(w[3])) / 2 for w in chain) / len(chain)
    return lines


def _option_extent(words: Sequence[Any], ob: OptionBoxes, letter: str) -> tuple[Box, Box, bool]:
    """``(words' box, letter-plus-words box, found words)`` of one option on its line.

    The words are those to the right of the letter whose line overlaps it, up to the next option
    letter when options sit side by side. Options that are only a diagram have no words: both
    boxes are then the letter's own box and the flag is False, so the mark goes round, over or
    through the letter label instead.
    """
    lx0, ly0, lx1, ly1 = ob.boxes[letter]
    height = ly1 - ly0

    def on_line(w: Sequence[Any]) -> bool:
        return min(w[3], ly1) - max(w[1], ly0) > 0.4 * height

    beside = [
        b[0]
        for c, b in ob.boxes.items()
        if c != letter and on_line((0, b[1], 0, b[3])) and b[0] > lx1
    ]
    bound = min(beside) - 1.0 if beside else None
    candidates = sorted(
        (
            w
            for w in words
            if on_line(w) and w[0] >= lx1 - 0.5 and (bound is None or w[2] <= bound + 0.5)
        ),
        key=lambda w: w[0],
    )
    # An option's words run on from the letter; a word far past the end of them is a label.
    found: list[Any] = []
    edge, allowed = lx1, _FIRST_WORD_GAP
    for w in candidates:
        if w[0] - edge > allowed:
            break
        found.append(w)
        edge, allowed = float(w[2]), _NEXT_WORD_GAP
    if found:
        x0 = min(float(w[0]) for w in found)
        x1 = max(float(w[2]) for w in found)
        y0 = min(float(w[1]) for w in found)
        y1 = max(float(w[3]) for w in found)
        line_box = (lx0, min(ly0, y0), x1, max(ly1, y1))
        alone = not any(
            c != letter and min(b[3], ly1) - max(b[1], ly0) > 0.4 * height
            for c, b in ob.boxes.items()
        )
        if alone:  # a column option whose words wrap: the text goes on below its first line
            below = [
                b[1]
                for c, b in ob.boxes.items()
                if c != letter and b[1] > ly0 + 2 and abs(b[0] - lx0) < 20
            ]
            for line in _wrapped_lines(words, x0, (y0 + y1) / 2, height, min(below, default=1e9)):
                x1 = max(x1, max(float(w[2]) for w in line))
                y1 = max(y1, max(float(w[3]) for w in line))
        return (x0, y0, x1, y1), line_box, True
    return (lx0, ly0, lx1, ly1), (lx0, ly0, lx1, ly1), False


def draw_text_loop(shape: fitz.Shape, box: Box, pen: str, rng_: random.Random) -> None:
    """A hand-drawn rounded loop round a line of words (a superellipse, so it hugs the corners)."""
    x0, y0, x1, y1 = box
    cx = (x0 + x1) / 2 + _jit(rng_, 0.8)
    cy = (y0 + y1) / 2 + _jit(rng_, 0.6)
    rx = (x1 - x0) / 2 + rng_.uniform(5.0, 8.0)
    ry = (y1 - y0) / 2 + rng_.uniform(3.5, 5.5)
    expo = rng_.uniform(2.6, 3.4)
    start = rng_.uniform(0, 2 * math.pi)
    sweep = 2 * math.pi + rng_.uniform(0.3, 0.8)
    phase = rng_.uniform(0, 2 * math.pi)
    wobble = rng_.uniform(0.015, 0.04)
    drift = rng_.uniform(-0.06, 0.06)
    steps = 96
    pts = []
    for i in range(steps + 1):
        t = i / steps
        ang = start + sweep * t
        c, s = math.cos(ang), math.sin(ang)
        r = 1.0 + wobble * math.sin(2 * ang + phase) + drift * t
        px = rx * math.copysign(abs(c) ** (2 / expo), c) * r
        py = ry * math.copysign(abs(s) ** (2 / expo), s) * r
        pts.append((cx + px, cy + py))
    _stroke(shape, pts, pen, rng_)


def _strike_line(shape: fitz.Shape, line: Box, pen: str, rng_: random.Random) -> None:
    """A single line through a whole option (letter and words): an option crossed out."""
    x0, y0, x1, y1 = line
    cy = (y0 + y1) / 2 + _jit(rng_, 0.5)
    slope = rng_.uniform(-0.04, 0.04)
    left, right = x0 - 3.0, x1 + 3.0
    steps = max(4, int((right - left) / 18))
    pts = []
    for i in range(steps + 1):
        x = left + (right - left) * i / steps
        pts.append((x + _jit(rng_, 0.3), cy + slope * (x - left) + _jit(rng_, 0.45)))
    _stroke(shape, pts, pen, rng_)
    if rng_.random() < 0.25:  # some students go over it twice
        _stroke(shape, [(x, y + _jit(rng_, 0.8)) for x, y in pts[::-1]], pen, rng_)


def _scribble(shape: fitz.Shape, box: Box, pen: str, rng_: random.Random) -> None:
    """A dense zig-zag over a circled letter: the circle is scribbled out."""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half_w = max(10.0, (x1 - x0) / 2 + 7.0)
    half_h = max(10.0, (y1 - y0) / 2 + 6.0)
    passes = rng_.choice((6, 7, 8))
    pts = []
    for i in range(passes + 1):
        x = cx - half_w if i % 2 == 0 else cx + half_w
        y = cy - half_h + 2 * half_h * i / passes
        pts.append((x + _jit(rng_, 0.8), y + _jit(rng_, 0.8)))
    _stroke(shape, pts, pen, rng_)


#: Letter shapes as strokes on a unit square (x right, y down).
_GLYPHS: dict[str, tuple[tuple[tuple[float, float], ...], ...]] = {
    "A": (((0.0, 1.0), (0.5, 0.0), (1.0, 1.0)), ((0.2, 0.66), (0.8, 0.66))),
    "B": (
        ((0.0, 0.0), (0.0, 1.0)),
        ((0.0, 0.02), (0.6, 0.0), (0.92, 0.2), (0.7, 0.46), (0.0, 0.5)),
        ((0.0, 0.5), (0.76, 0.54), (1.0, 0.76), (0.74, 0.98), (0.0, 1.0)),
    ),
    "C": tuple(
        [
            tuple(
                (0.5 + 0.5 * math.cos(math.radians(a)), 0.5 - 0.5 * math.sin(math.radians(a)))
                for a in range(40, 321, 20)
            )
        ]
    ),
    "D": (
        ((0.0, 0.0), (0.0, 1.0)),
        ((0.0, 0.02), (0.56, 0.04), (0.97, 0.3), (0.97, 0.7), (0.56, 0.96), (0.0, 1.0)),
    ),
}


def _write_letters(
    shape: fitz.Shape,
    letters: str,
    origin: tuple[float, float],
    size: float,
    pen: str,
    rng_: random.Random,
) -> None:
    """The letters as handwriting made of short jittered strokes, top-left at ``origin``."""
    slant = rng_.uniform(-0.12, 0.18)
    ox, oy = origin
    for letter in letters:
        for stroke in _GLYPHS[letter]:
            pts = []
            for ux, uy in stroke:
                x = ox + (ux * 0.72 + slant * (1.0 - uy)) * size + _jit(rng_, 0.025 * size)
                y = oy + uy * size + _jit(rng_, 0.025 * size)
                pts.append((x, y))
            _stroke(shape, pts, pen, rng_)
        ox += size * 0.72 + size * 0.28 + rng_.uniform(0.0, 1.0)


@dataclass
class _PageDraw:
    """What drawing one question needs: its shape, boxes, words and the pen."""

    shape: fitz.Shape
    page_no: int
    words: Sequence[Any]
    pen: str
    contrast_range: tuple[float, float]
    fallbacks: list[str]


def _draw_question(
    ctx: _PageDraw, t: dict[str, Any], ob: OptionBoxes, gen: random.Random
) -> list[dict[str, Any]]:
    """Draw one question's marks; returns one record per mark."""
    out: list[dict[str, Any]] = []
    q = t["q"]

    def emit(kind: str, letter: str, ink: _Ink, **extra: object) -> None:
        out.append(
            {
                "q": q,
                "page": ctx.page_no + 1,
                "kind": kind,
                "letter": letter,
                "bbox": ink.bbox(),
                **extra,
            }
        )

    def extent(letter: str) -> tuple[Box, Box]:
        words_box, line_box, found = _option_extent(ctx.words, ob, letter)
        if not found and q not in ctx.fallbacks:
            ctx.fallbacks.append(q)
        return words_box, line_box

    def mark(style: str, letter: str) -> None:
        ink = _Ink(ctx.shape)
        if style == "circle_letter":
            draw_circle(ink.as_shape(), ob.boxes[letter], ctx.pen, gen)
        elif style == "circle_text":
            draw_text_loop(ink.as_shape(), extent(letter)[0], ctx.pen, gen)
        elif style == "tick":
            draw_tick(ink.as_shape(), ob.boxes[letter], ob.gutter[letter], ctx.pen, gen)
        elif style == "cross":
            draw_cross(ink.as_shape(), ob.boxes[letter], ob.gutter[letter], ctx.pen, gen)
        elif style == "highlighter":
            line = extent(letter)[1]
            band = fitz.Rect(
                line[0] - 2.5,
                line[1] - 1.5 + _jit(gen, 0.4),
                line[2] + 2.5,
                line[3] + 1.5 + _jit(gen, 0.4),
            )
            ink.band(band, gen.choice(HIGHLIGHTERS), gen.uniform(*HIGHLIGHT_OPACITY))
        else:
            raise ValueError(f"unknown style {style!r}")
        emit(style, letter, ink)

    if t["ghost"] is not None:
        contrast = gen.uniform(*ctx.contrast_range)
        opacity = _ghost_opacity(ctx.pen, contrast)
        ink = _Ink(ctx.shape, opacity=opacity)
        draw_circle(ink.as_shape(), ob.boxes[t["ghost"]], "pencil", gen)
        emit("ghost", t["ghost"], ink, contrast=round(contrast, 4), opacity=round(opacity, 4))
    for letter in t["deleted"]:
        ink = _Ink(ctx.shape)
        draw_circle(ink.as_shape(), ob.boxes[letter], ctx.pen, gen)
        _scribble(ink.as_shape(), ob.boxes[letter], ctx.pen, gen)
        emit("scribble", letter, ink)
    for letter in t["eliminated"]:
        ink = _Ink(ctx.shape)
        _strike_line(ink.as_shape(), extent(letter)[1], ctx.pen, gen)
        emit("strike", letter, ink)

    style = t["style"]
    if style is None:
        return out
    if style == "elimination":
        style = "circle_letter" if gen.random() < ELIMINATION_CIRCLE_LETTER_P else "circle_text"
    if style == "letter_margin":
        word = "".join(t["chosen"])
        size = gen.uniform(10.0, 13.0)
        number = ob.number or (44.0, ob.boxes["A"][1] - 30.0, 56.0, ob.boxes["A"][1] - 19.0)
        width = len(word) * size + 2.0
        left = number[0] - 4.0 - width
        if left < 6.0:  # no room in the margin: squeeze in between the number and the stem
            left = number[2] + 1.0
        top = (number[1] + number[3]) / 2 - size / 2 + _jit(gen, 0.6)
        ink = _Ink(ctx.shape)
        _write_letters(ink.as_shape(), word, (left + _jit(gen, 0.5), top), size, ctx.pen, gen)
        emit("letter_margin", word, ink)
    else:
        for letter in t["chosen"]:
            mark(style, letter)
    return out


def _check_truth(truth: Sequence[dict[str, Any]], pen: str | None) -> None:
    if pen is not None and pen not in PENS:
        raise ValueError(f"unknown pen {pen!r}; use one of {', '.join(sorted(PENS))}")
    seen: set[str] = set()
    for t in truth:
        q = str(t.get("q"))
        if q in seen:
            raise ValueError(f"question {q} appears twice in the truth")
        seen.add(q)
        letters = [
            *t["chosen"],
            *t["deleted"],
            *t["eliminated"],
            *([t["ghost"]] if t["ghost"] else []),
        ]
        bad = [c for c in letters if c not in tuple(LETTERS)]
        if bad:
            raise ValueError(f"question {q}: {bad} is not a letter A-D")
        if set(t["eliminated"]) & set(t["chosen"]):
            raise ValueError(f"question {q}: an eliminated letter is also chosen")
        if set(t["deleted"]) & set(t["chosen"]) or (t["ghost"] and t["ghost"] in t["chosen"]):
            raise ValueError(f"question {q}: a deleted or erased letter is also chosen")
        if t["style"] is not None and t["style"] not in STYLES:
            raise ValueError(f"question {q}: unknown style {t['style']!r}")
        if bool(t["chosen"]) != (t["style"] is not None):
            raise ValueError(f"question {q}: style and chosen disagree about a blank")


def draw(
    pdf: bytes, truth: Sequence[dict[str, Any]], seed: int, *, pen: str | None = None
) -> tuple[bytes, dict[str, Any]]:
    """Draw the truth's marks onto the question paper; returns ``(marked PDF, record)``.

    The marks are vector shapes laid over each page. The record holds the pen, the truth, the
    boxes found for each question (``options``) and one entry per mark (``marks``: question,
    page from 1, kind, letter, box in points). Same inputs give byte-identical PDFs.
    """
    _check_truth(truth, pen)
    pen_name = pen or sorted(PENS)[int(rng(seed, "marks", "pen").integers(len(PENS)))]
    lo, hi = _params().tier_range("marks.ghost_contrast", "range")
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        try:
            options = locate_options(doc)
        except ValueError as exc:
            raise ValueError(f"cannot draw marks: {exc}") from exc
        unknown = [str(t["q"]) for t in truth if str(t["q"]) not in options]
        if unknown:
            raise ValueError(f"truth names questions the paper does not have: {', '.join(unknown)}")
        by_page: dict[int, list[dict[str, Any]]] = {}
        for t in truth:
            by_page.setdefault(options[str(t["q"])].page, []).append(t)
        drawn: list[dict[str, Any]] = []
        fallbacks: list[str] = []
        for pno in sorted(by_page):
            page = doc[pno]
            page.wrap_contents()
            ctx = _PageDraw(page.new_shape(), pno, _page_words(page), pen_name, (lo, hi), fallbacks)
            for t in sorted(by_page[pno], key=lambda item: int(item["q"])):
                gen = prng(seed, "marks", "draw", t["q"])
                drawn.extend(_draw_question(ctx, t, options[str(t["q"])], gen))
            ctx.shape.commit(overlay=True)
        marked = doc.tobytes(deflate=True, no_new_id=True)
    record = {
        "schema": SCHEMA,
        "seed": seed,
        "pen": pen_name,
        "boxes_located": len(options),
        "truth": jsonable(list(truth)),
        "options": {
            q: {
                "page": ob.page + 1,
                "boxes": {c: [round(v, 2) for v in b] for c, b in ob.boxes.items()},
                "number": [round(v, 2) for v in ob.number] if ob.number else None,
            }
            for q, ob in sorted(options.items(), key=lambda kv: int(kv[0]))
        },
        "marks": jsonable(drawn),
        "text_box_fallbacks": sorted(fallbacks, key=int),
    }
    return marked, cast("dict[str, Any]", jsonable(record))
