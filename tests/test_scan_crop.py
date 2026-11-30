"""The shared crop renderer (``lemely.web.scan_crop``), on synthetic scans only."""

from __future__ import annotations

import io

import pytest
from fastapi import HTTPException
from PIL import Image

from lemely.core.schemas import SourceBox
from lemely.web.scan_crop import NO_STORE_HEADERS, render_scan_crop
from tests.sandbox_fixtures import in_process_sandbox  # noqa: F401
from tests.storage_fakes import FakeStorageBackend
from tests.test_web_review import _MARK_BOX, _MARKED_PAGE, _synthetic_scan

BUCKET = "test-bucket"
PATH = "students/x/scan.pdf"


def _colour_counts(png: bytes) -> tuple[int, int, int]:
    image = Image.open(io.BytesIO(png)).convert("RGB")
    pixels = list(image.getdata())
    red = sum(1 for r, g, b in pixels if r > 200 and g < 80 and b < 80)
    blue = sum(1 for r, g, b in pixels if b > 200 and r < 80 and g < 80)
    return red, blue, len(pixels)


@pytest.mark.usefixtures("in_process_sandbox")
def test_renders_only_the_boxed_region() -> None:
    storage = FakeStorageBackend()
    storage.upload(BUCKET, PATH, _synthetic_scan(), "application/pdf")
    png = render_scan_crop(
        storage,
        BUCKET,
        PATH,
        SourceBox(page=_MARKED_PAGE, box=list(_MARK_BOX)),
        event_prefix="test_crop",
        absent_detail="absent",
    )
    red, blue, total = _colour_counts(png)
    assert blue == 0
    assert red / total > 0.6


@pytest.mark.usefixtures("in_process_sandbox")
def test_a_missing_object_is_the_absent_404() -> None:
    with pytest.raises(HTTPException) as exc:
        render_scan_crop(
            FakeStorageBackend(),
            BUCKET,
            PATH,
            SourceBox(page=0, box=list(_MARK_BOX)),
            event_prefix="test_crop",
            absent_detail="No scan crop for this answer",
        )
    assert exc.value.status_code == 404
    assert exc.value.detail == "No scan crop for this answer"


@pytest.mark.usefixtures("in_process_sandbox")
def test_an_unrenderable_box_is_422_before_any_download() -> None:
    box = SourceBox.model_construct(page=0, box=[300, 100, 100, 400])  # inverted, unvalidated
    with pytest.raises(HTTPException) as exc:
        render_scan_crop(
            FakeStorageBackend(), BUCKET, PATH, box, event_prefix="test_crop", absent_detail="a"
        )
    assert exc.value.status_code == 422


@pytest.mark.usefixtures("in_process_sandbox")
def test_a_page_past_the_end_is_422() -> None:
    storage = FakeStorageBackend()
    storage.upload(BUCKET, PATH, _synthetic_scan(), "application/pdf")
    with pytest.raises(HTTPException) as exc:
        render_scan_crop(
            storage,
            BUCKET,
            PATH,
            SourceBox(page=40, box=list(_MARK_BOX)),
            event_prefix="test_crop",
            absent_detail="a",
        )
    assert exc.value.status_code == 422


def test_crops_are_never_cached() -> None:
    assert NO_STORE_HEADERS == {"Cache-Control": "private, no-store"}
