"""The answer-sheet recogniser: is this registered page a separate multiple-choice sheet.

A Cambridge answer sheet is a regular grid of answer ovals, so the recogniser looks for that
and for nothing else: connected ink shapes of oval size and proportion, one size across the
page, lined up in columns and in rows. It never reads a candidate's marks. Three verdicts:

* ``sheet``: several full columns of ovals and many rows, as on a whole sheet. The claim
  refuses with ``answer_sheet_unsupported`` (clearer photos would not help).
* ``unsure``: a grid of ovals that is too small to be a whole sheet (a fragment, a crop),
  or no page could be found to look at. The claim treats the image as unidentified and asks
  for clearer photos.
* ``not_sheet``: anything else, including a question page whose own letters and boxes do not
  make a grid of ovals.

Local, deterministic, and tuned only against drawn sheets: real Cambridge specimens are
still needed (see the capture ask), so the cut-offs here are not calibrated.
"""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

import numpy as np

from lemely.io.page_readers.frame import ink_map

if TYPE_CHECKING:
    from lemely.core.missing_pages.evidence import SheetVerdict
    from lemely.io.page_readers.frame import Gray, Ink

_MAX_RUNS = 45_000  # a busier page than this is text or noise, never a sheet
_OVAL_W = (12, 64)  # bounding-box width of an answer oval in the 1000 px frame
_OVAL_H = (14, 44)
_OVAL_ASPECT = (1.1, 2.0)  # width over height
_OVAL_FILL = (0.10, 0.92)  # ink area over bounding-box area: a ring up to a filled oval
_OVAL_CLOSED = (0.62, 0.90)  # the same once holes are filled: an ellipse is about 0.785
_SIZE_SPREAD = 0.35  # ovals of one sheet are within this fraction of the median size
_FULL_COLUMNS = 4  # columns of at least ``_FULL_ROWS`` ovals
_FULL_ROWS = 10  # whole rows of equally spaced ovals, and ovals per full column
_PART_ROWS = 6
_ROW_MIN = 3  # a row is this many ovals at one pitch
_PITCH_SPREAD = 0.20  # pitches within this fraction of the row's median pitch
_BLOCK_GAP = 1.8  # a gap this many pitches wide ends one block of ovals and starts another
_COLUMN_GAP = 6  # centres further apart than this (in pixels) are different columns
_ROW_GAP = 5


def _runs(mask: Ink) -> tuple[list[int], list[int], list[int]]:
    """Every horizontal run of ink as parallel lists of ``y``, ``x0`` and ``x1`` (exclusive)."""
    ys: list[int] = []
    x0s: list[int] = []
    x1s: list[int] = []
    padded = np.zeros((mask.shape[0], mask.shape[1] + 2), dtype=np.int8)
    padded[:, 1:-1] = mask
    edges = np.diff(padded, axis=1)
    rows, starts = np.nonzero(edges == 1)
    _, ends = np.nonzero(edges == -1)
    ys.extend(int(y) for y in rows)
    x0s.extend(int(x) for x in starts)
    x1s.extend(int(x) for x in ends)
    return ys, x0s, x1s


def _components(mask: Ink) -> list[tuple[int, int, int, int, int]]:
    """Boxes ``(x0, y0, x1, y1, area)`` of every 4-connected ink shape (ends inclusive)."""
    ys, x0s, x1s = _runs(mask)
    count = len(ys)
    parent = list(range(count))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first_of_row: dict[int, int] = {}
    for i, y in enumerate(ys):
        first_of_row.setdefault(y, i)
    for i in range(count):
        y = ys[i]
        if y - 1 not in first_of_row:
            continue
        # Runs of the previous row: indices from its first up to this row's first.
        start = first_of_row[y - 1]
        stop = first_of_row[y]
        for j in range(start, stop):
            if x0s[j] >= x1s[i]:
                break
            if x1s[j] > x0s[i]:
                parent[find(i)] = find(j)
    roots = np.array([find(i) for i in range(count)], dtype=np.int64)
    if count == 0:
        return []
    ys_a, x0_a, x1_a = np.array(ys), np.array(x0s), np.array(x1s)
    unique, inverse = np.unique(roots, return_inverse=True)
    n = len(unique)
    left = np.full(n, 1 << 30, dtype=np.int64)
    right = np.full(n, -1, dtype=np.int64)
    top = np.full(n, 1 << 30, dtype=np.int64)
    bottom = np.full(n, -1, dtype=np.int64)
    area = np.zeros(n, dtype=np.int64)
    np.minimum.at(left, inverse, x0_a)
    np.maximum.at(right, inverse, x1_a - 1)
    np.minimum.at(top, inverse, ys_a)
    np.maximum.at(bottom, inverse, ys_a)
    np.add.at(area, inverse, x1_a - x0_a)
    return [
        (int(left[k]), int(top[k]), int(right[k]), int(bottom[k]), int(area[k])) for k in range(n)
    ]


