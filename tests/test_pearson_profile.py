"""Pearson 4MA1 / 4WM through the existing det modules: never multiple choice, identity read.

Cover strings are copied from real Pearson covers (shortened), not invented.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from lemely.core.loose_schemas import PaperType
from lemely.io.det.metadata import extract_metadata, read_paper_identity
from lemely.io.det.pearson import read_cover as read_pearson_cover
from lemely.io.det.profiles import exam_label, get_profile
from lemely.runtime.errors import ParseError

# Every spelling a scan read, a catalogue row or a modular cover can hand the registry.
PEARSON_CODES = (
    "4MA1",
    "4WM",
    "4WMA1",
    "4WM1F",
    "4WM1H",
    "4WM2F",
    "4WM2H",
    "4ma1",
    " 4MA1 ",
    "4wm1h",
    "4WM1HR",
    "4WM2F/01R",
)

QP_1F = """Please check the examination details below before entering your candidate information
Candidate surname Other names
Centre Number Candidate Number
Pearson Edexcel International GCSE
Thursday 15 May 2025
Paper 4MA1/1F
Morning (Time: 2 hours)
reference
Mathematics A
PAPER 1F
Foundation Tier
"""

MS_2H = """Mark Scheme (Results)
Summer 2025
Pearson Edexcel International GCSE
In Mathematics A (4MA1) Paper 2H
"""

MS_JAN_1FR = """Mark Scheme (Results)
January 2019
Pearson Edexcel International GCSE
In Mathematics A (4MA1) Foundation Tier
Paper 1FR
"""

CAIE_COVER = "Cambridge IGCSE\n0625/42 Mark Scheme\nMaximum Mark: 80\nPublished\n"


def _pdf(cover: str) -> MagicMock:
    page = MagicMock()
    page.extract_text.return_value = cover
    pdf = MagicMock()
    pdf.pages = [page]
    return pdf


@pytest.mark.parametrize("code", PEARSON_CODES)
@pytest.mark.parametrize("paper", [1, 2])
def test_no_pearson_paper_is_multiple_choice(code: str, paper: int) -> None:
    """No spelling of a Pearson code may fall through to the default profile (paper 1 = MCQ)."""
    profile = get_profile(code)
    assert profile.level == "pearson"
    assert profile.paper_type(paper, "") is not PaperType.MCQ
    assert exam_label(code) == "Pearson Edexcel International GCSE"


def test_multiple_choice_wording_never_decides_a_pearson_paper() -> None:
    """The cover rule of the other boards says "multiple choice" means MCQ; Pearson has none."""
    cover = QP_1F + "Answer all questions. Multiple choice questions are not used.\n"
    assert get_profile("4MA1").paper_type(1, cover) is not PaperType.MCQ


def test_the_tier_on_the_cover_sets_the_paper_type() -> None:
    profile = get_profile("4MA1")
    assert profile.paper_type(1, QP_1F) is PaperType.THEORY_CORE
    assert profile.paper_type(2, MS_2H) is PaperType.THEORY_EXTENDED
    assert profile.paper_type(1, MS_JAN_1FR) is PaperType.THEORY_CORE


def test_caie_profiles_are_untouched() -> None:
    assert get_profile("0625").paper_type(1, "") is PaperType.MCQ
    assert get_profile("9999").paper_type(1, "") is PaperType.MCQ
    assert exam_label("0625") == "Cambridge IGCSE"


@pytest.mark.parametrize(
    "cover",
    [
        QP_1F,
        MS_2H,
        MS_JAN_1FR,
        "Pearson Edexcel International GCSE\nPaper reference 4WM2H/01R\nMathematics A\n",
    ],
)
def test_the_scheme_gate_names_no_paper_for_a_pearson_cover(cover: str) -> None:
    """No catalogue row holds 4MA1 or 4WM, so a named Pearson scheme would reach the paid parse.

    ``None`` stops it for free as a paper nothing names (the route-level tests in
    tests/test_inactive_subject_upload.py and tests/test_inactive_subject_teacher.py). The cover
    itself is still read by ``lemely.io.det.pearson.read_cover`` (tests/test_pearson_cover.py).
    """
    assert read_pearson_cover(cover) is not None
    assert read_paper_identity(_pdf(cover), Path("scan.pdf")) is None


def test_a_caie_cover_is_read_exactly_as_before() -> None:
    assert read_paper_identity(_pdf(CAIE_COVER + "0625/42\n"), Path("scan.pdf")) == ("0625", 4)
    assert read_paper_identity(_pdf("No code here\n"), Path("scan.pdf")) is None


def test_the_caie_filename_still_wins() -> None:
    assert read_paper_identity(_pdf(QP_1F), Path("0580_s23_ms_22.pdf")) == ("0580", 2)


def test_a_pearson_scheme_never_gets_a_caie_parse() -> None:
    """The det parser is CAIE-only; a Pearson cover must say so, not "no subject code"."""
    with pytest.raises(ParseError, match="Pearson"):
        extract_metadata(_pdf(MS_2H), Path("4ma1-2h-rms-20250821.pdf"))
