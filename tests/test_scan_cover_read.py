"""Cover read: the student's name is read in the same detection call as the metadata."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from structlog.testing import capture_logs

from lemely.core.schemas import ExamMetadata
from lemely.io.gemini import GeminiClient
from lemely.io.prompts.scan_metadata import (
    COVER_VERSION,
    SCAN_COVER_SYSTEM_PROMPT,
    SCAN_META_SYSTEM_PROMPT,
)
from lemely.io.scan_metadata import CoverRead, CoverReading, ScanMetadataExtractor
from lemely.runtime.errors import ParseError
from tests.test_gemini_client import _make_settings, _mock_response

_VALID: dict[str, Any] = dict(
    subject_code="0625",
    paper_number=1,
    paper_variant=2,
    session_month="May/June",
    session_year=2020,
)
_META = ExamMetadata(**_VALID)


def _client(reading: CoverReading, model: str = "claude-haiku-5-5") -> MagicMock:
    client = MagicMock()
    client.model_for_tag.return_value = model
    client.generate_structured.return_value = reading
    return client


def _scan(tmp_path: Path) -> Path:
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(b"%PDF fake")
    return scan


def _read(client: MagicMock, tmp_path: Path, **kw) -> CoverRead:
    pages = [MagicMock(png_bytes=bytes([i])) for i in range(5)]
    with patch(
        "lemely.io.scan_metadata.rasterise_scan_to_pages",
        side_effect=lambda _p, max_pages: pages[:max_pages],
    ):
        return ScanMetadataExtractor(client).read_cover(_scan(tmp_path), **kw)


def test_read_cover_call_shape_and_page_count(tmp_path: Path) -> None:
    client = _client(CoverReading(**_VALID))
    _read(client, tmp_path, pages=1)
    kwargs = client.generate_structured.call_args.kwargs
    assert kwargs["cache_mode"] == "bypass"
    assert kwargs["log_raw"] is False
    assert kwargs["response_schema"] is CoverReading
    assert kwargs["task_tag"] == "scan_metadata"
    assert kwargs["prompt_version"] == COVER_VERSION == "cover-1"
    assert kwargs["system_prompt"] == SCAN_COVER_SYSTEM_PROMPT
    assert len(kwargs["image_parts"]) == 1
    client.generate_structured.assert_called_once()


def test_read_cover_gemini_sends_the_pdf(tmp_path: Path) -> None:
    client = _client(CoverReading(**_VALID), model="gemini-3-flash")
    scan = _scan(tmp_path)
    ScanMetadataExtractor(client).read_cover(scan)
    kwargs = client.generate_structured.call_args.kwargs
    assert kwargs["file_paths"] == [scan]
    assert "image_parts" not in kwargs
    assert kwargs["log_raw"] is False


def test_valid_metadata_and_name_stripped(tmp_path: Path) -> None:
    result = _read(_client(CoverReading(**_VALID, candidate_name="  Amira Hassan ")), tmp_path)
    assert result.metadata == _META
    assert result.candidate_name == "Amira Hassan"


def test_name_truncated_to_120(tmp_path: Path) -> None:
    result = _read(_client(CoverReading(**_VALID, candidate_name="A" * 500)), tmp_path)
    assert result.candidate_name == "A" * 120


def test_invalid_metadata_still_reads_name(tmp_path: Path) -> None:
    reading = CoverReading(**{**_VALID, "paper_number": 12}, candidate_name="Amira Hassan")
    result = _read(_client(reading), tmp_path)
    assert result.metadata is None
    assert result.candidate_name == "Amira Hassan"


def test_missing_required_field_gives_no_metadata(tmp_path: Path) -> None:
    reading = CoverReading(**{**_VALID, "session_month": None}, candidate_name="X")
    assert _read(_client(reading), tmp_path).metadata is None


def test_all_null_reply(tmp_path: Path) -> None:
    assert _read(_client(CoverReading()), tmp_path) == CoverRead(None, None)


def test_blank_name_is_none(tmp_path: Path) -> None:
    result = _read(_client(CoverReading(**_VALID, candidate_name="   ")), tmp_path)
    assert result.candidate_name is None


def test_log_raw_false_keeps_reply_out_of_debug_logs() -> None:
    bad = json.dumps({"candidate_name": "Amira Hassan", "paper_number": "not a number"})
    with tempfile.TemporaryDirectory() as tmp:
        mock_genai = MagicMock()
        mock_genai.models.generate_content.return_value = _mock_response(bad)
        client = GeminiClient(_make_settings(tmp), _genai_client=mock_genai)
        with capture_logs() as logs, pytest.raises(ParseError):
            client.generate_structured(
                system_prompt="s",
                user_prompt="u",
                response_schema=CoverReading,
                prompt_version="cover-1",
                cache_mode="bypass",
                log_raw=False,
            )
    failures = [e for e in logs if e["event"].startswith("gemini_validation_failure")]
    assert failures
    for entry in failures:
        assert "raw_response" not in entry
        assert "validation_error" not in entry
    assert "Amira" not in repr(logs)


def test_log_raw_default_still_logs() -> None:
    bad = json.dumps({"paper_number": "not a number"})
    with tempfile.TemporaryDirectory() as tmp:
        mock_genai = MagicMock()
        mock_genai.models.generate_content.return_value = _mock_response(bad)
        client = GeminiClient(_make_settings(tmp), _genai_client=mock_genai)
        with capture_logs() as logs, pytest.raises(ParseError):
            client.generate_structured(
                system_prompt="s",
                user_prompt="u",
                response_schema=CoverReading,
                prompt_version="cover-1",
                cache_mode="bypass",
            )
    assert any("raw_response" in e for e in logs)


def test_cover_prompt_addition_has_no_candidate_number_instruction() -> None:
    assert SCAN_COVER_SYSTEM_PROMPT.startswith(SCAN_META_SYSTEM_PROMPT)
    addition = SCAN_COVER_SYSTEM_PROMPT[len(SCAN_META_SYSTEM_PROMPT) :]
    assert "Candidate Name box" in addition
    assert "Never guess" in addition
    assert "number" not in addition.lower()


def test_student_path_unchanged(tmp_path: Path) -> None:
    client = MagicMock()
    client.model_for_tag.return_value = "gemini-3-flash"
    client.generate_structured.return_value = _META
    ScanMetadataExtractor(client)(_scan(tmp_path))
    kwargs = client.generate_structured.call_args.kwargs
    assert kwargs["response_schema"] is ExamMetadata
    assert kwargs["prompt_version"] == "1"
    assert kwargs["system_prompt"] == SCAN_META_SYSTEM_PROMPT
    assert "log_raw" not in kwargs
    assert "cache_mode" not in kwargs
