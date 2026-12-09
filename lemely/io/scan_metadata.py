"""Gemini vision extractor: student scan PDF → ExamMetadata."""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lemely.core.exam_codes import CAMBRIDGE_SESSION_LABELS
from lemely.core.schemas import ExamMetadata
from lemely.io.prompts.scan_metadata import (
    COVER_VERSION,
    SCAN_COVER_SYSTEM_PROMPT,
    SCAN_META_SYSTEM_PROMPT,
    VERSION,
    build_cover_user_prompt,
    build_scan_meta_user_prompt,
)
from lemely.io.providers import is_anthropic_model
from lemely.io.rasterise import rasterise_scan_to_pages
from lemely.runtime.events import EventType, bus

if TYPE_CHECKING:
    from pathlib import Path

    from lemely.io.gemini import GeminiClient


#: Pages sent to Claude for metadata: the subject, paper, variant and session sit on the
#: cover page, so later pages only add image tokens (cost). Gemini still gets the whole PDF.
_METADATA_PAGES = 2

_NAME_MAX_CHARS = 120


def _cover_schema_hints(schema: dict[str, Any]) -> None:  # type: ignore[explicit-any]
    """Send the exam-field constraints as hints and mark every property required.

    The Python types stay lenient so a bad exam value never costs the name; the model is
    still told the allowed values, and a null is the explicit answer for "not visible".
    """
    props = schema["properties"]
    month = props["session_month"]["anyOf"][0]
    # Cambridge's four only: the prompt names these four. Pearson's January joins this list with
    # Pearson cover reading, together with the prompt, not before.
    month["enum"] = list(CAMBRIDGE_SESSION_LABELS)
    for name in ("paper_number", "paper_variant"):
        props[name]["anyOf"][0].update(minimum=1, maximum=9)
    props["session_year"]["anyOf"][0].update(minimum=2000, maximum=2100)
    schema["required"] = list(props)


# Lenient on purpose: a bad exam value must not lose the name. That does not keep the name
# out of a validation error (a list-valued or non-JSON reply still quotes it), which is
# why ``log_raw=False`` also keeps the exception chain clean.
class CoverReading(BaseModel):  # type: ignore[explicit-any]  # pydantic plugin
    model_config = ConfigDict(json_schema_extra=_cover_schema_hints)

    subject_code: str | None = None
    paper_number: int | None = None
    paper_variant: int | None = None
    session_month: str | None = None
    session_year: int | None = None
    candidate_name: str | None = Field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class CoverRead:
    metadata: ExamMetadata | None  # None when any required field is missing or invalid
    # Stripped, truncated to 120 chars; held in memory only, so kept out of the repr.
    candidate_name: str | None = dataclasses.field(repr=False)


