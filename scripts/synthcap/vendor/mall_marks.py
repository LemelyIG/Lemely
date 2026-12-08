"""Marks-drawing code vendored from the M-ALL smoke generator (plan: B10 synthcap, task T3).

Origin: ``scripts/mall_smoke/make_synthetic.py`` at commit 624e370f
(``origin/redesign/l06-mall-smoke``).
Source file sha256: 11d03a829eafdced907dca03e6e6131befe756dc31baa35e26fc5c86dcc17e9d

Kept: ``LETTERS``, ``N_QUESTIONS``, ``PENS``, ``OptionBoxes`` and ``locate_options`` with its
helpers (``_page_words``, ``_question_anchors``, ``_layout_score``, ``_find_sequence``,
``_find_by_last``), ``_jit``, ``_stroke``, ``draw_circle``, ``_place_beside``, ``draw_tick``,
``draw_cross``, ``draw_strike``. The truth-planning idea of ``plan_answers`` (an exact count of
single answers equal to the key, chosen options otherwise independent of it) is reimplemented in
``synthcap.marks.plan_truth``.

Dropped: the fetch code (``BASE_URL``, ``cmd_fetch`` and friends), the CLI and ``main``, the
distortion profiles (``Profile``, ``PROFILES``, ``distort``), the paper plans, ``jpeg_bytes``,
``render_page``, ``make_paper``, ``draw_mark`` and ``plan_answers``. No ``lemely`` import.

Changes to what was kept:
1. ``_question_anchors`` also returns each question number's box, and ``OptionBoxes`` gains an
   optional ``number`` field holding it (the letter-beside-the-number style needs it).
2. ``locate_options`` names the missing question numbers when fewer than 40 were found (the
   original said only "found n of 40").
3. The fetch-only imports, ``REPO_ROOT``/``MS_DIR`` and the fetch constants were removed with
   the code that used them; nothing else in the logic was altered.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import fitz  # PyMuPDF

if TYPE_CHECKING:
    import random

LETTERS = "ABCD"
N_QUESTIONS = 40

PENS: dict[str, tuple[tuple[float, float, float], float, float]] = {
    # name: (rgb 0-1, stroke width pt, opacity)
    "blue": ((0.10, 0.20, 0.65), 1.35, 0.95),
    "black": ((0.08, 0.08, 0.10), 1.30, 0.95),
    "red": ((0.75, 0.10, 0.10), 1.35, 0.95),
    "pencil": ((0.38, 0.38, 0.42), 1.05, 0.80),
}


# ------------------------------------------------------------------ locate options

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class OptionBoxes:
    """Where one question's four option letters are, in page points."""

    page: int
    boxes: dict[str, Box]
    #: left gutter free of other words, per letter, in points (for placing a tick or cross).
    gutter: dict[str, float]
    #: the question number's own box (change 1), or ``None`` when built by hand.
    number: Box | None = None


#: One ``page.get_text("words")`` entry: ``(x0, y0, x1, y1, word, block, line, word number)``.
_Word = tuple[float, float, float, float, str, int, int, int]


def _page_words(page: fitz.Page) -> list[_Word]:
    """``page.get_text("words")``, typed (PyMuPDF's stub types it as a union of every mode)."""
    return cast("list[_Word]", page.get_text("words"))


def _question_anchors(doc: fitz.Document) -> list[tuple[int, int, float, Box]]:
    """``(question, page, y, number box)`` for numbers 1..40 in the left margin, in order."""
    anchors: list[tuple[int, int, float, Box]] = []
    want = 1
    for pno in range(doc.page_count):
        page = doc[pno]
        height = page.rect.height
        words = sorted(_page_words(page), key=lambda w: (w[1], w[0]))
        for w in words:
            x0, y0, x1, y1, text = w[:5]
            if not (44.0 <= x0 <= 58.0 and 30.0 <= y0 <= height - 50.0):
                continue
            if re.fullmatch(r"\d{1,2}", text) and int(text) == want:
                anchors.append((want, pno, float(y0), (float(x0), float(y0), float(x1), float(y1))))
                want += 1
                if want > N_QUESTIONS:
                    return anchors
    return anchors


