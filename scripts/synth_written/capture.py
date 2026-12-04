"""Capture degradation and image-only PDFs for the synthetic written set (plan sections 5.4, 7).

The profiles, the page distortion and the JPEG step are the M-ALL ones, imported from
``scripts.mall_smoke.make_synthetic`` and not copied. Phone-rough is excluded as the owner
specified. A scan is one JPEG per page wrapped in a PDF with no text layer, no metadata and
no clock-dependent bytes, so the same pages always give the same file.
"""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import fitz

from scripts.mall_smoke import make_synthetic as m

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from PIL import Image

PROFILES = ("scanner-clean", "phone-mild", "phone-moderate")
_STEM = re.compile(r"^\d{4}_[a-z]\d{2}_\d{2}$")


@dataclass(frozen=True)
class Captured:
    """One captured page: the JPEG bytes and what was applied to make it."""

    jpeg: bytes
    record: dict[str, Any]


def _profile(name: str) -> m.Profile:
    if name not in PROFILES:
        raise ValueError(f"profile must be one of {PROFILES}, got {name!r}")
    return m.PROFILES[name]


def render_dpi(profile: str) -> int:
    """The resolution a page is rendered at before capture."""
    return _profile(profile).dpi


def capture_page(canvas: Image.Image, profile: str, seed: int, page: int) -> Captured:
    """Distort ``canvas`` as ``profile`` does and encode it as the profile's JPEG.

    Deterministic in ``(profile, seed, page)``; each page draws its own jitter.
    """
    prof = _profile(profile)
    digest = hashlib.sha256(f"{seed}:{profile}:{page}".encode()).hexdigest()
    image, applied = m.distort(canvas, prof, random.Random(int(digest[:16], 16)))  # noqa: S311
    data = m.jpeg_bytes(image, prof.jpeg_quality)
    record = {
        "page": page,
        "dpi": prof.dpi,
        "jpeg_quality": prof.jpeg_quality,
        "bytes": len(data),
        **applied,
    }
    return Captured(data, record)


def write_scan(
    pages: Sequence[Captured], sizes_pt: Sequence[tuple[float, float]], path: Path
) -> None:
    """Write ``pages`` as an image-only PDF, page ``i`` sized ``sizes_pt[i]``.

    A new document carries no title, author or dates, and ``no_new_id`` stops a random file id
    from being written, so the same pages always give the same bytes.
    """
    if len(pages) != len(sizes_pt):
        raise ValueError(f"{len(pages)} pages but {len(sizes_pt)} sizes")
    with fitz.open() as doc:
        for captured, (width, height) in zip(pages, sizes_pt, strict=True):
            page = doc.new_page(width=width, height=height)
            page.insert_image(page.rect, stream=captured.jpeg)
        doc.save(path, no_new_id=True)


def text_characters(path: Path) -> int:
    """How many non-space characters of text a reader can extract from the PDF."""
    with fitz.open(path) as doc:
        return sum(len("".join(str(page.get_text("text")).split())) for page in doc)


def require_image_only(path: Path) -> None:
    """Refuse a PDF that has any extractable text."""
    count = text_characters(path)
    if count:
        raise ValueError(f"{path.name} has {count} characters of extractable text")


def scan_path(directory: Path, stem: str) -> Path:
    """``<directory>/<stem>.pdf``, only for a bare paper stem such as ``0625_s23_42``."""
    if not _STEM.fullmatch(stem):
        raise ValueError(f"stem must be a bare paper stem like 0625_s23_42, got {stem!r}")
    return directory / f"{stem}.pdf"
