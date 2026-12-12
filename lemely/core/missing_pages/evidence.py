"""What the local readers saw on one image (v17 §3.1).

Pure data: no disk, no network, no database, no model call. The readers that fill these
in live in ``lemely.io.page_readers``; the rules that read them are in ``admission``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SheetVerdict = Literal["sheet", "not_sheet", "unsure"]


@dataclass(frozen=True, slots=True)
class PaperVote:
    """A paper-identity reader's answer against a closed sibling set.

    ``names`` carries the one paper the reader is sure of. Anything short of sure is
    ``abstains``: a weak margin, a missing sibling, identical layouts, an unreadable or
    cropped code. Abstaining is not a contradiction and it is not identification.
    """

    state: Literal["names", "abstains"]
    paper: str | None = None

    def __post_init__(self) -> None:
        """A vote names a paper exactly when it is ``names``."""
        if (self.state == "names") != (self.paper is not None):
            raise ValueError("a vote names a paper exactly when its state is 'names'")


@dataclass(frozen=True, slots=True)
class OrdinalVote:
    """A page-order reader's answer: the page's ordinal in the paper, or no answer."""

    state: Literal["reads", "abstains"]
    ordinal: int | None = None

    def __post_init__(self) -> None:
        """A vote reads a positive ordinal exactly when it is ``reads``."""
        if (self.state == "reads") != (self.ordinal is not None):
            raise ValueError("a vote reads an ordinal exactly when its state is 'reads'")
        if self.ordinal is not None and self.ordinal < 1:
            raise ValueError("an ordinal is a positive page number")


@dataclass(frozen=True, slots=True)
class ImageEvidence:
    """Everything the readers say about one non-model-read image.

    Families (§3.1): ``position`` is L (local page registration), ``printed`` is N (the
    printed page number), ``observed`` is Q (the label or box a model read saw; it is
    absent before any paid read), ``code`` is P (the full local paper code) and
    ``layout`` is LV (the layout match against the closed sibling set). ``cover`` is a
    positive local cover layout; ``sheet`` is the answer-sheet recogniser's verdict.
    """

    image_id: str
    sheet: SheetVerdict
    cover: bool
    code: PaperVote
    layout: PaperVote
    position: OrdinalVote
    printed: OrdinalVote
    observed: OrdinalVote
