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