class ScanMetadataExtractor:
    """Extract ExamMetadata from a student scan PDF via Gemini vision.

    Gemini treats schema constraints (pattern/enum) as soft hints; a violation
    costs one validate-retry (gemini.py:211-248) before raising ParseError.
    Blurry scans may trigger retries.
    """

    def __init__(self, gemini_client: GeminiClient) -> None:
        self._client = gemini_client

    def __call__(self, scan_path: Path) -> ExamMetadata:
        """Extract ExamMetadata from the given scan PDF.

        Gemini is sent the PDF itself. A claude- model takes no PDF scan: the first
        ``_METADATA_PAGES`` pages are rasterised in the extraction sandbox (a PDF or an
        image upload) and sent as images (fitted by ``lemely.io.llm.image_fit``).

        Args:
            scan_path: Path to the student answer scan PDF.

        Returns:
            ExamMetadata extracted from the cover page / header.
        """
        system_prompt = SCAN_META_SYSTEM_PROMPT
        user_prompt = build_scan_meta_user_prompt(scan_path)
        model = self._client.model_for_tag("scan_metadata")
        if isinstance(model, str) and is_anthropic_model(model):
            started = time.monotonic()
            pages = rasterise_scan_to_pages(scan_path, max_pages=_METADATA_PAGES)
            rasterised = time.monotonic()
            result = self._client.generate_structured(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                image_parts=[page.png_bytes for page in pages],
                response_schema=ExamMetadata,
                prompt_version=VERSION,
                task_tag="scan_metadata",
                extra_cache_key=scan_path.name,
            )
            structlog.get_logger().bind(component="scan_metadata").info(
                "scan_metadata_timing",
                rasterise_seconds=round(rasterised - started, 3),
                call_seconds=round(time.monotonic() - rasterised, 3),
                pages=len(pages),
            )
            return result
        return self._client.generate_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            file_paths=[scan_path],
            response_schema=ExamMetadata,
            prompt_version=VERSION,
            task_tag="scan_metadata",
            extra_cache_key=scan_path.name,
        )

    def read_cover(self, scan_path: Path, *, pages: int = _METADATA_PAGES) -> CoverRead:
        """Read the metadata and the candidate name in one model call.

        The reply is never cached or logged (``cache_mode="bypass"``, ``log_raw=False``)
        because it holds a person's name. Invalid metadata gives ``metadata=None`` while
        the name is still returned.
        """
        started = time.monotonic()
        model = self._client.model_for_tag("scan_metadata")
        image_parts: list[bytes] | None = None
        file_paths: list[Path] | None = None
        if isinstance(model, str) and is_anthropic_model(model):
            rasterised = rasterise_scan_to_pages(scan_path, max_pages=pages)
            image_parts = [page.png_bytes for page in rasterised]
        else:
            file_paths = [scan_path]
        called = time.monotonic()
        reading = self._client.generate_structured(
            system_prompt=SCAN_COVER_SYSTEM_PROMPT,
            user_prompt=build_cover_user_prompt(scan_path),
            image_parts=image_parts,
            file_paths=file_paths,
            response_schema=CoverReading,
            prompt_version=COVER_VERSION,
            task_tag="scan_metadata",
            cache_mode="bypass",
            log_raw=False,
        )
        structlog.get_logger().bind(component="scan_metadata").info(
            "scan_metadata_timing",
            rasterise_seconds=round(called - started, 3),
            call_seconds=round(time.monotonic() - called, 3),
            pages=len(image_parts or ()),
        )
        return CoverRead(metadata=_metadata_from(reading), candidate_name=_clean_name(reading))


def _metadata_from(reading: CoverReading) -> ExamMetadata | None:
    try:
        return ExamMetadata.model_validate(
            reading.model_dump(exclude={"candidate_name"}, exclude_none=True)
        )
    except ValidationError:
        return None


def _clean_name(reading: CoverReading) -> str | None:
    name = (reading.candidate_name or "").strip()[:_NAME_MAX_CHARS].strip()
    return name or None


def cross_check_metadata(
    scan_metadata: ExamMetadata,
    ms_metadata: ExamMetadata,
) -> ExamMetadata:
    """Cross-check scan-derived metadata against mark-scheme metadata.

    Mark-scheme metadata is authoritative. Mismatches fire a WARNING event.
    Always returns ms_metadata.
    """
    mismatches: list[str] = []
    for field in ("subject_code", "paper_number", "paper_variant", "session_month"):
        scan_val = getattr(scan_metadata, field)
        ms_val = getattr(ms_metadata, field)
        if scan_val != ms_val:
            mismatches.append(f"{field}: scan={scan_val!r} ms={ms_val!r}")

    if mismatches:
        bus.publish(
            EventType.WARNING,
            message=(
                "Scan metadata differs from mark-scheme metadata "
                f"(mark-scheme is authoritative): {'; '.join(mismatches)}"
            ),
            scan_metadata=scan_metadata.model_dump(mode="json"),
            ms_metadata=ms_metadata.model_dump(mode="json"),
        )

    return ms_metadata
