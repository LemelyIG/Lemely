"""L and LV: which page of which paper does this photograph's layout show.

``read_layout`` is LV (v17 §1.3, §3.1): the layout of the photographed page against every
page of a closed sibling set, grouped by paper. It names a paper only if the best page beats
every page of every other paper on that paper's own ink (see ``matching.vote``). The
printed code and page number are masked out of the templates, so LV never repeats P or N.
A set that is not closed, identical layouts, a weak margin or a cropped page all abstain.

``read_position`` is L: which page of one paper this is, again from layout alone.
``read_cover`` is the positive cover layout the cover exemption needs: the sibling covers
may look alike, so the covers of the whole set count as one group against the question
pages, not as separate papers.

Each function tries the page upright and turned half a turn (a photograph can be either way
up) and names only if exactly one orientation, or both with the same answer, names.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from lemely.core.missing_pages.evidence import OrdinalVote, PaperVote
from lemely.io.page_readers.frame import coarsen, ink_map
from lemely.io.page_readers.matching import Match, Template, VoteThresholds, vote

if TYPE_CHECKING:
    from lemely.io.page_readers.frame import Gray, Ink
    from lemely.io.page_readers.siblings import ReferencePage, SiblingSet

_SEP = "#"


def _key(page: ReferencePage) -> str:
    return f"{page.paper}{_SEP}{page.ordinal}"


def _split(key: str) -> tuple[str, int]:
    paper, ordinal = key.rsplit(_SEP, 1)
    return paper, int(ordinal)


def _orientations(page: Gray) -> tuple[Ink, Ink]:
    ink = coarsen(ink_map(page))
    return ink, np.rot90(ink, 2).copy()


def _best(matches: list[Match]) -> Match:
    """The one named match, a tie on the same group, or an abstention for a conflict."""
    named = [m for m in matches if m.key is not None]
    if not named:
        return min(matches, key=lambda m: m.reason)
    if len({m.group for m in named}) > 1:
        return Match(None, None, "orientation_conflict")
    return max(named, key=lambda m: m.recall)


@dataclass(frozen=True, slots=True)
class LayoutRead:
    paper: PaperVote
    match: Match


def read_layout(
    page: Gray, siblings: SiblingSet, *, thresholds: VoteThresholds | None = None
) -> LayoutRead:
    """LV: the paper whose layout this page shows, or an abstention."""
    if not siblings.closed:
        return LayoutRead(PaperVote("abstains"), Match(None, None, "set_not_closed"))
    if not siblings.layout_decides:  # a lone paper has no sibling to be told apart from
        return LayoutRead(PaperVote("abstains"), Match(None, None, "lone_paper"))
    pages = [p for paper in siblings.papers for p in siblings.pages(paper)]
    templates = [Template(_key(p), 0, 0, p.layout) for p in pages]
    groups = {_key(p): p.paper for p in pages}
    best = _best(
        [vote(ink, templates, groups=groups, thresholds=thresholds) for ink in _orientations(page)]
    )
    if best.key is None or best.group is None:
        return LayoutRead(PaperVote("abstains"), best)
    return LayoutRead(PaperVote("names", best.group), best)


def read_cover(
    page: Gray, siblings: SiblingSet, *, thresholds: VoteThresholds | None = None
) -> bool:
    """Whether this is positively a cover of the set: its layout beats every question page."""
    pages = [p for paper in siblings.papers for p in siblings.pages(paper)]
    if not any(p.cover for p in pages) or all(p.cover for p in pages):
        return False
    templates = [Template(_key(p), 0, 0, p.layout) for p in pages]
    groups = {_key(p): "cover" if p.cover else _key(p) for p in pages}
    best = _best(
        [vote(ink, templates, groups=groups, thresholds=thresholds) for ink in _orientations(page)]
    )
    return best.key is not None and best.group == "cover"


def read_position(
    page: Gray,
    siblings: SiblingSet,
    paper: str | None,
    *,
    thresholds: VoteThresholds | None = None,
) -> OrdinalVote:
    """L: the ordinal of this page in ``paper`` from layout alone, or an abstention.

    A cover has no ordinal to report; it is reported by ``read_cover``.
    """
    if paper is None or paper not in siblings.papers:
        return OrdinalVote("abstains")
    pages = siblings.pages(paper)
    templates = [Template(_key(p), 0, 0, p.layout) for p in pages]
    best = _best([vote(ink, templates, thresholds=thresholds) for ink in _orientations(page)])
    if best.key is None:
        return OrdinalVote("abstains")
    _, ordinal = _split(best.key)
    if any(p.cover for p in pages if p.ordinal == ordinal):
        return OrdinalVote("abstains")
    return OrdinalVote("reads", ordinal)
