"""Photographs in, ``ImageEvidence`` out: the one place the local readers are wired together.

Local only (v17 §3.1): no model call, and no student name or image leaves the process. The
readers ship switched off. With ``enabled=False`` nothing is read and the evidence is empty,
which the admission decision turns into the clearer-photos request for every flagged record.

Each photograph is decoded, its page located and registered once at the frame's size (for
layout and the answer-sheet check) and once at footer scale (for the printed number and
code). A photograph that cannot be decoded or has no clear whole page gets all-abstaining
evidence and an ``unsure`` sheet verdict: no positive identity, never a guess. A sibling
set that is not closed names no paper, because a missing sibling is a sibling the readers
could not tell this page apart from.

Q (the observed label) does not exist before a paid read, so it is always absent here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lemely.core.missing_pages.evidence import ImageEvidence, OrdinalVote, PaperVote
from lemely.io.page_readers.footer import read_code, read_number
from lemely.io.page_readers.frame import FOOT_SCALE, decode_gray, locate_page, register
from lemely.io.page_readers.layout import read_cover, read_layout, read_position
from lemely.io.page_readers.sheet import recognise_sheet

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lemely.core.missing_pages.evidence import SheetVerdict
    from lemely.io.page_readers.frame import Gray
    from lemely.io.page_readers.siblings import SiblingSet

_NO_PAPER = PaperVote("abstains")
_NO_ORDINAL = OrdinalVote("abstains")


def _unread(image_id: str, sheet: SheetVerdict = "unsure") -> ImageEvidence:
    return ImageEvidence(
        image_id=image_id,
        sheet=sheet,
        cover=False,
        code=_NO_PAPER,
        layout=_NO_PAPER,
        position=_NO_ORDINAL,
        printed=_NO_ORDINAL,
        observed=_NO_ORDINAL,
    )


def _agreed_paper(code: PaperVote, layout: PaperVote) -> str | None:
    """The paper P and LV name, when at least one names and none of them disagrees."""
    named = {vote.paper for vote in (code, layout) if vote.paper is not None}
    return named.pop() if len(named) == 1 else None


def _read_page(
    image_id: str, frame: Gray, foot: Gray, siblings: SiblingSet | None
) -> ImageEvidence:
    sheet = recognise_sheet(frame)
    if siblings is None or not siblings.closed:
        return _unread(image_id, sheet)
    code = read_code(foot, siblings)
    layout = read_layout(frame, siblings).paper
    paper = _agreed_paper(code, layout)
    return ImageEvidence(
        image_id=image_id,
        sheet=sheet,
        cover=read_cover(frame, siblings),
        code=code,
        layout=layout,
        position=read_position(frame, siblings, paper),
        printed=read_number(foot, siblings, paper),
        observed=_NO_ORDINAL,
    )


def read_evidence(
    photos: Sequence[tuple[str, bytes]], siblings: SiblingSet | None, *, enabled: bool
) -> tuple[ImageEvidence, ...]:
    """What the local readers saw on each ``(image_id, bytes)``, in order.

    Empty when the readers are switched off, so no flagged record can be identified.
    """
    if not enabled:
        return ()
    out: list[ImageEvidence] = []
    for image_id, data in photos:
        gray = decode_gray(data)
        quad = None if gray is None else locate_page(gray)
        if gray is None or quad is None:
            out.append(_unread(image_id))
            continue
        out.append(
            _read_page(
                image_id, register(gray, quad), register(gray, quad, scale=FOOT_SCALE), siblings
            )
        )
    return tuple(out)
