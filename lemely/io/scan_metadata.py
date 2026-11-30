"""Gemini vision extractor: student scan PDF → ExamMetadata."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from pydantic import BaseModel, ValidationError

from lemely.core.schemas import ExamMetadata
from lemely.io.prompts.scan_metadata import (
    COVER_VERSION,
    SCAN_COVER_SYSTEM_PROMPT,
    SCAN_META_SYSTEM_PROMPT,
    VERSION,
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


class CoverReading(BaseModel):  # type: ignore[explicit-any]  # pydantic plugin
    """What the cover call returns. Lenient on purpose: no constraint can quote the name."""

    subject_code: str | None = None
    paper_number: int | None = None
    paper_variant: int | None = None
    session_month: str | None = None
    session_year: int | None = None
    candidate_name: str | None = None


@dataclass(frozen=True, slots=True)
class CoverRead:
    metadata: ExamMetadata | None  # None when any required field is missing or invalid
    candidate_name: str | None  # stripped, truncated to 120 chars; held in memory only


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
        user_prompt = build_scan_meta_user_prompt(scan_path)
        model = self._client.model_for_tag("scan_metadata")
        if isinstance(model, str) and is_anthropic_model(model):
            rasterised = rasterise_scan_to_pages(scan_path, max_pages=pages)
            reading = self._client.generate_structured(
                system_prompt=SCAN_COVER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                image_parts=[page.png_bytes for page in rasterised],
                response_schema=CoverReading,
                prompt_version=COVER_VERSION,
                task_tag="scan_metadata",
                cache_mode="bypass",
                log_raw=False,
            )
        else:
            reading = self._client.generate_structured(
                system_prompt=SCAN_COVER_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                file_paths=[scan_path],
                response_schema=CoverReading,
                prompt_version=COVER_VERSION,
                task_tag="scan_metadata",
                cache_mode="bypass",
                log_raw=False,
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
