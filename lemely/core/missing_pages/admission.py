"""Claim admission before any read: who is identified, who is asked for clearer photos.

v17 §1.3, §2, §2.1 and §3.1; build plan B3. The decision is pure and local: it reads what
the local readers saw on each image (``ImageEvidence``) and never a model's answer.
Q (the observed label) can corroborate a page's ordinal but never a paper's identity.

Order of outcomes, first match wins:

1. Not flagged: ``nothing_missing``. Ordinary marking is untouched (N1).
2. No readers wired, no images, or a duplicated image id: ``clearer_photos_needed``.
3. A readable conflicting code or a distinguishing layout of a sibling: a contradiction,
   which holds and offers repair.
4. A recognised answer sheet: ``answer_sheet_unsupported``. A sheet's own readings are
   ignored, so they can neither identify a paper nor contradict one.
5. Any other non-cover image without positive paper identity: ``clearer_photos_needed``.
6. Otherwise: identified.

Positive paper identity (Q1 B), per non-cover image, with no contradiction:
theory needs P (the full paper code) or a distinguishing LV; MCQ needs a distinguishing
LV, and a readable P may only agree. The theory code-only case is a recorded residual
(§3.1 m5), reported on its own in ``Admission.code_only``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lemely.core.missing_pages.evidence import ImageEvidence

Reason = tuple[str, str]
"""``(image_id, code)``; ``"*"`` stands for the whole record."""


class AdmissionKind(StrEnum):
    NOTHING_MISSING = "nothing_missing"
    CLEARER_PHOTOS_NEEDED = "clearer_photos_needed"
    ANSWER_SHEET_UNSUPPORTED = "answer_sheet_unsupported"
    HOLD_CONTRADICTION = "hold_contradiction"
    IDENTIFIED = "identified"


@dataclass(frozen=True, slots=True)
class Admission:
    """The outcome, with the images and codes behind any refusal.

    ``paper`` is set only when identified. ``pinned`` lists the images whose printed
    ordinal is proven (§3.1); it proves nothing about absence by itself. ``code_only``
    lists the theory images identified by their code alone.
    """

    kind: AdmissionKind
    paper: str | None = None
    reasons: tuple[Reason, ...] = ()
    pinned: tuple[tuple[str, int], ...] = ()
    code_only: tuple[str, ...] = ()


def pin_ordinal(evidence: ImageEvidence) -> int | None:
    """The page's ordinal if at least two of L/N/Q agree and no family dissents (§3.1).

    A family that has no answer (Q before a read) is not a vote. A disagreeing Q defeats
    L and N together, and any dissenting family unpins.
    """
    reads = [
        vote.ordinal
        for vote in (evidence.position, evidence.printed, evidence.observed)
        if vote.state == "reads"
    ]
    if len(reads) < 2 or len(set(reads)) != 1:
        return None
    return reads[0]


def _named(e: ImageEvidence) -> set[str]:
    return {vote.paper for vote in (e.code, e.layout) if vote.paper is not None}


def _conflicting(images: Sequence[ImageEvidence], claimed: str | None) -> list[Reason]:
    """Images naming a paper other than the claimed one, or disagreeing with themselves."""
    reference = claimed
    if reference is None:
        counts = Counter(paper for e in images for paper in _named(e))
        ranked = counts.most_common()
        if ranked and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]):
            reference = ranked[0][0]
    bad: list[Reason] = []
    for e in images:
        names = _named(e)
        if len(names) > 1 or (names and (reference is None or names != {reference})):
            bad.append((e.image_id, "conflicting_paper"))
    return bad


def _is_exempt_cover(e: ImageEvidence, position: int) -> bool:
    """A first-image cover with a positive layout and no ordinal of any kind (§3.1)."""
    return (
        position == 0
        and e.cover
        and e.position.state == "abstains"
        and e.printed.state == "abstains"
        and e.observed.state == "abstains"
    )


def _identity(
    e: ImageEvidence, fmt: Literal["theory", "mcq"] | None
) -> Literal["layout", "code"] | None:
    if e.layout.state == "names":
        return "layout"
    if fmt == "theory" and e.code.state == "names":
        return "code"
    return None


def decide_admission(
    *,
    flagged: bool,
    evidence: Sequence[ImageEvidence] | None,
    format: Literal["theory", "mcq"] | None,
    claimed_paper: str | None,
) -> Admission:
    """Decide the claim from the readers' evidence; ``None`` evidence means no readers.

    ``format`` is ``None`` while the paper is unconfirmed, and that is held to the
    stricter MCQ rule. ``claimed_paper`` is the paper confirmed in the claim, if any.
    """
    if not flagged:
        return Admission(AdmissionKind.NOTHING_MISSING)
    clearer = AdmissionKind.CLEARER_PHOTOS_NEEDED
    if evidence is None:
        return Admission(clearer, reasons=(("*", "no_readers"),))
    ids = [e.image_id for e in evidence]
    if len(set(ids)) != len(ids):
        return Admission(clearer, reasons=(("*", "duplicate_image"),))

    pages = [e for e in evidence if e.sheet != "sheet"]
    contradictions = _conflicting(pages, claimed_paper)
    if contradictions:
        return Admission(AdmissionKind.HOLD_CONTRADICTION, reasons=tuple(contradictions))
    sheets = tuple((e.image_id, "answer_sheet") for e in evidence if e.sheet == "sheet")
    if sheets:
        return Admission(AdmissionKind.ANSWER_SHEET_UNSUPPORTED, reasons=sheets)

    refusals: list[Reason] = []
    code_only: list[str] = []
    identified: list[ImageEvidence] = []
    for position, e in enumerate(evidence):
        if _is_exempt_cover(e, position):
            continue
        how = None if e.sheet == "unsure" else _identity(e, format)
        if how is None:
            refusals.append((e.image_id, "sheet_unsure" if e.sheet == "unsure" else "no_identity"))
            continue
        identified.append(e)
        if how == "code":
            code_only.append(e.image_id)
    if not identified and not refusals:
        refusals.append(("*", "no_question_pages"))
    if refusals:
        return Admission(clearer, reasons=tuple(refusals))

    paper = claimed_paper or next(iter(_named(identified[0])))
    pinned = tuple((e.image_id, n) for e in evidence if (n := pin_ordinal(e)) is not None)
    return Admission(
        AdmissionKind.IDENTIFIED,
        paper=paper,
        pinned=pinned,
        code_only=tuple(code_only),
    )
