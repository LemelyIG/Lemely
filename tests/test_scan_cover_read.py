"""Cover read: the student's name is read in the same detection call as the metadata."""

from __future__ import annotations

import hashlib
import json
import tempfile
import traceback
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from structlog.processors import ExceptionRenderer, JSONRenderer
from structlog.testing import capture_logs
from structlog.tracebacks import ExceptionDictTransformer

from lemely.core.schemas import ExamMetadata
from lemely.io.gemini import GeminiClient, _strip_schema
from lemely.io.prompts.scan_metadata import (
    COVER_VERSION,
    SCAN_COVER_SYSTEM_PROMPT,
    SCAN_META_SYSTEM_PROMPT,
    build_cover_user_prompt,
    build_scan_meta_user_prompt,
)
from lemely.io.providers.claude_schema import sendable_schema
from lemely.io.scan_metadata import CoverRead, CoverReading, ScanMetadataExtractor
from lemely.runtime.errors import ExternalServiceError, ParseError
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
    assert kwargs["user_prompt"] == build_cover_user_prompt(_scan(tmp_path))
    assert len(kwargs["image_parts"]) == 1
    client.generate_structured.assert_called_once()


def test_read_cover_gemini_sends_the_pdf(tmp_path: Path) -> None:
    client = _client(CoverReading(**_VALID), model="gemini-3-flash")
    scan = _scan(tmp_path)
    ScanMetadataExtractor(client).read_cover(scan)
    kwargs = client.generate_structured.call_args.kwargs
    assert kwargs["file_paths"] == [scan]
    assert kwargs["image_parts"] is None
    assert kwargs["log_raw"] is False
    assert kwargs["cache_mode"] == "bypass"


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


# --- the name must not survive in an exception chain -------------------------------------


def _real_client(tmp: str, replies: list[object]) -> GeminiClient:
    mock_genai = MagicMock()
    mock_genai.models.generate_content.side_effect = [
        _mock_response(r) if isinstance(r, str) else r for r in replies
    ]
    client = GeminiClient(_make_settings(tmp), _genai_client=mock_genai)
    client.mock_genai = mock_genai  # type: ignore[attr-defined]
    return client


def _cover_call(client: GeminiClient) -> None:
    client.generate_structured(
        system_prompt="s",
        user_prompt="u",
        response_schema=CoverReading,
        prompt_version="cover-1",
        cache_mode="bypass",
        log_raw=False,
    )


def _rendered_exception(exc: BaseException) -> str:
    """The exception as ``log.exception`` renders it through the repo's JSON processors
    (``lemely/runtime/logging.py``: exceptions as data, no locals)."""
    event = {"event": "x", "exc_info": (type(exc), exc, exc.__traceback__)}
    rendered = ExceptionRenderer(ExceptionDictTransformer(show_locals=False))(None, "", event)
    structured = JSONRenderer()(None, "", rendered)
    plain = "".join(traceback.format_exception(exc))
    return structured + plain


_LIST_NAME = json.dumps({"candidate_name": ["Amira Hassan"]})
_PROSE = "The candidate name is Amira Hassan."
_BAD_TWICE = {"list name": [_LIST_NAME, _LIST_NAME], "prose reply": [_PROSE, _PROSE]}


@pytest.mark.parametrize("case", list(_BAD_TWICE))
def test_parse_error_chain_never_quotes_the_reply(case: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        client = _real_client(tmp, _BAD_TWICE[case])
        with pytest.raises(ParseError) as caught:
            _cover_call(client)
        sent = repr(client.mock_genai.models.generate_content.call_args_list)  # type: ignore[attr-defined]
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert "Amira" not in _rendered_exception(caught.value)
    assert "Amira" not in sent  # the correction prompt does not echo the reply either


def test_failing_correction_call_does_not_chain_the_first_error() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        client = _real_client(tmp, [_LIST_NAME, RuntimeError("provider down")])
        with pytest.raises(ExternalServiceError) as caught:
            _cover_call(client)
    chain, exc = [], caught.value  # the provider's own error may chain; the reply's must not
    while exc is not None:
        chain.append(type(exc).__name__)
        exc = exc.__cause__ or exc.__context__
    assert "ValidationError" not in chain
    assert "Amira" not in _rendered_exception(caught.value)


def test_log_raw_default_keeps_the_chain() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        client = _real_client(tmp, [_LIST_NAME, _LIST_NAME])
        with pytest.raises(ParseError) as caught:
            client.generate_structured(
                system_prompt="s",
                user_prompt="u",
                response_schema=CoverReading,
                prompt_version="cover-1",
                cache_mode="bypass",
            )
    assert caught.value.__cause__ is not None


def test_type_invalid_exam_field_costs_one_correction_then_parse_error() -> None:
    bad = json.dumps({"paper_number": "x", "candidate_name": "Amira Hassan"})
    with tempfile.TemporaryDirectory() as tmp:
        client = _real_client(tmp, [bad, bad])
        with pytest.raises(ParseError):
            _cover_call(client)
        calls = client.mock_genai.models.generate_content.call_count  # type: ignore[attr-defined]
    assert calls == 2


# --- the schema each provider is sent -----------------------------------------------------

_SIX = [
    "subject_code",
    "paper_number",
    "paper_variant",
    "session_month",
    "session_year",
    "candidate_name",
]
_EXAM_SCHEMA_SHA = "fd122ee0051a5230dae25c7470fda8958d6f4191ef8766d5d2dcd0d6a4a3ac5e"
_EXAM_CLAUDE_SHA = "2b33be891ad89700b0f512f0b8631b811a80abbf76df22b07ef40b8442b3023a"
_EXAM_STRIP_SHA = "d60030c949ab71cab5f53405b55c2e848c5dd9a0c0bd23592d481b2c9770e39c"
_MONTHS = ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]


