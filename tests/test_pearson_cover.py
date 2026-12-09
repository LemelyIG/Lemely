"""lemely.io.det.pearson: cover reading and the tier/R encoding.

Cover strings are copied from real Pearson 4MA1 covers (shortened). The modular cover is the
one exception: no modular paper is public yet, so it is built from the unit codes in
Pearson's specification and timetable and is named as such.
"""

from __future__ import annotations

import pytest

from lemely.core.loose_schemas import PaperType
from lemely.db.models.enums import ExamBoard, SessionMonth, session_month_choices
from lemely.db.pearson_paper import (
    _VARIANT_BY_FLAVOUR,
    PearsonPaperCode,
    columns_to_paper_code,
    paper_code_to_columns,
)
from lemely.io.det.pearson import (
    _VARIANT,
    LINEAR_CODE,
    MODULAR_CODE,
    PearsonPaper,
    PearsonSeries,
    PearsonSession,
    PearsonTier,
    canonical_subject_code,
    pearson_paper_type,
    read_cover,
)

F, H = PearsonTier.FOUNDATION, PearsonTier.HIGHER
MAY, JAN, NOV = PearsonSeries.MAY_JUNE, PearsonSeries.JANUARY, PearsonSeries.OCT_NOV

# --- real covers -------------------------------------------------------------------------

QP_MAY_2025_1F = """Please check the examination details below before entering your candidate info
Pearson Edexcel International GCSE
Thursday 15 May 2025
Paper 4MA1/1F
Morning (Time: 2 hours)
reference
Mathematics A
PAPER 1F
Foundation Tier
©2025 Pearson Education Ltd.
"""

QP_MAY_2018_1F = """Write your name here
Pearson Edexcel Centre Number Candidate Number
International GCSE
Mathematics A
Level 1/2
Paper 1F
Foundation Tier
Thursday 24 May 2018 – Morning Paper Reference
4MA1/1F
Time: 2 hours
"""  # noqa: RUF001 (the real cover prints an en dash)

QP_JAN_2020_1FR = """Pearson Edexcel
International GCSE
Tuesday 7 January 2020
Morning (Time: 2 hours) Paper Reference 4MA1/1FR
Mathematics A
Paper 1FR
Foundation Tier
"""

QP_NOV_2024_2H = """Pearson Edexcel International GCSE
Friday 8 November 2024
Morning (Time: 2 hours) Paper 4MA1/2H
reference
Mathematics A
PAPER 2H
Higher Tier
"""

# The 2021 question papers print no date at all.
QP_2021_NO_DATE_1H = """Pearson Edexcel
International GCSE
Paper 4MA1/1H
Time 2 hours
reference
Mathematics A
PAPER 1H
Higher Tier
"""

MS_SUMMER_2019_1F = """Mark Scheme (Results)
Summer 2019
Pearson Edexcel International GCSE
In Mathematics A (4MA1) Paper 1F
"""

MS_JAN_2019_1FR = """Mark Scheme (Results)
January 2019
Pearson Edexcel International GCSE
In Mathematics A (4MA1) Foundation Tier
Paper 1FR
"""

MS_UPDATED_2023_1H = """Mark Scheme (Results)
Updated October 2023
Summer 2023
Pearson Edexcel International GCSE
In Mathematics A (4MA1) Paper 1H
"""

MS_NOV_2025_2H = """Mark Scheme (Results)
November 2025
Pearson Edexcel Internation al GCSE In Mathematics A
4MA1/2H
"""

MS_STANDARDISATION_JAN_2021_1FR = """Mark Scheme (Standardisation)
January 2021
Pearson Edexcel International GCSE
Mathematics A (4MA1)
Paper 1FR
"""

# The cancelled May/June 2020 series: the papers were printed for 19 May 2020 and sat in
# November 2020 (the mark schemes and reports say "November 2020").
QP_MAY_2020_CANCELLED_1FR = """\
Please check the examination details below before entering your candidate information
Pearson Edexcel
International GCSE
Tuesday 19 May 2020
Morning (Time: 2 hours) Paper Reference 4MA1/1FR
Mathematics A
Paper 1FR
Foundation Tier
"""

# Modular covers, copied from the real 2025 papers (shortened). A question paper prints the
# unit reference ("4WM1H/01R"); the mark schemes and reports print it in four other ways.
QP_MODULAR_MAY_2025_1HR = """\
Please check the examination details below before entering your candidate information
Pearson Edexcel International GCSE (9-1)
Thursday 15 May 2025
Morning (Time: 2 hours)
4WM1H/01R
Paper
reference
Mathematics A (Modular)
UNIT 1H
Higher Tier
"""