def _closed_fraction(shape: Ink) -> float:
    """The fraction of ``shape``'s box that is ink or enclosed by ink (holes filled).

    A ring and a filled oval both come to about ``pi / 4``; a word, whose letters leave gaps
    open to the outside, comes to far less, and a solid rectangle to more.
    """
    free = np.pad(~shape, 1, constant_values=True)
    reached = np.zeros_like(free)
    reached[0, :] = reached[-1, :] = reached[:, 0] = reached[:, -1] = True
    while True:
        grown = reached.copy()
        grown[1:] |= reached[:-1]
        grown[:-1] |= reached[1:]
        grown[:, 1:] |= reached[:, :-1]
        grown[:, :-1] |= reached[:, 1:]
        grown &= free
        if (grown == reached).all():
            break
        reached = grown
    return float((~reached[1:-1, 1:-1]).mean())


def _ovals(page: Gray) -> list[tuple[float, float]] | None:
    """Centres of the oval-sized, oval-shaped, equal-sized ink shapes; ``None`` if too busy."""
    ink = ink_map(page)
    starts = int(ink[:, 0].sum()) + int((ink[:, 1:] & ~ink[:, :-1]).sum())
    if starts > _MAX_RUNS:
        return None
    found: list[tuple[float, float, int, int]] = []
    for x0, y0, x1, y1, area in _components(ink):
        w, h = x1 - x0 + 1, y1 - y0 + 1
        if not (_OVAL_W[0] <= w <= _OVAL_W[1] and _OVAL_H[0] <= h <= _OVAL_H[1]):
            continue
        if not _OVAL_ASPECT[0] <= w / h <= _OVAL_ASPECT[1]:
            continue
        if not _OVAL_FILL[0] <= area / (w * h) <= _OVAL_FILL[1]:
            continue
        if (
            not _OVAL_CLOSED[0]
            <= _closed_fraction(ink[y0 : y1 + 1, x0 : x1 + 1])
            <= _OVAL_CLOSED[1]
        ):
            continue
        found.append(((x0 + x1) / 2, (y0 + y1) / 2, w, h))
    if not found:
        return []
    med_w = float(np.median([f[2] for f in found]))
    med_h = float(np.median([f[3] for f in found]))
    return [
        (cx, cy)
        for cx, cy, w, h in found
        if abs(w - med_w) <= _SIZE_SPREAD * med_w and abs(h - med_h) <= _SIZE_SPREAD * med_h
    ]


def _clusters(values: list[float], gap: float) -> list[int]:
    """Sizes of the groups of ``values`` where neighbours are within ``gap`` of each other."""
    ordered = sorted(values)
    sizes: list[int] = []
    run = 0
    previous: float | None = None
    for value in ordered:
        if previous is not None and value - previous > gap:
            sizes.append(run)
            run = 0
        run += 1
        previous = value
    if run:
        sizes.append(run)
    return sizes


def _regular_rows(centres: list[tuple[float, float]]) -> int:
    """How many rows of ``_ROW_MIN`` or more ovals sit at one even pitch.

    A row is a run of centres at one height; a wide gap ends a block (a sheet prints its
    questions in blocks side by side). Words of a line of text have uneven gaps, so they
    do not make a regular row; the ovals of a sheet do.
    """
    ordered = sorted(centres, key=lambda c: c[1])
    groups: list[list[tuple[float, float]]] = []
    for centre in ordered:
        if groups and centre[1] - groups[-1][-1][1] <= _ROW_GAP:
            groups[-1].append(centre)
        else:
            groups.append([centre])
    regular = 0
    for group in groups:
        xs = sorted(c[0] for c in group)
        if len(xs) < _ROW_MIN:
            continue
        gaps = [b - a for a, b in pairwise(xs)]
        pitch = float(np.median(gaps))
        if pitch <= 0:
            continue
        block = [xs[0]]
        blocks: list[list[float]] = []
        for a, b in pairwise(xs):
            if b - a > _BLOCK_GAP * pitch:
                blocks.append(block)
                block = []
            block.append(b)
        blocks.append(block)
        for run in blocks:
            if len(run) < _ROW_MIN:
                continue
            steps = [b - a for a, b in pairwise(run)]
            mid = float(np.median(steps))
            if mid > 0 and all(abs(step - mid) <= _PITCH_SPREAD * mid for step in steps):
                regular += 1
    return regular


def recognise_sheet(page: Gray | None) -> SheetVerdict:
    """The verdict on a registered page (or ``None`` when no page could be found)."""
    if page is None:
        return "unsure"
    centres = _ovals(page)
    if centres is None:
        return "not_sheet"
    rows = _regular_rows(centres)
    columns = _clusters([c[0] for c in centres], _COLUMN_GAP)
    full = [c for c in columns if c >= _FULL_ROWS]
    if len(full) >= _FULL_COLUMNS and rows >= _FULL_ROWS:
        return "sheet"
    if rows >= _PART_ROWS:
        return "unsure"
    return "not_sheet"
