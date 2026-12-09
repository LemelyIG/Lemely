"""How a Pearson Edexcel paper is stored in the Cambridge-shaped ``papers`` identity.

This module is the one place the convention is written down. Scan detection, boundaries, the
timetable, the catalogue and the corpus import these helpers rather than restating it.

``papers`` is identified by ``(board, subject_code, session_month, session_year,
paper_number, paper_variant)``. Cambridge fills the last two from the two digits of its paper
code (``0580/42`` is paper 4, variant 2). Pearson International GCSE Mathematics A (``4MA1``;
the modular route is ``4WM``) prints a paper number plus a tier instead: ``1F``,
``1H``, ``2F``, ``2H``, and the regional ``R`` papers ``1FR``, ``1HR``, ``2FR``, ``2HR``. The
tier and the R flag need no column of their own. They ride in ``paper_variant``:

=============  ============  ==============================================
paper label    paper_number  paper_variant
=============  ============  ==============================================
``1F`` ``2F``  1 or 2        1  (Foundation)
``1H`` ``2H``  1 or 2        2  (Higher)
``1FR`` ...    1 or 2        3  (Foundation, regional R paper)
``1HR`` ...    1 or 2        4  (Higher, regional R paper)
=============  ============  ==============================================

Eight papers, eight distinct column pairs, so ``uq_papers_identity`` keeps them apart. R papers
have their own question papers, mark schemes and grade boundaries, which is why they are
separate rows rather than a flag on the plain paper. Pearson's modular units map the same
way, under subject code ``4WM`` (Mathematics A (Modular)): unit 1 or 2 is ``paper_number``,
Foundation or Higher is the tier, and units have R papers too (``4WM1H/01`` is paper 1,
variant 2; ``4WM1H/01R`` is paper 1, variant 4).

Why ``4WM`` and not ``4XMA1``. Every modular question paper, mark scheme and examiner report
prints its reference as ``4WM<unit><tier>/01`` under the title "Mathematics A (Modular)". The
qualification's cash-in codes are ``4XMAF`` and ``4XMAH`` (a combined award of unit 1 and unit
2, one per tier, so never a paper). ``4XMA1`` is printed nowhere by Pearson.

Series. Pearson's January series is the one new ``SessionMonth`` (``january``, migration 0081).
June is stored as ``may_june`` and November (and the one October/November 2020 series) as
``oct_nov``, the same members Cambridge uses.

File stems mirror Cambridge's ``<subject>_<session><yy>_<ms|qp>_<paper>``, with the Pearson
paper label as the tail: ``4MA1_j19_ms_1H`` is the January 2019 Higher paper 1 mark scheme.
The session letters are ``j`` January, ``s`` June, ``w`` November. Pearson sat no February or
March series, so ``m`` is not a Pearson letter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

from lemely.core.exam_codes import PEARSON_SUBJECT_CODES as PEARSON_SUBJECT_CODES
from lemely.db.models.enums import SessionMonth

PearsonTier = Literal["F", "H"]

#: The modular subject code. Its units are printed ``4WM1F``, ``4WM2F``, ``4WM1H``, ``4WM2H``.
MODULAR_SUBJECT_CODE: Final = "4WM"

#: ``paper_variant`` for each (tier, regional) pair. The reverse map is derived from it.
_VARIANT_BY_FLAVOUR: Final[dict[tuple[PearsonTier, bool], int]] = {
    ("F", False): 1,
    ("H", False): 2,
    ("F", True): 3,
    ("H", True): 4,
}
_FLAVOUR_BY_VARIANT: Final[dict[int, tuple[PearsonTier, bool]]] = {
    variant: flavour for flavour, variant in _VARIANT_BY_FLAVOUR.items()
}

#: Papers per series: Paper 1 and Paper 2 (or modular unit 1 and 2).
_PAPERS: Final[tuple[int, ...]] = (1, 2)

#: Session letter in a Pearson stem. Cambridge's ``m`` (Feb/Mar) is deliberately absent.
SESSION_BY_LETTER: Final[dict[str, SessionMonth]] = {
    "j": SessionMonth.january,
    "s": SessionMonth.may_june,
    "w": SessionMonth.oct_nov,
}
LETTER_BY_SESSION: Final[dict[SessionMonth, str]] = {
    month: letter for letter, month in SESSION_BY_LETTER.items()
}

_LABEL_RE: Final = re.compile(r"(?P<paper>[12])(?P<tier>[FH])(?P<regional>R?)", re.IGNORECASE)
_STEM_RE: Final = re.compile(
    r"(?P<subject>4MA1|4WM)_(?P<session>[jsw])(?P<year>\d{2})_(?P<kind>ms|qp)_(?P<label>[12][FH]R?)",
    re.IGNORECASE,
)
# `4WM1H`, `4WM1HR`, and the printed paper reference `4WM1H/01` / `4WM1H/01R` (the `/01` is the
# assessment component, always 01, and is not part of a paper's identity).
_UNIT_RE: Final = re.compile(
    r"4WM(?P<label>[12][FH])(?:/01(?P<printed_r>R)?|(?P<plain_r>R))?", re.IGNORECASE
)
_KINDS: Final[frozenset[str]] = frozenset({"ms", "qp"})


@dataclass(frozen=True, slots=True)
class PearsonPaperCode:
    """A Pearson paper as printed: paper 1 or 2, Foundation or Higher, plain or regional R."""

    paper: int
    tier: PearsonTier
    regional: bool = False

    def __post_init__(self) -> None:
        """Refuse a code outside the convention rather than store a row nobody can read."""
        if self.paper not in _PAPERS or (self.tier, self.regional) not in _VARIANT_BY_FLAVOUR:
            msg = f"not a Pearson paper: paper={self.paper!r} tier={self.tier!r}"
            raise ValueError(msg)

    @property
    def label(self) -> str:
        """The printed label: ``1F``, ``2H``, ``1FR``, ``2HR``."""
        return f"{self.paper}{self.tier}{'R' if self.regional else ''}"


def is_pearson_subject(subject_code: str) -> bool:
    """True for the codes this convention covers (``4MA1`` and ``4WM``)."""
    return subject_code.upper() in PEARSON_SUBJECT_CODES


def parse_unit_label(label: str) -> PearsonPaperCode:
    """``"4WM2H"`` to ``PearsonPaperCode(2, "H")``: a modular unit is a paper by another name.

    Reads the compact forms (``4WM1H``, ``4WM1HR``) and the printed paper reference
    (``4WM1H/01``, ``4WM1H/01R``). ``ValueError`` outside the unit codes Pearson prints: unit 1 or
    2, Foundation or Higher, plain or regional R.
    """
    match = _UNIT_RE.fullmatch(label)
    if match is None:
        msg = f"not a Pearson modular unit code: {label!r}"
        raise ValueError(msg)
    regional = bool(match.group("printed_r") or match.group("plain_r"))
    return parse_paper_label(f"{match.group('label')}{'R' if regional else ''}")


def format_unit_label(code: PearsonPaperCode) -> str:
    """The compact modular unit code for ``code``: ``4WM1F``, ``4WM2HR``."""
    return f"{MODULAR_SUBJECT_CODE}{code.label}"


def paper_code_to_columns(code: PearsonPaperCode) -> tuple[int, int]:
    """``(paper_number, paper_variant)`` for a Pearson paper."""
    return code.paper, _VARIANT_BY_FLAVOUR[(code.tier, code.regional)]


def columns_to_paper_code(paper_number: int, paper_variant: int) -> PearsonPaperCode:
    """The Pearson paper stored as ``(paper_number, paper_variant)``; ``ValueError`` if none."""
    flavour = _FLAVOUR_BY_VARIANT.get(paper_variant)
    if paper_number not in _PAPERS or flavour is None:
        msg = f"not a Pearson paper: paper_number={paper_number!r} paper_variant={paper_variant!r}"
        raise ValueError(msg)
    tier, regional = flavour
    return PearsonPaperCode(paper_number, tier, regional)


def parse_paper_label(label: str) -> PearsonPaperCode:
    """``"2hr"`` to ``PearsonPaperCode(2, "H", True)``; ``ValueError`` outside the convention."""
    match = _LABEL_RE.fullmatch(label)
    if match is None:
        msg = f"not a Pearson paper label: {label!r}"
        raise ValueError(msg)
    tier = match.group("tier").upper()
    return PearsonPaperCode(
        int(match.group("paper")),
        "H" if tier == "H" else "F",
        bool(match.group("regional")),
    )


@dataclass(frozen=True, slots=True)
class PearsonStem:
    """The parts of a Pearson file stem, with the paper already read as a code."""

    subject_code: str
    session_month: SessionMonth
    session_year: int
    kind: str
    code: PearsonPaperCode

    @property
    def paper_number(self) -> int:
        """``papers.paper_number`` for this stem."""
        return paper_code_to_columns(self.code)[0]

    @property
    def paper_variant(self) -> int:
        """``papers.paper_variant`` for this stem."""
        return paper_code_to_columns(self.code)[1]


def parse_pearson_stem(stem: str) -> PearsonStem | None:
    """Read ``4MA1_j19_ms_1H``; ``None`` if the stem is not in the Pearson convention."""
    match = _STEM_RE.fullmatch(stem)
    if match is None:
        return None
    return PearsonStem(
        subject_code=match.group("subject").upper(),
        session_month=SESSION_BY_LETTER[match.group("session").lower()],
        session_year=2000 + int(match.group("year")),
        kind=match.group("kind").lower(),
        code=parse_paper_label(match.group("label")),
    )


def format_pearson_stem(
    subject_code: str,
    session_month: SessionMonth,
    session_year: int | None,
    paper_number: int,
    paper_variant: int,
    *,
    kind: str = "ms",
) -> str | None:
    """Write the stem for a Pearson paper's columns; ``None`` if they are not Pearson's.

    ``None`` (never a guess) for a subject outside the convention, a session Pearson did not
    sit, a missing or out-of-range year, an unknown kind or a ``paper_variant`` outside the
    F/H/R encoding.
    """
    letter = LETTER_BY_SESSION.get(session_month)
    if (
        kind not in _KINDS
        or letter is None
        or not is_pearson_subject(subject_code)
        or session_year is None
        or not 2000 <= session_year <= 2099
    ):
        return None
    try:
        code = columns_to_paper_code(paper_number, paper_variant)
    except ValueError:
        return None
    return f"{subject_code.upper()}_{letter}{session_year % 100:02d}_{kind}_{code.label}"