def _gemini_schemas() -> list[dict]:
    raw = CoverReading.model_json_schema()
    return [_strip_schema(raw), _strip_schema(raw, is_3x=True)]


@pytest.mark.parametrize("schema", _gemini_schemas(), ids=["gemini-2", "gemini-3"])
def test_gemini_schema_hints(schema: dict) -> None:
    props = schema["properties"]
    assert schema["required"] == _SIX
    assert {"type": "null"} in props["session_month"]["anyOf"]
    assert props["session_month"]["anyOf"][0]["enum"] == _MONTHS
    for field in ("paper_number", "paper_variant"):
        assert props[field]["anyOf"][0] == {"type": "integer", "minimum": 1, "maximum": 9}
    assert props["session_year"]["anyOf"][0]["minimum"] == 2000
    assert {"type": "null"} in props["candidate_name"]["anyOf"]
    assert "description" not in schema


def test_claude_schema_hints() -> None:
    schema = sendable_schema(CoverReading)
    props = schema["properties"]
    assert schema["required"] == _SIX
    assert props["session_month"]["anyOf"][0]["enum"] == _MONTHS
    assert {"type": "null"} in props["session_month"]["anyOf"]
    assert "{maximum: 9, minimum: 1}" in props["paper_number"]["anyOf"][0]["description"]
    assert "description" not in schema  # the docstring is not sent to the model


def test_cover_names_stay_out_of_reprs() -> None:
    reading = CoverReading(**_VALID, candidate_name="Amira Hassan")
    assert "Amira" not in repr(reading)
    assert "Amira" not in repr(CoverRead(_META, "Amira Hassan"))


def test_cover_user_prompt_lists_the_name_and_student_prompt_is_unchanged() -> None:
    path = Path("scan.pdf")
    assert "candidate_name" in build_cover_user_prompt(path)
    assert "candidate_name" not in build_scan_meta_user_prompt(path)


def test_exam_metadata_path_is_byte_identical() -> None:
    """Pins the prompt, user prompt and the schemas the student/teacher path sends."""
    assert (
        hashlib.sha256(SCAN_META_SYSTEM_PROMPT.encode()).hexdigest()
        == "5e4e014436051c3db0ebdf6f8534fe220ac7e878c3d30780ddc90f107086f3c6"
    )
    assert (
        hashlib.sha256(build_scan_meta_user_prompt(Path("scan.pdf")).encode()).hexdigest()
        == "19ad30046d4cc22a8202c81353438902f330bebe1fd84612059fb6f7538d7bac"
    )
    raw = ExamMetadata.model_json_schema()
    assert raw["required"] == ["subject_code", "paper_number", "paper_variant", "session_month"]
    assert raw["properties"]["session_month"]["enum"] == _MONTHS
    assert hashlib.sha256(json.dumps(raw).encode()).hexdigest() == _EXAM_SCHEMA_SHA
    assert (
        hashlib.sha256(json.dumps(sendable_schema(ExamMetadata)).encode()).hexdigest()
        == _EXAM_CLAUDE_SHA
    )
    assert hashlib.sha256(json.dumps(_strip_schema(raw)).encode()).hexdigest() == _EXAM_STRIP_SHA


# --- nothing is cached --------------------------------------------------------------------


def test_cover_call_through_a_real_client_writes_no_cache(tmp_path: Path) -> None:
    reply = json.dumps({**_VALID, "candidate_name": "Amira Hassan"})
    mock_genai = MagicMock()
    mock_genai.models.generate_content.return_value = _mock_response(reply)
    settings = _make_settings(str(tmp_path))
    client = GeminiClient(settings, _genai_client=mock_genai)
    for _ in range(2):
        result = ScanMetadataExtractor(client).read_cover(_scan(tmp_path))
        assert result.candidate_name == "Amira Hassan"
    assert mock_genai.models.generate_content.call_count == 2  # the second read was not cached
    cached = [p for p in settings.paths.cache_dir.rglob("*") if p.is_file()]
    assert cached == []