def _layout_score(boxes: list[Box]) -> int:
    """3 for a column or a row of four letters, 2 for a 2x2 grid, else 0."""
    xs = [b[0] for b in boxes]
    ys = [b[1] for b in boxes]
    if max(xs) - min(xs) < 4.0 and all(ys[i + 1] - ys[i] > 8.0 for i in range(3)):
        return 3
    if max(ys) - min(ys) < 4.0 and all(xs[i + 1] > xs[i] for i in range(3)):
        return 3
    if (
        xs[0] < xs[1]
        and xs[2] < xs[3]
        and abs(ys[0] - ys[1]) < 20.0
        and abs(ys[2] - ys[3]) < 20.0
        and ys[2] > ys[0]
    ):
        return 2
    return 0


def _find_sequence(letters: list[tuple[str, Box]]) -> list[Box] | None:
    """The most regular A-B-C-D run (column, row or 2x2 grid), in reading order.

    Standalone capital letters also occur inside stems and option text ("A neutron ..."), so
    the first A-B-C-D subsequence is not enough: every ordered choice is scored for how
    regularly the four letters are laid out, and the last of the best-scored wins.
    """
    # An option's own text may start with the same letter ("A  A neutron ..."): skip the
    # second of two equal letters side by side on one line.
    kept: list[tuple[str, Box]] = []
    for letter, box in letters:
        if kept and kept[-1][0] == letter and abs(kept[-1][1][1] - box[1]) < 3.0:
            continue
        kept.append((letter, box))
    idx = {c: [i for i, (letter, _b) in enumerate(kept) if letter == c] for c in LETTERS}
    best: tuple[int, int, list[Box]] | None = None
    for ia in idx["A"]:
        for ib in (i for i in idx["B"] if i > ia):
            for ic in (i for i in idx["C"] if i > ib):
                for id_ in (i for i in idx["D"] if i > ic):
                    boxes = [kept[i][1] for i in (ia, ib, ic, id_)]
                    score = _layout_score(boxes)
                    if score and (best is None or (score, ia) >= (best[0], best[1])):
                        best = (score, ia, boxes)
    return None if best is None else best[2]


def _find_by_last(letters: list[tuple[str, Box]]) -> list[Box] | None:
    """Fallback for options labelled around a diagram (not in A-B-C-D reading order).

    The last occurrence of each letter, accepted only when the four boxes are all distinct and
    no two overlap. The stem's own leading "A" is never last when the option labels follow it.
    """
    last: dict[str, Box] = {}
    for letter, box in letters:
        last[letter] = box
    if set(last) != set(LETTERS):
        return None
    boxes = [last[c] for c in LETTERS]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            if min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]):
                return None
    return boxes


def locate_options(doc: fitz.Document) -> dict[str, OptionBoxes]:
    """Option-letter boxes for every question; raises if any question cannot be located."""
    anchors = _question_anchors(doc)
    if len(anchors) != N_QUESTIONS:
        first_missing = len(anchors) + 1
        raise ValueError(
            f"found {len(anchors)} of {N_QUESTIONS} question numbers "
            f"(questions {first_missing} to {N_QUESTIONS} have no number in the left margin)"
        )
    out: dict[str, OptionBoxes] = {}
    problems: list[str] = []
    for idx, (q, pno, y_top, number_box) in enumerate(anchors):
        page = doc[pno]
        nxt = anchors[idx + 1] if idx + 1 < len(anchors) else None
        y_bottom = nxt[2] - 1.0 if nxt is not None and nxt[1] == pno else page.rect.height - 52.0
        words = _page_words(page)
        in_region = [
            w
            for w in sorted(words, key=lambda w: (round(w[1] / 4.0), w[0]))
            if y_top - 1.0 <= w[1] and w[3] <= y_bottom + 1.0 and w[0] > 58.0
        ]
        letters = [
            (w[4], (float(w[0]), float(w[1]), float(w[2]), float(w[3])))
            for w in in_region
            if w[4] in tuple(LETTERS)
        ]
        run = _find_sequence(letters)
        if run is None:
            run = _find_by_last(letters)
        if run is None:
            problems.append(str(q))
            continue
        boxes = dict(zip(LETTERS, run, strict=True))
        gutter: dict[str, float] = {}
        for letter, (x0, y0, _x1, y1) in boxes.items():
            left_edge = 30.0  # the page margin: marks may sit left of the letter column
            for w in words:
                same_line = min(w[3], y1) - max(w[1], y0) > 0.4 * (y1 - y0)
                if same_line and w[2] <= x0 - 0.5 and w[0] != x0:
                    left_edge = max(left_edge, float(w[2]))
            gutter[letter] = x0 - left_edge
        out[str(q)] = OptionBoxes(pno, boxes, gutter, number_box)
    if problems:
        raise ValueError(f"option letters not found for questions {', '.join(problems)}")
    return out


