"""Pearson Edexcel International GCSE Mathematics A: paper identity read off a cover page.

Covers the linear qualification (4MA1) and the modular one, ``4WM`` (owner decision 128):
the code every modular paper prints, with the unit as the paper (``4WM1H/01`` is unit 1,
Higher; ``4WM1H/01R`` is the regional paper). A question paper prints ``4WM1H/01R``; a mark
scheme or report may print ``(4WM1F) Paper 01``, ``4WM1/1F`` or ``(4WMA1) Paper 1HR``, and all of
those are read. The cash-in codes 4XMAF and 4XMAH are one award for both units of a tier, never
a paper, so they name no paper here. ``4XMA1`` is printed nowhere and is not accepted.

This module is pure text in, plain values out: no PDF, no model, no database. The
Cambridge parser keeps its own cover code (``0580/22``); a Pearson cover never reaches it.

The tier and R encoding (the one place it is written down)
==========================================================

A Cambridge paper is ``paper_number`` plus a ``paper_variant`` digit. A Pearson paper is
the paper (or modular unit) number, the tier (Foundation F or Higher H), and whether it is
a regional "R" paper (sat in listed countries; Egypt is not one of them, so Egypt candidates
sit the plain papers). The stores keep two small integers, so the tier and R go in
``paper_variant``, with no schema change::

    paper_number  1 or 2          paper 1 / paper 2 (modular: unit 1 / unit 2)
    paper_variant 1               Foundation        printed 1F, 2F
                  2               Higher            printed 1H, 2H
                  3               Foundation, R     printed 1FR, 2FR
                  4               Higher, R         printed 1HR, 2HR

Everything that writes or reads a Pearson ``paper_variant`` goes through
:class:`PearsonPaper` (``paper_variant`` / ``from_variant``); nothing else may spell the
numbers out. A Foundation paper is labelled ``theory_core`` and a Higher paper
``theory_extended`` (the nearest Cambridge tiers); no Pearson mathematics paper is
multiple choice.

Series
======

Pearson sat 4MA1 in January (to January 2023), May/June and Oct/Nov. :class:`PearsonSeries`
names all three and a cover read reports January as January. The stores cannot hold it yet:
see :attr:`PearsonSession.storable_month`. The cancelled May/June 2020 series was sat in
November 2020, so a cover that prints a May or June 2020 date reads as Oct/Nov 2020.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from lemely.core.loose_schemas import PaperType, SessionMonth

LINEAR_CODE = "4MA1"
MODULAR_CODE = "4WM"

#: Every spelling of the modular qualification or one of its units, upper case, no spaces:
#: ``4WM``, ``4WMA1`` (printed on some mark schemes), a unit (``4WM1``, ``4WM2H``, ``4WM1HR``)
#: and the printed reference (``4WM1H/01``, ``4WM2F/01R``).
_MODULAR_CODE_RE = re.compile(r"4WM(?:A1|[12](?:[FH](?:/01R?|R)?)?)?")


def canonical_subject_code(raw: str | None) -> str | None:
    """``4MA1`` or ``4WM`` for any spelling of a Pearson mathematics code, else ``None``.

    The cash-in codes (``4XMAF``, ``4XMAH``) and the unprinted ``4XMA1`` are not papers: ``None``.
    """
    if raw is None:
        return None
    code = re.sub(r"\s+", "", raw).upper()
    if code == LINEAR_CODE:
        return LINEAR_CODE
    if _MODULAR_CODE_RE.fullmatch(code):
        return MODULAR_CODE
    return None


class PearsonTier(StrEnum):
    FOUNDATION = "F"
    HIGHER = "H"


#: ``(tier, regional)`` to ``paper_variant``. The only table of the encoding.
_VARIANT: dict[tuple[PearsonTier, bool], int] = {
    (PearsonTier.FOUNDATION, False): 1,
    (PearsonTier.HIGHER, False): 2,
    (PearsonTier.FOUNDATION, True): 3,
    (PearsonTier.HIGHER, True): 4,
}
_FROM_VARIANT = {variant: form for form, variant in _VARIANT.items()}


@dataclass(frozen=True, slots=True)
class PearsonPaper:
    """One Pearson paper: code, paper (or unit) number, tier and whether it is an R paper."""

    subject_code: str
    paper_number: int
    tier: PearsonTier
    regional: bool = False

    def __post_init__(self) -> None:
        """Refuse a code or paper number outside the two Pearson mathematics qualifications."""
        if self.subject_code not in (LINEAR_CODE, MODULAR_CODE):
            raise ValueError(f"not a Pearson mathematics code: {self.subject_code!r}")
        if self.paper_number not in (1, 2):
            raise ValueError(f"Pearson mathematics has papers 1 and 2, got {self.paper_number}")

    @property
    def paper_variant(self) -> int:
        """The stored variant digit (see the module docstring)."""
        return _VARIANT[(self.tier, self.regional)]

    @classmethod
    def from_variant(cls, subject_code: str, paper_number: int, paper_variant: int) -> PearsonPaper:
        """Decode a stored ``paper_variant``; ``ValueError`` for a digit the encoding lacks."""
        form = _FROM_VARIANT.get(paper_variant)
        if form is None:
            raise ValueError(f"no Pearson paper has paper_variant {paper_variant}")
        return cls(subject_code, paper_number, form[0], form[1])

    @property
    def label(self) -> str:
        """The printed paper name: ``1F``, ``2HR``."""
        return f"{self.paper_number}{self.tier.value}{'R' if self.regional else ''}"

    @property
    def paper_type(self) -> PaperType:
        """Foundation reads as the Core label, Higher as Extended; never multiple choice."""
        if self.tier is PearsonTier.FOUNDATION:
            return PaperType.THEORY_CORE
        return PaperType.THEORY_EXTENDED


class PearsonSeries(StrEnum):
    """The sittings a Pearson cover names. Values match the proposed store names."""

    JANUARY = "january"
    MAY_JUNE = "may_june"
    OCT_NOV = "oct_nov"


@dataclass(frozen=True, slots=True)
class PearsonSession:
    series: PearsonSeries
    year: int

    @property
    def storable_month(self) -> SessionMonth | None:
        """The session month the stores can hold today, or ``None`` for a January paper.

        TODO(L9a, migration 0081): ``SessionMonth`` (``lemely/core/loose_schemas.py`` and
        ``lemely/db/models/enums.py``) has no January member. When migration 0081 adds it,
        map ``PearsonSeries.JANUARY`` to it here and delete the ``None`` branch; the test
        ``test_january_is_reported_but_not_stored`` then goes red on purpose and is replaced.
        Until then a January paper is identified and reported as January, and not stored.
        """
        if self.series is PearsonSeries.MAY_JUNE:
            return SessionMonth.MAY_JUNE
        if self.series is PearsonSeries.OCT_NOV:
            return SessionMonth.OCT_NOV
        return None


@dataclass(frozen=True, slots=True)
class PearsonCover:
    """What a cover names. ``paper`` or ``session`` is ``None`` when the cover does not say."""

    paper: PearsonPaper | None
    session: PearsonSession | None


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

# 4MA1/1F, 4MA1/2HR (question papers; mark schemes from Nov 2025 print it too).
_LINEAR_REF_RE = re.compile(r"\b4MA1\s*/\s*([12])([FH])(R?)\b", re.IGNORECASE)
# Modular units: unit, tier, then "/01" or "Paper 01", then R. Question papers print
# "4WM1H/01R"; mark schemes and reports "4WM1H/01" or "(4WM2F) Paper 01R".
_MODULAR_REF_RE = re.compile(
    r"\b4WM([12])([FH])\)?(?:\s*/|\s+Paper\s*:?)\s*0?1(R?)\b", re.IGNORECASE
)
# "4WM1/1F" (a report): the unit code, then the paper label.
_MODULAR_UNIT_LABEL_RE = re.compile(r"\b4WM([12])\s*/\s*([12])([FH])(R?)\b", re.IGNORECASE)
# "PAPER 1F", "Paper: 2HR", "(4MA1) Paper 1H".
_LABEL_RE = re.compile(r"\bPaper\s*:?\s*([12])([FH])(R?)\b", re.IGNORECASE)
# Any sign the cover is a Pearson mathematics one, with or without a paper.
_LINEAR_EVIDENCE_RE = re.compile(r"\b4MA1\b", re.IGNORECASE)
_MODULAR_EVIDENCE_RE = re.compile(r"\b4WM(?:A1|[12][FH]?)?\b", re.IGNORECASE)

_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_SERIES_BY_WORD: dict[str, PearsonSeries] = {
    "january": PearsonSeries.JANUARY,
    "winter": PearsonSeries.JANUARY,
    "may": PearsonSeries.MAY_JUNE,
    "june": PearsonSeries.MAY_JUNE,
    "summer": PearsonSeries.MAY_JUNE,
    "october": PearsonSeries.OCT_NOV,
    "november": PearsonSeries.OCT_NOV,
    "autumn": PearsonSeries.OCT_NOV,
}
# "Thursday 15 May 2025": the date of a question paper.
_DATE_RE = re.compile(r"\b\d{1,2}\s+(" + "|".join(_MONTHS) + r")\s+(20\d{2})\b", re.IGNORECASE)
# "Summer 2019", "January 2019", "November 2021": the series of a mark scheme.
_SERIES_RE = re.compile(
    r"\b(January|Winter|May|June|Summer|October|November|Autumn)\s+(20\d{2})\b", re.IGNORECASE
)
# "Updated October 2023" sits above the real "Summer 2023" on a revised mark scheme.
_UPDATED_RE = re.compile(r"\bUpdated\s+[A-Za-z]+\s+20\d{2}\b", re.IGNORECASE)
# Pearson cancelled the May/June 2020 series. The papers printed for it were sat in the
# November 2020 series: the question paper covers still print "19 May 2020" and "4 June 2020",
# the mark schemes and examiner reports say "November 2020", and the files are dated 4 and
# 6 November 2020. Seen in all 8 papers of the series; no mark scheme says Summer 2020.
_SAT_INSTEAD: dict[tuple[PearsonSeries, int], tuple[PearsonSeries, int]] = {
    (PearsonSeries.MAY_JUNE, 2020): (PearsonSeries.OCT_NOV, 2020),
}
_FOUNDATION_RE = re.compile(r"\bFoundation\s+Tier\b", re.IGNORECASE)
_HIGHER_RE = re.compile(r"\bHigher\s+Tier\b", re.IGNORECASE)


def _subject_of(text: str) -> str | None:
    linear = _LINEAR_EVIDENCE_RE.search(text) is not None
    modular = _MODULAR_EVIDENCE_RE.search(text) is not None
    if linear and not modular:
        return LINEAR_CODE
    if modular and not linear:
        return MODULAR_CODE
    return None  # no evidence, or both: never guess


def _read_paper(text: str, subject_code: str) -> PearsonPaper | None:
    """The one paper every printed form on the cover agrees on, else ``None``."""
    found: set[tuple[int, PearsonTier, bool]] = set()
    refs = (
        (_LINEAR_REF_RE,)
        if subject_code == LINEAR_CODE
        else (_MODULAR_REF_RE, _MODULAR_UNIT_LABEL_RE)
    )
    for pattern in (*refs, _LABEL_RE):
        for match in pattern.finditer(text):
            *unit, number, tier, regional = match.groups()
            if unit and unit[0] != number:
                return None  # "4WM2/1F": the unit and the label disagree, so neither is trusted
            found.add((int(number), PearsonTier(tier.upper()), regional != ""))
    if len(found) != 1:
        return None
    number, tier, regional = next(iter(found))
    return PearsonPaper(subject_code, number, tier, regional)


def _printed_tier(text: str) -> PearsonTier | None:
    """The tier the cover spells out in words, or ``None`` if it prints neither or both."""
    foundation = _FOUNDATION_RE.search(text) is not None
    higher = _HIGHER_RE.search(text) is not None
    if foundation == higher:
        return None
    return PearsonTier.FOUNDATION if foundation else PearsonTier.HIGHER


def _read_session(text: str) -> PearsonSession | None:
    """The series and year the cover names; a date and a series word must agree."""
    cleaned = _UPDATED_RE.sub(" ", text)
    found: set[tuple[PearsonSeries, int]] = set()
    for date in _DATE_RE.finditer(cleaned):
        series = _SERIES_BY_WORD.get(date.group(1).lower())
        if series is not None:
            found.add((series, int(date.group(2))))
    for word in _SERIES_RE.finditer(cleaned):
        found.add((_SERIES_BY_WORD[word.group(1).lower()], int(word.group(2))))
    if len(found) != 1:
        return None
    printed = next(iter(found))
    series, year = _SAT_INSTEAD.get(printed, printed)
    return PearsonSession(series, year)


def read_cover(text: str) -> PearsonCover | None:
    """What a cover's text says, or ``None`` when it is not a Pearson mathematics cover.

    A cover that is Pearson but names no paper (or two papers that disagree) gives a
    :class:`PearsonCover` with ``paper=None``: the caller decides; nothing here guesses.
    """
    subject = _subject_of(text)
    if subject is None:
        return None
    paper = _read_paper(text, subject)
    printed = _printed_tier(text)
    if paper is not None and printed is not None and printed is not paper.tier:
        paper = None  # "4MA1/1H" under "Foundation Tier": one of the two is a misread
    return PearsonCover(paper, _read_session(text))


def pearson_paper_type(cover_text: str) -> PaperType | None:
    """Paper type off a Pearson cover: Core label for Foundation, Extended for Higher.

    ``None`` when the cover names no tier, so the profile's fallback applies. Never MCQ,
    whatever else the cover says.
    """
    cover = read_cover(cover_text)
    if cover is not None and cover.paper is not None:
        return cover.paper.paper_type
    foundation = _FOUNDATION_RE.search(cover_text) is not None
    higher = _HIGHER_RE.search(cover_text) is not None
    if foundation and not higher:
        return PaperType.THEORY_CORE
    if higher and not foundation:
        return PaperType.THEORY_EXTENDED
    return None
