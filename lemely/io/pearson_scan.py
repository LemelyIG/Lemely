"""Pearson Edexcel mathematics scan to paper identity: one model read of the cover.

The Cambridge reader (:mod:`lemely.io.scan_metadata`) returns ``ExamMetadata``, which holds a
four-digit Cambridge code and four Cambridge session months; a Pearson cover does not fit it
(``4MA1``, January). That schema and its prompt are pinned byte for byte, so Pearson has its
own read here. The model copies four printed strings; :func:`lemely.io.det.pearson.read_cover`
does the rest (paper, tier, R, series), so the same rules read a scan and a mark scheme.

Not wired into a route yet: a route calls this once the paper's exam board is known or the
Cambridge read has found no Cambridge code. A January paper comes back as January
(``PearsonSession.storable_month`` maps it to the stores' ``january`` since migration 0081).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import BaseModel, ConfigDict

from lemely.io.det.pearson import PearsonCover, read_cover
from lemely.io.prompts.scan_metadata import (
    PEARSON_COVER_SYSTEM_PROMPT,
    PEARSON_VERSION,
    build_pearson_cover_user_prompt,
)
from lemely.io.providers import is_anthropic_model
from lemely.io.rasterise import rasterise_scan_to_pages

if TYPE_CHECKING:
    from pathlib import Path

    from lemely.io.gemini import GeminiClient

#: The details sit on the front cover, so later pages only add image tokens.
_COVER_PAGES = 2

#: A printed field is a few words; a longer one is not a cover detail and is dropped whole.
#: Cutting it instead could turn a valid longer code into a different valid one (1HR into 1H).
_FIELD_MAX_CHARS = 80


def _all_required(schema: dict[str, Any]) -> None:  # type: ignore[explicit-any]
    """Send every property as required: ``null`` is the explicit answer for "not visible"."""
    schema["required"] = list(schema["properties"])


class PearsonCoverReading(BaseModel):  # type: ignore[explicit-any]  # pydantic plugin
    """The four strings the model copies off the cover, exactly as printed."""

    model_config = ConfigDict(json_schema_extra=_all_required)

    paper_reference: str | None = None
    paper_title: str | None = None
    tier: str | None = None
    exam_date: str | None = None


def cover_from_reading(reading: PearsonCoverReading) -> PearsonCover | None:
    """The paper and series a reading names, or ``None`` when it names no Pearson paper."""
    parts = (reading.paper_reference, reading.paper_title, reading.tier, reading.exam_date)
    fields = [part.strip() for part in parts if part]
    return read_cover("\n".join(f for f in fields if len(f) <= _FIELD_MAX_CHARS))


class PearsonScanReader:
    """``scan path -> PearsonCover | None``: which Pearson paper a student scan is."""

    def __init__(self, client: GeminiClient) -> None:
        self._client = client

    def __call__(self, scan_path: Path) -> PearsonCover | None:
        started = time.monotonic()
        model = self._client.model_for_tag("scan_metadata")
        image_parts: list[bytes] | None = None
        file_paths: list[Path] | None = None
        if isinstance(model, str) and is_anthropic_model(model):
            pages = rasterise_scan_to_pages(scan_path, max_pages=_COVER_PAGES)
            image_parts = [page.png_bytes for page in pages]
        else:
            file_paths = [scan_path]
        called = time.monotonic()
        reading = self._client.generate_structured(
            system_prompt=PEARSON_COVER_SYSTEM_PROMPT,
            user_prompt=build_pearson_cover_user_prompt(scan_path),
            image_parts=image_parts,
            file_paths=file_paths,
            response_schema=PearsonCoverReading,
            prompt_version=PEARSON_VERSION,
            task_tag="scan_metadata",
            extra_cache_key=scan_path.name,
        )
        structlog.get_logger().bind(component="pearson_scan").info(
            "pearson_scan_timing",
            rasterise_seconds=round(called - started, 3),
            call_seconds=round(time.monotonic() - called, 3),
            pages=len(image_parts or ()),
        )
        return cover_from_reading(reading)
