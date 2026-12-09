"""The Pearson scan read: prompt, schema and the reader, against a fake model client."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock, patch

from lemely.db.models.enums import SessionMonth
from lemely.io.det.pearson import PearsonSeries, PearsonTier
from lemely.io.pearson_scan import PearsonCoverReading, PearsonScanReader, cover_from_reading
from lemely.io.prompts.scan_metadata import (
    PEARSON_COVER_SYSTEM_PROMPT,
    PEARSON_VERSION,
    SCAN_META_SYSTEM_PROMPT,
    build_pearson_cover_user_prompt,
    build_scan_meta_user_prompt,
)


def _scan(tmp_path: Path) -> Path:
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"%PDF fake")
    return scan


def _client(model: str, reading: PearsonCoverReading) -> MagicMock:
    client = MagicMock()
    client.model_for_tag.return_value = model
    client.generate_structured.return_value = reading
    return client


_MAY_2025_1F = PearsonCoverReading(
    paper_reference="4MA1/1F",
    paper_title="PAPER 1F",
    tier="Foundation Tier",
    exam_date="Thursday 15 May 2025",
)


def test_the_pearson_prompt_names_pearson_edexcel_and_the_cambridge_one_does_not_change() -> None:
    assert "Pearson Edexcel International GCSE Mathematics A" in PEARSON_COVER_SYSTEM_PROMPT
    assert "4MA1" in PEARSON_COVER_SYSTEM_PROMPT and "4WM" in PEARSON_COVER_SYSTEM_PROMPT
    assert "Cambridge" not in PEARSON_COVER_SYSTEM_PROMPT
    assert PEARSON_VERSION == "pearson-1"
    assert "Pearson" not in SCAN_META_SYSTEM_PROMPT
    # The Cambridge prompts are pinned in tests/test_scan_cover_read.py; restated so a Pearson
    # edit cannot slip through by touching them.
    assert (
        hashlib.sha256(SCAN_META_SYSTEM_PROMPT.encode()).hexdigest()
        == "5e4e014436051c3db0ebdf6f8534fe220ac7e878c3d30780ddc90f107086f3c6"
    )
    path = Path("scan.pdf")
    assert (
        hashlib.sha256(build_scan_meta_user_prompt(path).encode()).hexdigest()
        == "19ad30046d4cc22a8202c81353438902f330bebe1fd84612059fb6f7538d7bac"
    )
    assert "candidate_name" not in build_pearson_cover_user_prompt(path)


def test_the_reading_schema_marks_every_field_required() -> None:
    schema = PearsonCoverReading.model_json_schema()
    assert schema["required"] == ["paper_reference", "paper_title", "tier", "exam_date"]


def test_a_gemini_model_is_sent_the_pdf(tmp_path: Path) -> None:
    scan = _scan(tmp_path)
    client = _client("gemini-3-flash", _MAY_2025_1F)
    cover = PearsonScanReader(client)(scan)
    kwargs = client.generate_structured.call_args.kwargs
    assert kwargs["file_paths"] == [scan] and kwargs["image_parts"] is None
    assert kwargs["response_schema"] is PearsonCoverReading
    assert kwargs["system_prompt"] == PEARSON_COVER_SYSTEM_PROMPT
    assert kwargs["prompt_version"] == PEARSON_VERSION
    assert kwargs["task_tag"] == "scan_metadata"
    assert cover is not None and cover.paper is not None and cover.session is not None
    assert (cover.paper.paper_number, cover.paper.tier) == (1, PearsonTier.FOUNDATION)
    assert (cover.session.series, cover.session.year) == (PearsonSeries.MAY_JUNE, 2025)


def test_a_claude_model_is_sent_only_the_cover_pages(tmp_path: Path) -> None:
    scan = _scan(tmp_path)
    pages = [MagicMock(png_bytes=bytes([i])) for i in range(2)]
    client = _client("claude-haiku-5-5", _MAY_2025_1F)
    with patch("lemely.io.pearson_scan.rasterise_scan_to_pages", return_value=pages) as raster:
        PearsonScanReader(client)(scan)
    raster.assert_called_once_with(scan, max_pages=2)
    kwargs = client.generate_structured.call_args.kwargs
    assert kwargs["image_parts"] == [bytes([0]), bytes([1])] and kwargs["file_paths"] is None


def test_a_january_scan_is_reported_as_january() -> None:
    reading = PearsonCoverReading(
        paper_reference="4MA1/1FR",
        paper_title="Paper 1FR",
        tier="Foundation Tier",
        exam_date="Tuesday 7 January 2020",
    )
    cover = cover_from_reading(reading)
    assert cover is not None and cover.paper is not None and cover.session is not None
    assert cover.paper.regional and cover.paper.paper_variant == 3
    assert cover.session.series is PearsonSeries.JANUARY
    assert cover.session.storable_month is SessionMonth.january


def test_an_unreadable_or_non_pearson_reading_names_nothing() -> None:
    assert cover_from_reading(PearsonCoverReading()) is None
    assert cover_from_reading(PearsonCoverReading(paper_reference="0580/22")) is None
    assert cover_from_reading(PearsonCoverReading(paper_reference="4MA0/1F")) is None


def test_a_partial_reading_keeps_what_it_has() -> None:
    cover = cover_from_reading(PearsonCoverReading(paper_reference="4MA1/2H"))
    assert cover is not None and cover.session is None
    assert cover.paper is not None and cover.paper.label == "2H"


def test_a_printed_field_cannot_be_longer_than_a_cover_detail() -> None:
    long = "x" * 5000 + " 4MA1/1F"
    cover = cover_from_reading(PearsonCoverReading(paper_title=long))
    assert cover is None
