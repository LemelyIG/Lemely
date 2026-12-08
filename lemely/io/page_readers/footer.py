"""N and P: read the printed page number and the printed paper code.

Both are closed-set template reads, not OCR, made on the page registered at ``FOOT_SCALE``
and on stroke centre lines, so a blurred photograph and a crisp template agree. The
candidates are the page numbers of one paper (N) or the codes of the sibling papers (P),
cut from the blank PDFs by ``SiblingSet``. Sibling codes share almost every character, so P
decides only where the candidates differ; a one-digit difference that the photograph is too
blurred to show abstains. A hidden, cropped or foreign footer abstains too, instead of being
matched to the nearest code.

N never repeats P or L: it looks only at where a page number prints. The photograph is tried
upright and turned half a turn.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from lemely.core.missing_pages.evidence import OrdinalVote, PaperVote
from lemely.io.page_readers.frame import ink_map
from lemely.io.page_readers.matching import GlyphThresholds, Match, Template, code_vote, glyph_vote

if TYPE_CHECKING:
    from lemely.io.page_readers.frame import Gray, Ink
    from lemely.io.page_readers.siblings import SiblingSet

#: Footer reads run on a page registered at ``FOOT_SCALE`` times the layout frame: glyph
#: strokes are a few pixels there, so the tolerance (radius, shift) is in those pixels.
NUMBER_THRESHOLDS = GlyphThresholds(floor=0.55, margin=0.15, min_cells=12, radius=1, max_shift=12)
CODE_THRESHOLDS = GlyphThresholds(floor=0.55, margin=0.15, min_cells=12, radius=1, max_shift=12)


def _orientations(page: Gray) -> tuple[Ink, Ink]:
    ink = ink_map(page)
    return ink, np.rot90(ink, 2).copy()


def _unique(matches: list[Match]) -> Match:
    named = [m for m in matches if m.key is not None]
    if len({m.key for m in named}) == 1:
        return max(named, key=lambda m: m.recall)
    if named:
        return Match(None, None, "orientation_conflict")
    return matches[0]


def read_code(
    page: Gray, siblings: SiblingSet, *, thresholds: GlyphThresholds = CODE_THRESHOLDS
) -> PaperVote:
    """P: the full paper code printed on this page, among the set's papers, or abstain."""
    templates = list(siblings.code_templates.values())
    best = _unique(
        [code_vote(ink, templates, thresholds=thresholds) for ink in _orientations(page)]
    )
    if best.key is None:
        return PaperVote("abstains")
    return PaperVote("names", best.key)


def read_number(
    page: Gray,
    siblings: SiblingSet,
    paper: str | None,
    *,
    thresholds: GlyphThresholds = NUMBER_THRESHOLDS,
) -> OrdinalVote:
    """N: the page number printed on this page, among ``paper``'s numbered pages, or abstain."""
    if paper is None or paper not in siblings.papers:
        return OrdinalVote("abstains")
    templates = [
        Template(str(p.ordinal), n.top, n.left, n.ink)
        for p in siblings.pages(paper)
        if (n := p.number) is not None
    ]
    best = _unique(
        [glyph_vote(ink, templates, thresholds=thresholds) for ink in _orientations(page)]
    )
    if best.key is None:
        return OrdinalVote("abstains")
    return OrdinalVote("reads", int(best.key))
