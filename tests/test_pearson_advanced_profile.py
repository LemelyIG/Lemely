"""Pearson International Advanced Level units and GCE AS/A level subjects in the profile registry.

None of them may fall through to the default profile, which reads paper 1 as multiple choice,
and no cover may make one multiple choice or Core: a GCE Further Mathematics paper is printed
"Core Pure Mathematics". Cover lines are copied from real Pearson covers, shortened.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lemely.core.loose_schemas import PaperType
from lemely.io.det.profiles import exam_label, get_profile

CATALOGUE = Path(__file__).resolve().parents[1] / "reference" / "catalogue"

IAL_UNITS = (
    "WMA11",
    "WMA12",
    "WMA13",
    "WMA14",
    "WFM01",
    "WFM02",
    "WFM03",
    "WME01",
    "WME02",
    "WME03",
    "WST01",
    "WST02",
    "WST03",
    "WDM11",
)
IAL_LEGACY = ("WMA01", "WMA02", "WDM01")
GCE = ("8MA0", "9MA0", "8FM0", "9FM0")

# Real cover lines: the May 2025 P1 alternative paper and an AS Further Mathematics option.
COVER_WMA11_01A = """Pearson Edexcel International Advanced Level
Friday 9 May 2025
Paper reference WMA11/01A
Mathematics
International Advanced Subsidiary/Advanced Level
Pure Mathematics P1
"""
COVER_9FM0_01 = """Pearson Edexcel Level 3 GCE
Paper reference 9FM0/01
Further Mathematics
Advanced
PAPER 1: Core Pure Mathematics 1
"""


@pytest.mark.parametrize("code", (*IAL_UNITS, *IAL_LEGACY, *GCE))
def test_every_code_has_its_own_written_profile(code: str) -> None:
    profile = get_profile(code)
    assert profile.code == code
    assert profile.name
    for paper in range(1, 5):
        assert profile.paper_type(paper) == PaperType.THEORY_EXTENDED
        assert profile.paper_type(paper, "Multiple choice") == PaperType.THEORY_EXTENDED


@pytest.mark.parametrize("code", IAL_UNITS)
def test_unit_name_matches_its_catalogue_subject(code: str) -> None:
    rows = json.loads((CATALOGUE / f"{code}.json").read_text(encoding="utf-8"))
    (subject,) = [r for r in rows if r["kind"] == "subject"]
    assert get_profile(code).name == subject["name"]


@pytest.mark.parametrize(
    ("spelling", "code"),
    [
        ("WMA11/01", "WMA11"),
        ("wma11", "WMA11"),
        (" WMA12/01R ", "WMA12"),
        ("WMA13/01A", "WMA13"),
        ("WST01/01", "WST01"),
        ("WDM01/01", "WDM01"),
        ("9FM0/3A", "9FM0"),
        ("8FM0/21", "8FM0"),
        ("9ma0/02", "9MA0"),
    ],
)
def test_printed_paper_references_reach_the_unit(spelling: str, code: str) -> None:
    assert get_profile(spelling).code == code


@pytest.mark.parametrize("spelling", ["WMA15", "WXX01", "7MA0", "9MA1"])
def test_codes_pearson_does_not_print_stay_unknown(spelling: str) -> None:
    assert get_profile(spelling).code == "0000"


def test_core_pure_cover_is_not_core_tier_and_alternative_paper_is_written() -> None:
    assert get_profile("9FM0").paper_type(1, COVER_9FM0_01) == PaperType.THEORY_EXTENDED
    assert get_profile("WMA11").paper_type(1, COVER_WMA11_01A) == PaperType.THEORY_EXTENDED


def test_exam_labels() -> None:
    for code in (*IAL_UNITS, *IAL_LEGACY):
        assert exam_label(code) == "Pearson Edexcel International Advanced Level"
    for code in GCE:
        assert exam_label(code) == "Pearson Edexcel AS and A level"
    assert exam_label("4MA1") == "Pearson Edexcel International GCSE"
    assert exam_label("0580") == "Cambridge IGCSE"