QP_MODULAR_NOV_2025_2F = """\
Please check the examination details below before entering your candidate information
Pearson Edexcel International GCSE (9\u20131)
Friday 7 November 2025
Morning (Time: 2 hours)
4WM2F/01
Paper
reference
Mathematics A (Modular)
UNIT 2F
Foundation Tier
"""

MS_MODULAR_SUMMER_2025_1F = """Mark Scheme (Results)
Summer 2025
Pearson Edexcel International GCSE
In Mathematics A Modular (4WM1F) Paper 01
Unit 1F Foundation Tier
"""

MS_MODULAR_SUMMER_2025_2FR = """Mark Scheme (Results)
Summer 2025
Pearson Edexcel International GCSE
In Mathematics A (4WM2F) Paper 01R
"""

# The 4WMA1 spelling is printed too, on a mark scheme whose paper is "1HR".
MS_MODULAR_SUMMER_2025_1HR = """Mark Scheme (Results)
Summer 2025
Pearson Edexcel International GCSE
In Mathematics A (4WMA1) Paper 1HR
"""

ER_MODULAR_NOV_2025_1H = """November 2025
Pearson Edexcel International GCSE In Mathematics A
4WM1H/01
"""

ER_MODULAR_NOV_2025_1F = """November 2025
Pearson Edexcel International GCSE In Mathematics
4WM1/1F
"""

ER_MODULAR_SUMMER_2025_1FR = """Summer 2025
Pearson Edexcel International GCSE
In Mathematics A (4WM1) Paper 1FR
"""

# A cash-in award covers both units of a tier; it is never a paper.
CASH_IN_COVER = """Pearson Edexcel International GCSE
Mathematics A (Modular)
Certification code 4XMAH
"""


@pytest.mark.parametrize(
    ("cover", "paper", "session"),
    [
        (QP_MAY_2025_1F, (LINEAR_CODE, 1, F, False), (MAY, 2025)),
        (QP_MAY_2018_1F, (LINEAR_CODE, 1, F, False), (MAY, 2018)),
        (QP_JAN_2020_1FR, (LINEAR_CODE, 1, F, True), (JAN, 2020)),
        (QP_NOV_2024_2H, (LINEAR_CODE, 2, H, False), (NOV, 2024)),
        (QP_2021_NO_DATE_1H, (LINEAR_CODE, 1, H, False), None),
        (MS_SUMMER_2019_1F, (LINEAR_CODE, 1, F, False), (MAY, 2019)),
        (MS_JAN_2019_1FR, (LINEAR_CODE, 1, F, True), (JAN, 2019)),
        (MS_UPDATED_2023_1H, (LINEAR_CODE, 1, H, False), (MAY, 2023)),
        (MS_NOV_2025_2H, (LINEAR_CODE, 2, H, False), (NOV, 2025)),
        (MS_STANDARDISATION_JAN_2021_1FR, (LINEAR_CODE, 1, F, True), (JAN, 2021)),
        (QP_MODULAR_MAY_2025_1HR, (MODULAR_CODE, 1, H, True), (MAY, 2025)),
        (QP_MODULAR_NOV_2025_2F, (MODULAR_CODE, 2, F, False), (NOV, 2025)),
        (MS_MODULAR_SUMMER_2025_1F, (MODULAR_CODE, 1, F, False), (MAY, 2025)),
        (MS_MODULAR_SUMMER_2025_2FR, (MODULAR_CODE, 2, F, True), (MAY, 2025)),
        (MS_MODULAR_SUMMER_2025_1HR, (MODULAR_CODE, 1, H, True), (MAY, 2025)),
        (ER_MODULAR_NOV_2025_1H, (MODULAR_CODE, 1, H, False), (NOV, 2025)),
        (ER_MODULAR_NOV_2025_1F, (MODULAR_CODE, 1, F, False), (NOV, 2025)),
        (ER_MODULAR_SUMMER_2025_1FR, (MODULAR_CODE, 1, F, True), (MAY, 2025)),
        (QP_MAY_2020_CANCELLED_1FR, (LINEAR_CODE, 1, F, True), (NOV, 2020)),
    ],
)
def test_a_cover_names_its_paper_and_series(
    cover: str,
    paper: tuple[str, int, PearsonTier, bool],
    session: tuple[PearsonSeries, int] | None,
) -> None:
    read = read_cover(cover)
    assert read is not None and read.paper is not None
    assert (
        read.paper.subject_code,
        read.paper.paper_number,
        read.paper.tier,
        read.paper.regional,
    ) == paper
    got = None if read.session is None else (read.session.series, read.session.year)
    assert got == session


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Cambridge IGCSE\n0625/42 Mark Scheme\nMaximum Mark: 80\n",
        "Pearson Edexcel International GCSE Chemistry\nPaper reference 4CH1/1C\n",
        # The legacy wave (4MA0) is outside the 2019 window and is not read as 4MA1.
        "Pearson Edexcel International GCSE\nMathematics A\nPaper Reference 4MA0/1F\n",
    ],
)
def test_other_covers_are_not_pearson_mathematics(text: str) -> None:
    assert read_cover(text) is None