# ------------------------------------------------------------------------- drawing


def _jit(rng: random.Random, scale: float) -> float:
    return rng.gauss(0.0, scale)


def _stroke(
    shape: fitz.Shape, pts: list[tuple[float, float]], pen: str, rng: random.Random
) -> None:
    color, width, opacity = PENS[pen]
    w = width * rng.uniform(0.85, 1.2)
    shape.draw_polyline([fitz.Point(x, y) for x, y in pts])
    shape.finish(
        color=color,
        fill=None,
        width=w,
        closePath=False,
        lineCap=1,
        lineJoin=1,
        stroke_opacity=opacity,
    )


def draw_circle(shape: fitz.Shape, box: Box, pen: str, rng: random.Random) -> None:
    """A hand-drawn loop around the letter: overshoots its start, wobbles, sits off-centre."""
    x0, y0, x1, y1 = box
    cx = (x0 + x1) / 2 + _jit(rng, 0.7)
    cy = (y0 + y1) / 2 + _jit(rng, 0.7)
    rx = max(8.0, (x1 - x0) / 2 + 5.0) * rng.uniform(0.95, 1.12)
    ry = max(9.0, (y1 - y0) / 2 + 3.5) * rng.uniform(0.95, 1.12)
    start = rng.uniform(0, 2 * math.pi)
    sweep = 2 * math.pi + rng.uniform(0.3, 0.8)
    phase = rng.uniform(0, 2 * math.pi)
    wobble = rng.uniform(0.04, 0.09)
    drift = rng.uniform(-0.10, 0.10)  # the loop's end sits a little off its start
    n = 56
    pts = []
    for i in range(n + 1):
        t = i / n
        ang = start + sweep * t
        r = 1.0 + wobble * math.sin(2 * ang + phase) + drift * t
        pts.append((cx + rx * r * math.cos(ang), cy + ry * r * math.sin(ang)))
    _stroke(shape, pts, pen, rng)


def _place_beside(box: Box, gutter: float, size: float) -> tuple[float, float]:
    """Top-left of a ``size`` glyph: in the left gutter when there is room, else over the letter."""
    x0, y0, x1, y1 = box
    cy = (y0 + y1) / 2
    if gutter >= size + 4.0:
        return x0 - size - 3.0, cy - size / 2
    return (x0 + x1) / 2 - size / 2, cy - size / 2


def draw_tick(shape: fitz.Shape, box: Box, gutter: float, pen: str, rng: random.Random) -> None:
    size = rng.uniform(11.0, 14.0)
    ox, oy = _place_beside(box, gutter, size)
    ox += _jit(rng, 0.5)
    oy += _jit(rng, 0.5)
    pts = [
        (ox + 0.00 * size, oy + 0.55 * size + _jit(rng, 0.3)),
        (ox + 0.18 * size, oy + 0.72 * size),
        (ox + 0.36 * size, oy + 0.98 * size + _jit(rng, 0.3)),
        (ox + 0.70 * size, oy + 0.40 * size),
        (ox + 1.05 * size, oy - 0.10 * size + _jit(rng, 0.3)),
    ]
    _stroke(shape, pts, pen, rng)


def draw_cross(shape: fitz.Shape, box: Box, gutter: float, pen: str, rng: random.Random) -> None:
    """An X written beside the letter (not through it: through it would read as deleted)."""
    size = rng.uniform(8.0, 10.5)
    ox, oy = _place_beside(box, gutter, size)
    ox += _jit(rng, 0.4)
    oy += _jit(rng, 0.4)
    _stroke(
        shape,
        [(ox, oy + _jit(rng, 0.3)), (ox + size, oy + size + _jit(rng, 0.3))],
        pen,
        rng,
    )
    _stroke(
        shape,
        [(ox + size, oy + _jit(rng, 0.3)), (ox + _jit(rng, 0.3), oy + size)],
        pen,
        rng,
    )


def draw_strike(shape: fitz.Shape, box: Box, pen: str, rng: random.Random) -> None:
    """A deleted option: a zig-zag scribble through the letter."""
    x0, y0, x1, y1 = box
    pad = 3.5
    left, right = x0 - pad, x1 + pad
    top, bottom = y0 - 1.0, y1 + 1.0
    pts = []
    passes = rng.choice((3, 4))
    for i in range(passes + 1):
        x = left if i % 2 == 0 else right
        y = top + (bottom - top) * (i / passes)
        pts.append((x + _jit(rng, 0.5), y + _jit(rng, 0.5)))
    _stroke(shape, pts, pen, rng)
