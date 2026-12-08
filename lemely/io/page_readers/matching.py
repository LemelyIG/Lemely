"""The shared vote behind L, LV, N and P: name a candidate only if the photo separates it.

A candidate is a boolean ink template placed at a position in the photo's frame. The vote
never trusts a good-looking total. It names the best candidate only when, against every
rival (a candidate of another group), the two are distinguishable at all and the photo
carries the best one's own ink and not the rival's:

* the cells only the best candidate prints and the cells only the rival prints (each
  tolerant to ``radius`` cells of misregistration) must each be at least ``min_cells``;
  otherwise the pair is indistinct (identical layouts, a missing difference) and the vote
  abstains;
* the photo must cover at least ``hit_floor`` of the best candidate's own cells and beat
  the rival's coverage by at least ``margin``.

Ink the photo has and no candidate prints (handwriting, noise) is never counted against a
candidate, and a rival's cells covered by handwriting only narrow the margin, so extra ink
can turn a name into an abstention. Deterministic; no randomness; inputs are not mutated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from lemely.io.page_readers.frame import Ink


@dataclass(frozen=True, slots=True, eq=False)
class Template:
    """Ink to look for: ``ink`` placed with its top-left corner at ``(top, left)``."""

    key: str
    top: int
    left: int
    ink: Ink


@dataclass(frozen=True, slots=True)
class VoteThresholds:
    """Frozen cut-offs. Chosen on synthetic fixtures only: not calibrated on real photos."""

    recall_floor: float = 0.60
    hit_floor: float = 0.70
    margin: float = 0.35
    min_cells: int = 20
    radius: int = 1
    max_shift: int = 2


@dataclass(frozen=True, slots=True)
class Match:
    """``key`` is the named candidate or ``None``; ``reason`` says why not."""

    key: str | None
    group: str | None
    reason: str
    recall: float = 0.0
    margin: float = 0.0


def _abstain(reason: str, recall: float = 0.0, margin: float = 0.0) -> Match:
    return Match(None, None, reason, recall, margin)


def dilate(ink: Ink, radius: int) -> Ink:
    """``ink`` grown by ``radius`` cells in every direction (a square window)."""
    if radius <= 0:
        return ink.copy()
    padded = np.pad(ink.astype(np.int32), radius)
    total = np.pad(np.cumsum(np.cumsum(padded, axis=0), axis=1), ((1, 0), (1, 0)))
    size = 2 * radius + 1
    h, w = ink.shape
    s = total[size : size + h, size : size + w]
    s = s - total[:h, size : size + w] - total[size : size + h, :w] + total[:h, :w]
    return np.asarray(s > 0, dtype=np.bool_)


def crop(array: Ink, top: int, left: int, height: int, width: int) -> Ink:
    """The ``height`` x ``width`` window at ``(top, left)``; cells outside ``array`` are False."""
    out = np.zeros((height, width), dtype=np.bool_)
    y0, x0 = max(top, 0), max(left, 0)
    y1, x1 = min(top + height, array.shape[0]), min(left + width, array.shape[1])
    if y0 < y1 and x0 < x1:
        out[y0 - top : y1 - top, x0 - left : x1 - left] = array[y0:y1, x0:x1]
    return out


def thin(ink: Ink, *, limit: int = 40) -> Ink:
    """The centre line of every stroke (Zhang-Suen thinning), so stroke width stops mattering.

    A photograph blurs a printed stroke wider than the crisp template it came from, so ink
    maps of the two differ in thickness but not in where the stroke runs. Thinning both
    to one-pixel lines compares the strokes themselves. Deterministic; at most ``limit``
    passes, which is far more than any stroke a page number or code has.
    """
    img = np.pad(ink, 1).astype(np.uint8)
    for _ in range(limit):
        removed = False
        for step in (0, 1):
            p2, p3, p4, p5 = img[:-2, 1:-1], img[:-2, 2:], img[1:-1, 2:], img[2:, 2:]
            p6, p7, p8, p9 = img[2:, 1:-1], img[2:, :-2], img[1:-1, :-2], img[:-2, :-2]
            core = img[1:-1, 1:-1]
            ring = (p2, p3, p4, p5, p6, p7, p8, p9)
            count = sum(n.astype(np.int16) for n in ring)
            turns = sum(
                ((a == 0) & (b == 1)).astype(np.int16)
                for a, b in zip(ring, (*ring[1:], ring[0]), strict=True)
            )
            if step == 0:
                edge = ((p2 * p4 * p6) == 0) & ((p4 * p6 * p8) == 0)
            else:
                edge = ((p2 * p4 * p8) == 0) & ((p2 * p6 * p8) == 0)
            gone = (core == 1) & (count >= 2) & (count <= 6) & (turns == 1) & edge
            if gone.any():
                removed = True
                core[gone] = 0
        if not removed:
            break
    return np.asarray(img[1:-1, 1:-1] == 1, dtype=np.bool_)


def _fits(photo: Ink, t: Template) -> bool:
    return t.ink.ndim == 2 and t.ink.size > 0 and photo.shape[0] > 0 and photo.shape[1] > 0


def _recall(photo_dil: Ink, t: Template, dy: int, dx: int) -> float:
    cells = int(t.ink.sum())
    if cells == 0:
        return 0.0
    window = crop(photo_dil, t.top + dy, t.left + dx, *t.ink.shape)
    return float((t.ink & window).sum() / cells)


def _best_shift(photo_dil: Ink, t: Template, limit: int) -> tuple[float, int, int]:
    best = (-1.0, 0, 0)
    for dy in range(-limit, limit + 1):
        for dx in range(-limit, limit + 1):
            score = _recall(photo_dil, t, dy, dx)
            if (score, -abs(dy) - abs(dx)) > (best[0], -abs(best[1]) - abs(best[2])):
                best = (score, dy, dx)
    return best


def _union(a: Template, b: Template) -> tuple[int, int, int, int]:
    top, left = min(a.top, b.top), min(a.left, b.left)
    bottom = max(a.top + a.ink.shape[0], b.top + b.ink.shape[0])
    right = max(a.left + a.ink.shape[1], b.left + b.ink.shape[1])
    return top, left, bottom - top, right - left


def _place(t: Template, top: int, left: int, height: int, width: int) -> Ink:
    canvas = np.zeros((height, width), dtype=np.bool_)
    y, x = t.top - top, t.left - left
    canvas[y : y + t.ink.shape[0], x : x + t.ink.shape[1]] = t.ink
    return canvas


def vote(
    photo: Ink,
    templates: Sequence[Template],
    *,
    groups: Mapping[str, str] | None = None,
    thresholds: VoteThresholds | None = None,
) -> Match:
    """Name the candidate the photo shows, or abstain with the reason.

    ``groups`` maps a key to its group: candidates of one group are never rivals (LV
    compares papers, so two pages of one paper do not contest each other); ``Match.group``
    is the winner's group. Without it every candidate is its own group.
    """
    cut = thresholds or VoteThresholds()
    group_of = (lambda k: groups.get(k, k)) if groups is not None else (lambda k: k)
    live = [t for t in templates if _fits(photo, t) and int(t.ink.sum()) >= 2 * cut.min_cells]
    if not live:
        return _abstain("no_candidates")
    photo_dil = dilate(photo, cut.radius)
    scored = sorted(
        ((_recall(photo_dil, t, 0, 0), i) for i, t in enumerate(live)), key=lambda s: (-s[0], s[1])
    )
    finalists = [
        (*_best_shift(photo_dil, live[i], cut.max_shift), i) for _, i in scored[:3]
    ]  # (recall, dy, dx, index)
    recall, dy, dx, index = max(finalists, key=lambda f: (f[0], -f[3]))
    if recall < cut.recall_floor:
        return _abstain("weak_match", recall)
    top = live[index]
    margin_seen = 1.0
    for rival in live:
        if group_of(rival.key) == group_of(top.key):
            continue
        r0, c0, h, w = _union(top, rival)
        mine = _place(top, r0, c0, h, w)
        theirs = _place(rival, r0, c0, h, w)
        only_mine = mine & ~dilate(theirs, cut.radius)
        only_theirs = theirs & ~dilate(mine, cut.radius)
        if int(only_mine.sum()) < cut.min_cells or int(only_theirs.sum()) < cut.min_cells:
            return _abstain("indistinct", recall)
        seen = crop(photo_dil, r0 + dy, c0 + dx, h, w)
        hit_mine = float((only_mine & seen).sum() / only_mine.sum())
        hit_theirs = float((only_theirs & seen).sum() / only_theirs.sum())
        if hit_mine < cut.hit_floor:
            return _abstain("weak_match", recall, hit_mine - hit_theirs)
        if hit_mine - hit_theirs < cut.margin:
            return _abstain("weak_margin", recall, hit_mine - hit_theirs)
        margin_seen = min(margin_seen, hit_mine - hit_theirs)
    return Match(top.key, group_of(top.key), "named", recall, margin_seen)


@dataclass(frozen=True, slots=True)
class GlyphThresholds:
    """Cut-offs for reading small printed marks (a page number, one digit of a code)."""

    floor: float = 0.55
    margin: float = 0.15
    min_cells: int = 12
    min_own: int = 24
    whole_floor: float = 0.75
    whole_margin: float = 0.20
    radius: int = 1
    max_shift: int = 12
    refine: int = 3


def soft_overlap(a: Ink, b: Ink, radius: int = 1) -> float:
    """How well two ink maps of one shape agree, with ``radius`` cells of tolerance.

    ``(|a within radius of b| + |b within radius of a|) / (|a| + |b|)``: 1.0 for the same
    mark, falling to about a half or less for a different glyph, and 0.0 if either is empty.
    """
    total = int(a.sum()) + int(b.sum())
    if total == 0 or not a.any() or not b.any():
        return 0.0
    both = int((a & dilate(b, radius)).sum()) + int((b & dilate(a, radius)).sum())
    return both / total


def _thin_window(photo: Ink, top: int, left: int, height: int, width: int, margin: int) -> Ink:
    """The photo around a place, thinned; ``margin`` cells of slack so a nudge stays inside."""
    return thin(crop(photo, top - margin, left - margin, height + 2 * margin, width + 2 * margin))


def _placed_best(
    area: Ink, margin: int, t: Template, shifts: Sequence[tuple[int, int]], radius: int
) -> float:
    """The best ``soft_overlap`` of ``t`` over ``shifts`` into ``area``, dilating each once."""
    area_dil = dilate(area, radius)
    t_dil = dilate(t.ink, radius)
    t_cells = int(t.ink.sum())
    best = -1.0
    for dy, dx in shifts:
        top, left = margin + dy, margin + dx
        window = crop(area, top, left, *t.ink.shape)
        w_cells = int(window.sum())
        if w_cells == 0 or t_cells == 0:
            best = max(best, 0.0)
            continue
        window_dil = crop(area_dil, top, left, *t.ink.shape)
        both = int((window & t_dil).sum()) + int((t.ink & window_dil).sum())
        best = max(best, both / (w_cells + t_cells))
    return best


def glyph_vote(
    photo: Ink, templates: Sequence[Template], *, thresholds: GlyphThresholds | None = None
) -> Match:
    """Name the one template whose whole mark the photo shows: for page numbers.

    Each template is placed where it prints, nudged by up to ``max_shift`` cells to the best
    fit, and scored by ``soft_overlap``. The best is named only if it scores at least
    ``floor`` and beats every other key's best by ``margin``.
    """
    cut = thresholds or GlyphThresholds()
    live = [t for t in templates if _fits(photo, t) and int(t.ink.sum()) >= cut.min_cells]
    if not live:
        return _abstain("no_candidates")
    reach = range(-cut.max_shift, cut.max_shift + 1)
    shifts = [(dy, dx) for dy in reach for dx in reach]
    scores: list[tuple[float, str]] = []
    for t in live:
        height, width = t.ink.shape
        area = _thin_window(photo, t.top, t.left, height, width, cut.max_shift)
        scores.append((_placed_best(area, cut.max_shift, t, shifts, cut.radius), t.key))
    scores.sort(key=lambda s: (-s[0], s[1]))
    best, key = scores[0]
    if best < cut.floor:
        return _abstain("weak_match", best)
    second = next((s for s, k in scores[1:] if k != key), 0.0)
    if best - second < cut.margin:
        return _abstain("weak_margin", best, best - second)
    return Match(key, key, "named", best, best - second)


def code_vote(
    photo: Ink, templates: Sequence[Template], *, thresholds: GlyphThresholds | None = None
) -> Match:
    """Name the printed code that the photo shows, deciding only where the codes differ.

    Sibling codes share almost every character, so scoring whole strings would drown the one
    differing digit in agreement. The templates are stroke centre lines. The photo is first
    aligned on the ink every candidate shares; then each candidate is scored by how much of
    its *own* ink (the strokes no other candidate prints) the photo shows. The best is named
    only if it covers at least ``floor`` of its own ink, and then only if the whole string is
    there (at least ``whole_floor``) and clearly more there than any other candidate's (by
    ``whole_margin``). A candidate with fewer than ``min_own`` cells of its own ink, or too
    little shared ink to align on, abstains: those codes cannot be told apart at this
    resolution (a one-digit difference between sibling codes is usually that case).
    """
    cut = thresholds or GlyphThresholds()
    live = [t for t in templates if _fits(photo, t) and int(t.ink.sum()) >= cut.min_cells]
    if len(live) < 2:
        return _abstain("no_candidates")
    r0 = min(t.top for t in live)
    c0 = min(t.left for t in live)
    height = max(t.top + t.ink.shape[0] for t in live) - r0
    width = max(t.left + t.ink.shape[1] for t in live) - c0
    planes = [_place(t, r0, c0, height, width) for t in live]
    shared = planes[0].copy()
    for plane in planes[1:]:
        shared &= dilate(plane, cut.radius)
    own = []
    for i, plane in enumerate(planes):
        others = np.zeros_like(plane)
        for j, other in enumerate(planes):
            if j != i:
                others |= other
        own.append(plane & ~dilate(others, cut.radius))
    if min(int(o.sum()) for o in own) < cut.min_own or int(shared.sum()) < cut.min_cells:
        return _abstain("indistinct")
    slack = cut.max_shift + cut.refine + 2
    area = _thin_window(photo, r0, c0, height, width, slack)
    photo_dil = dilate(area, cut.radius)
    best_fit, dy, dx = -1.0, 0, 0
    reach = range(-cut.max_shift, cut.max_shift + 1)
    for sy in reach:
        for sx in reach:
            seen = crop(photo_dil, slack + sy, slack + sx, height, width)
            fit = float((shared & seen).sum() / shared.sum())
            if fit > best_fit or (fit == best_fit and abs(sy) + abs(sx) < abs(dy) + abs(dx)):
                best_fit, dy, dx = fit, sy, sx
    if best_fit < cut.floor:
        return _abstain("weak_match", best_fit)
    seen = crop(photo_dil, slack + dy, slack + dx, height, width)
    hits = sorted(
        ((float((o & seen).sum() / o.sum()), i) for i, o in enumerate(own)),
        key=lambda h: (-h[0], h[1]),
    )
    best, index = hits[0]
    if best < cut.floor:
        return _abstain("weak_match", best)
    # The strokes it owns are there; now the whole string must be there, and clearly more
    # than any other candidate's. This keeps a code the set does not print (a near-miss that
    # shares some characters) from being named for the candidate it happens to resemble, and
    # it also covers two candidates both showing their own strokes: the whole-string margin
    # can never exceed the margin between their own strokes, so a separate own-ink margin
    # would only repeat it.
    whole = []
    for plane in planes:
        top_fit = 0.0
        for ry in range(-2, 3):
            for rx in range(-2, 3):
                near = crop(photo_dil, slack + dy + ry, slack + dx + rx, height, width)
                top_fit = max(top_fit, float((plane & near).sum() / plane.sum()))
        whole.append(top_fit)
    rivals = max(w for i, w in enumerate(whole) if i != index)
    if whole[index] < cut.whole_floor or whole[index] - rivals < cut.whole_margin:
        return _abstain("weak_whole", whole[index], whole[index] - rivals)
    return Match(live[index].key, live[index].key, "named", best, best - hits[1][0])