def test_a_paper_that_two_printed_forms_disagree_on_is_not_guessed() -> None:
    cover = QP_MAY_2025_1F.replace("PAPER 1F", "PAPER 1H")
    read = read_cover(cover)
    assert read is not None and read.paper is None
    assert read.session is not None and read.session.year == 2025  # the session still reads


def test_linear_and_modular_evidence_together_name_no_paper() -> None:
    read = read_cover(QP_MAY_2025_1F + "Paper reference 4WM1F/01\n")
    assert read is None


def test_a_date_and_series_word_that_disagree_name_no_session() -> None:
    read = read_cover(QP_MAY_2025_1F + "Mark Scheme November 2025\n")
    assert read is not None and read.paper is not None and read.session is None


# --- the encoding ------------------------------------------------------------------------


def test_the_variant_table_is_the_documented_one() -> None:
    assert [
        PearsonPaper(LINEAR_CODE, 1, F).paper_variant,
        PearsonPaper(LINEAR_CODE, 1, H).paper_variant,
    ] == [
        1,
        2,
    ]
    assert PearsonPaper(LINEAR_CODE, 2, F, regional=True).paper_variant == 3
    assert PearsonPaper(LINEAR_CODE, 2, H, regional=True).paper_variant == 4


@pytest.mark.parametrize("code", [LINEAR_CODE, MODULAR_CODE])
@pytest.mark.parametrize("number", [1, 2])
def test_every_paper_round_trips_through_its_variant(code: str, number: int) -> None:
    seen: set[int] = set()
    for tier in (F, H):
        for regional in (False, True):
            paper = PearsonPaper(code, number, tier, regional)
            assert PearsonPaper.from_variant(code, number, paper.paper_variant) == paper
            seen.add(paper.paper_variant)
    assert seen == {1, 2, 3, 4}


@pytest.mark.parametrize("variant", [0, 5, 9])
def test_a_variant_outside_the_encoding_is_refused(variant: int) -> None:
    with pytest.raises(ValueError, match="paper_variant"):
        PearsonPaper.from_variant(LINEAR_CODE, 1, variant)


def test_labels_match_the_printed_names() -> None:
    assert PearsonPaper(LINEAR_CODE, 1, F).label == "1F"
    assert PearsonPaper(LINEAR_CODE, 2, H, regional=True).label == "2HR"


@pytest.mark.parametrize(("code", "number"), [("4MA0", 1), ("0580", 1), (LINEAR_CODE, 3)])
def test_a_paper_outside_the_qualification_is_refused(code: str, number: int) -> None:
    with pytest.raises(ValueError, match=r"Pearson|papers 1 and 2"):
        PearsonPaper(code, number, F)


# --- January -----------------------------------------------------------------------------


def test_january_is_read_as_january_and_stores() -> None:
    """Migration 0081 gave the stores a ``january`` session month; a January cover stores."""
    read = read_cover(MS_JAN_2019_1FR)
    assert read is not None and read.session is not None
    assert read.session.series is PearsonSeries.JANUARY
    assert read.session.storable_month is SessionMonth.january


def test_the_other_series_are_storable() -> None:
    may = read_cover(QP_MAY_2025_1F)
    nov = read_cover(QP_NOV_2024_2H)
    assert may is not None and may.session is not None
    assert nov is not None and nov.session is not None
    assert may.session.storable_month is SessionMonth.may_june
    assert nov.session.storable_month is SessionMonth.oct_nov


@pytest.mark.parametrize("series", list(PearsonSeries))
def test_every_series_stores_as_the_month_of_the_same_name(series: PearsonSeries) -> None:
    """No series maps to ``None``, and each lands on the store month a Pearson subject offers."""
    stored = PearsonSession(series, 2019).storable_month
    assert stored is not None
    assert stored.value == series.value
    assert stored in session_month_choices(ExamBoard.edexcel)


