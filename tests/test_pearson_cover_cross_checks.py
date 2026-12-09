"""A Pearson cover that contradicts itself, or a reading that overruns, names no paper."""

from __future__ import annotations

import pytest

from lemely.io.det.pearson import PearsonTier, read_cover
from lemely.io.pearson_scan import PearsonCoverReading, cover_from_reading

# --- the tier word must agree with the paper label ---------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Pearson Edexcel International GCSE\nPaper 4MA1/1H\nFoundation Tier\n",
        "Pearson Edexcel International GCSE\nPaper 4MA1/2F\nHigher Tier\n",
        "Pearson Edexcel International GCSE\nPaper reference 4WM1H/01\nFoundation Tier\n",
    ],
)
def test_a_tier_word_that_disagrees_with_the_paper_label_names_no_paper(text: str) -> None:
    cover = read_cover(text)
    assert cover is not None
    assert cover.paper is None


@pytest.mark.parametrize(
    ("text", "tier"),
    [
        ("Pearson Edexcel International GCSE\nPaper 4MA1/1H\nHigher Tier\n", PearsonTier.HIGHER),
        (
            "Pearson Edexcel International GCSE\nPaper 4MA1/1F\nFoundation Tier\n",
            PearsonTier.FOUNDATION,
        ),
        # Both words printed: the cover says nothing one way, so the label decides.
        ("Pearson Edexcel\nPaper 4MA1/1H\nFoundation Tier Higher Tier\n", PearsonTier.HIGHER),
        # No tier word at all.
        ("Pearson Edexcel\nPaper 4MA1/2F\n", PearsonTier.FOUNDATION),
    ],
)
def test_a_tier_word_that_agrees_or_is_absent_leaves_the_paper(
    text: str, tier: PearsonTier
) -> None:
    cover = read_cover(text)
    assert cover is not None
    assert cover.paper is not None
    assert cover.paper.tier is tier


def test_a_scan_reading_whose_tier_contradicts_its_reference_names_no_paper() -> None:
    cover = cover_from_reading(
        PearsonCoverReading(paper_reference="4MA1/1H", tier="Foundation Tier")
    )
    assert cover is not None
    assert cover.paper is None


# --- the modular unit must agree with the paper label ------------------------------------


def test_a_modular_unit_that_disagrees_with_its_label_names_no_paper() -> None:
    cover = read_cover("Pearson Edexcel\nUnit 4WM2/1F\n")
    assert cover is not None
    assert cover.paper is None


def test_a_modular_unit_that_agrees_with_its_label_names_the_paper() -> None:
    cover = read_cover("Pearson Edexcel\nUnit 4WM2/2F\n")
    assert cover is not None
    assert cover.paper is not None
    assert (cover.paper.subject_code, cover.paper.paper_number) == ("4WM", 2)


# --- a field too long to be a cover detail is dropped, not cut ---------------------------


def test_a_field_over_the_limit_is_dropped_so_a_cut_cannot_turn_1hr_into_1h() -> None:
    long = "x" * 72 + " 4MA1/1HR"
    assert len(long) == 81
    assert cover_from_reading(PearsonCoverReading(paper_reference=long)) is None


def test_a_field_at_the_limit_is_still_read() -> None:
    at_limit = "x" * 71 + " 4MA1/1HR"
    assert len(at_limit) == 80
    cover = cover_from_reading(PearsonCoverReading(paper_reference=at_limit))
    assert cover is not None
    assert cover.paper is not None
    assert cover.paper.label == "1HR"


def test_an_overlong_field_does_not_spoil_the_fields_beside_it() -> None:
    cover = cover_from_reading(
        PearsonCoverReading(paper_reference="4MA1/2F", paper_title="y" * 200)
    )
    assert cover is not None
    assert cover.paper is not None
    assert cover.paper.label == "2F"
