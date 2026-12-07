"""Decoding a photo, finding the page in it and registering it to the paper's frame (B9).

Synthetic pages only (``tests/missing_pages_synth.py``): these prove the mechanics, not the
accuracy on real phone photographs.
"""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from lemely.io.page_readers.frame import (
    COARSE_H,
    COARSE_W,
    PAGE_H,
    PAGE_W,
    coarsen,
    decode_gray,
    ink_map,
    locate_page,
    register,
)
from tests.missing_pages_synth import make_pdf, photograph, render

CODE = "0625/22/M/J/25"


@pytest.fixture(scope="module")
def pages() -> list[np.ndarray]:
    return render(make_pdf(CODE, variant=1, pages=6))


def _dilate(a: np.ndarray, r: int) -> np.ndarray:
    out = a.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            out |= np.roll(np.roll(a, dy, axis=0), dx, axis=1)
    return out


def _recall(reference: np.ndarray, photo: np.ndarray, r: int = 2) -> float:
    ref = coarsen(ink_map(reference))
    got = _dilate(coarsen(ink_map(photo)), r)
    return float((ref & got).sum() / max(1, ref.sum()))


def _registered(data: bytes) -> np.ndarray | None:
    gray = decode_gray(data)
    assert gray is not None
    quad = locate_page(gray)
    return None if quad is None else register(gray, quad)


def test_decode_gray_returns_a_capped_grayscale_array() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (3000, 2000), (200, 30, 30)).save(buf, format="JPEG")
    gray = decode_gray(buf.getvalue(), max_edge=1500)
    assert gray is not None
    assert gray.dtype == np.uint8 and gray.ndim == 2
    assert max(gray.shape) <= 1500
    assert gray.shape[1] > gray.shape[0]


@pytest.mark.parametrize("data", [b"", b"not an image", b"\x89PNG\r\n\x1a\n" + b"\x00" * 40])
def test_decode_gray_refuses_junk_without_raising(data: bytes) -> None:
    assert decode_gray(data) is None


def test_decode_gray_refuses_a_format_the_scan_path_does_not_allow() -> None:
    buf = io.BytesIO()
    Image.new("P", (40, 40)).save(buf, format="GIF")
    assert decode_gray(buf.getvalue()) is None


@pytest.mark.parametrize(
    ("angle", "tilt", "seed"),
    [(0.0, 0.0, 1), (6.0, 0.0, 2), (-8.0, 0.03, 3), (3.0, 0.05, 4), (12.0, 0.02, 5)],
)
def test_a_page_on_a_desk_is_found_and_registered(angle, tilt, seed, pages) -> None:
    reference = pages[2]
    photo = photograph(reference, seed=seed, angle=angle, tilt=tilt)
    registered = _registered(photo)
    assert registered is not None
    assert registered.shape == (PAGE_H, PAGE_W)
    same = max(_recall(reference, registered), _recall(reference, np.rot90(registered, 2)))
    other = max(_recall(pages[4], registered), _recall(pages[4], np.rot90(registered, 2)))
    assert same >= 0.7
    assert same - other >= 0.15


def test_a_landscape_photo_of_a_page_is_registered_upright_or_upside_down(pages) -> None:
    reference = pages[2]
    photo = photograph(reference, seed=6, angle=90.0, out_size=(1600, 1200))
    registered = _registered(photo)
    assert registered is not None and registered.shape == (PAGE_H, PAGE_W)
    candidates = [registered, np.rot90(registered, 2)]
    assert max(_recall(reference, c) for c in candidates) >= 0.7


def test_a_page_that_fills_the_frame_is_taken_as_the_page(pages) -> None:
    reference = pages[3]
    photo = photograph(reference, seed=7, desk=False, out_size=(1000, 1414), angle=0.0)
    registered = _registered(photo)
    assert registered is not None
    assert _recall(reference, registered) >= 0.7


@pytest.mark.parametrize(
    "case",
    [
        {"shift": (330, 0)},  # the frame cuts the page's right edge
        {"shift": (0, -380)},  # ... and its top edge
        {"crop_bottom": 0.3},  # a page cut short: not an A4 shape
    ],
)
def test_a_page_the_frame_or_a_crop_cuts_is_refused(case, pages) -> None:
    photo = photograph(pages[2], seed=8, **case)
    gray = decode_gray(photo)
    assert gray is not None
    assert locate_page(gray) is None


def test_noise_and_flat_images_have_no_page() -> None:
    rng = np.random.default_rng(3)
    assert locate_page(rng.integers(0, 255, (600, 450), dtype=np.uint8)) is None
    assert locate_page(np.full((600, 450), 128, dtype=np.uint8)) is None
    assert locate_page(np.zeros((600, 450), dtype=np.uint8)) is None


def test_ink_map_ignores_a_smooth_lighting_gradient_and_keeps_print(pages) -> None:
    page = pages[2].astype(np.float32)
    ramp = np.linspace(0, 60, PAGE_W, dtype=np.float32)[None, :]
    shaded = np.clip(page - ramp, 0, 255).astype(np.uint8)
    clean = ink_map(pages[2])
    under_ramp = ink_map(shaded)
    assert clean.shape == (PAGE_H, PAGE_W)
    assert 0.01 < clean.mean() < 0.25
    agreement = (clean & under_ramp).sum() / clean.sum()
    assert agreement >= 0.85
    assert (under_ramp & ~clean).mean() < 0.01  # the ramp itself is not ink


def test_coarsen_has_the_fixed_coarse_shape_and_keeps_thin_lines() -> None:
    ink = np.zeros((PAGE_H, PAGE_W), dtype=bool)
    ink[700, 100:900] = True  # a one-pixel rule
    coarse = coarsen(ink)
    assert coarse.shape == (COARSE_H, COARSE_W)
    assert coarse.sum() >= 150


def test_the_same_input_registers_to_the_same_bytes(pages) -> None:
    photo = photograph(pages[2], seed=9, angle=4.0, tilt=0.02)
    a, b = _registered(photo), _registered(photo)
    assert a is not None and b is not None
    assert a.tobytes() == b.tobytes()


def test_decode_gray_applies_the_exif_orientation() -> None:
    img = Image.new("L", (300, 200), 255)
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: displayed rotated 90 degrees clockwise
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    gray = decode_gray(buf.getvalue())
    assert gray is not None
    assert gray.shape == (300, 200)


def _desk(shape_mask) -> np.ndarray:
    gray = np.full((900, 700), 70, dtype=np.uint8)
    gray[shape_mask] = 235
    return gray


def test_a_bright_region_that_is_not_a_quadrilateral_is_not_a_page() -> None:
    yy, xx = np.mgrid[0:900, 0:700]
    ellipse = ((xx - 350) / 250.0) ** 2 + ((yy - 450) / 350.0) ** 2 <= 1  # A4-shaped, round
    assert locate_page(_desk(ellipse)) is None
    page = (xx > 100) & (xx < 600) & (yy > 100) & (yy < 800)
    assert locate_page(_desk(page)) is not None  # the control: the same box, whole
    notched = page & ~((xx > 480) & (yy > 300) & (yy < 650))  # a bite out of the right edge
    assert locate_page(_desk(notched)) is None