# --- paper type --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cover", "expected"),
    [
        (QP_MAY_2025_1F, PaperType.THEORY_CORE),
        (MS_UPDATED_2023_1H, PaperType.THEORY_EXTENDED),
        ("Pearson Edexcel\nFoundation Tier\n", PaperType.THEORY_CORE),
        ("Pearson Edexcel\nHigher Tier\n", PaperType.THEORY_EXTENDED),
        ("Pearson Edexcel\nFoundation Tier\nHigher Tier\n", None),
        ("Pearson Edexcel\nMathematics A\n", None),
        ("", None),
    ],
)
def test_the_tier_sets_the_paper_type_and_it_is_never_mcq(
    cover: str, expected: PaperType | None
) -> None:
    got = pearson_paper_type(cover)
    assert got == expected
    assert got is not PaperType.MCQ


# --- code spellings ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4MA1", LINEAR_CODE),
        (" 4ma1 ", LINEAR_CODE),
        ("4WM", MODULAR_CODE),
        ("4wm", MODULAR_CODE),
        ("4WM2H", MODULAR_CODE),
        ("4WM1 F", MODULAR_CODE),
        ("4WM1HR", MODULAR_CODE),
        ("4WM1H/01", MODULAR_CODE),
        ("4WM2F/01R", MODULAR_CODE),
        ("4WMA1", MODULAR_CODE),
        # Not Pearson codes, or not papers: the cash-in awards never name a paper.
        ("4XMA1", None),
        ("4xmaf", None),
        ("4XMAH", None),
        ("4WM3H", None),
        ("4WM1X", None),
        ("4MA0", None),
        ("0580", None),
        ("", None),
        (None, None),
    ],
)
def test_canonical_subject_code(raw: str | None, expected: str | None) -> None:
    assert canonical_subject_code(raw) == expected


# --- the modular code ----------------------------------------------------------------------


def test_the_modular_code_is_the_one_pearson_prints() -> None:
    assert MODULAR_CODE == "4WM"


def test_a_modular_unit_is_a_paper_with_the_same_variant_encoding() -> None:
    assert PearsonPaper(MODULAR_CODE, 1, H).paper_variant == 2
    assert PearsonPaper(MODULAR_CODE, 1, H, regional=True).paper_variant == 4
    assert PearsonPaper(MODULAR_CODE, 2, F, regional=True).paper_variant == 3
    assert PearsonPaper(MODULAR_CODE, 2, F).label == "2F"


# --- agreement with lemely.db.pearson_paper ------------------------------------------------
# The tier/R encoding is spelled twice: here (io layer, ``PearsonTier`` StrEnum) and in
# ``lemely.db.pearson_paper`` (db layer, ``Literal["F", "H"]``). These pin that they agree.

_PINNED = {("F", False): 1, ("H", False): 2, ("F", True): 3, ("H", True): 4}


def test_the_det_and_db_encoding_tables_are_the_pinned_one() -> None:
    assert {(t.value, r): v for (t, r), v in _VARIANT.items()} == _PINNED
    assert dict(_VARIANT_BY_FLAVOUR) == _PINNED


@pytest.mark.parametrize("number", [1, 2])
@pytest.mark.parametrize("tier", list(PearsonTier))
@pytest.mark.parametrize("regional", [False, True])
def test_a_paper_has_the_same_columns_in_the_det_and_db_layers(
    number: int, tier: PearsonTier, regional: bool
) -> None:
    paper = PearsonPaper(LINEAR_CODE, number, tier, regional)
    code = PearsonPaperCode(number, tier.value, regional)  # type: ignore[arg-type]
    assert paper_code_to_columns(code) == (number, paper.paper_variant)
    assert columns_to_paper_code(number, paper.paper_variant) == code
    assert PearsonPaper.from_variant(LINEAR_CODE, number, paper.paper_variant) == paper
    assert code.label == paper.label


@pytest.mark.parametrize("code", ["4XMA1", "4XMAF", "4XMAH", "4WM1", "4MA0"])
def test_a_code_that_is_not_a_paper_subject_is_refused(code: str) -> None:
    with pytest.raises(ValueError, match="not a Pearson mathematics code"):
        PearsonPaper(code, 1, F)


def test_a_cash_in_cover_is_not_a_paper() -> None:
    assert read_cover(CASH_IN_COVER) is None


def test_a_modular_cover_that_names_two_papers_names_none() -> None:
    cover = QP_MODULAR_MAY_2025_1HR.replace("UNIT 1H", "UNIT 1H\nPaper 2F")
    read = read_cover(cover)
    assert read is not None
    assert read.paper is None
