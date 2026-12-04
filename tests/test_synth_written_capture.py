"""Capture degradation and image-only PDFs for the synthetic written set (plan sections 5.4, 7).

The profiles and the distortion are the M-ALL ones in ``scripts.mall_smoke.make_synthetic``,
imported and not copied. Phone-rough is excluded as the owner specified.
"""

from __future__ import annotations

import io
from pathlib import Path

import fitz
import pytest
from PIL import Image, ImageDraw

from scripts.synth_written import capture

PAGE_PT = (300.0, 400.0)


def _canvas(profile: str) -> Image.Image:
    dpi = capture.render_dpi(profile)
    size = (round(PAGE_PT[0] * dpi / 72), round(PAGE_PT[1] * dpi / 72))
    image = Image.new("RGB", size, (255, 255, 255))
    ImageDraw.Draw(image).rectangle((40, 60, size[0] - 80, 120), fill=(10, 10, 80))
    return image


def _scan(profile: str, seed: int = 5, pages: int = 2) -> list[capture.Captured]:
    return [capture.capture_page(_canvas(profile), profile, seed, n) for n in range(1, pages + 1)]


def test_only_the_three_owner_profiles_are_allowed():
    assert capture.PROFILES == ("scanner-clean", "phone-mild", "phone-moderate")
    for bad in ("phone-rough", "bogus"):
        with pytest.raises(ValueError, match="profile"):
            capture.render_dpi(bad)
        with pytest.raises(ValueError, match="profile"):
            capture.capture_page(_canvas("phone-mild"), bad, 1, 1)


def test_pages_are_rendered_at_the_m_all_dpi():
    assert capture.render_dpi("scanner-clean") == 200
    assert capture.render_dpi("phone-mild") == 150
    assert capture.render_dpi("phone-moderate") == 150


def test_a_captured_page_is_a_jpeg_with_its_record():
    for profile, quality in (("scanner-clean", 92), ("phone-mild", 80), ("phone-moderate", 70)):
        page = capture.capture_page(_canvas(profile), profile, 3, 1)
        image = Image.open(io.BytesIO(page.jpeg))
        assert image.format == "JPEG" and image.size == _canvas(profile).size
        assert page.record["profile"] == profile
        assert page.record["jpeg_quality"] == quality
        assert page.record["dpi"] == capture.render_dpi(profile)
        assert page.record["page"] == 1
        assert page.record["bytes"] == len(page.jpeg)


def test_phone_profiles_distort_and_scanner_clean_does_not():
    clean = capture.capture_page(_canvas("scanner-clean"), "scanner-clean", 3, 1)
    assert clean.record["rotation_deg"] == 0.0 and clean.record["noise_sigma"] == 0.0
    mild = capture.capture_page(_canvas("phone-mild"), "phone-mild", 3, 1)
    moderate = capture.capture_page(_canvas("phone-moderate"), "phone-moderate", 3, 1)
    assert mild.record["noise_sigma"] == 2.5 and moderate.record["noise_sigma"] == 4.5
    assert abs(mild.record["rotation_deg"]) <= 0.8 and abs(moderate.record["rotation_deg"]) <= 1.6


def test_capture_is_deterministic_and_each_page_draws_its_own_jitter():
    first = capture.capture_page(_canvas("phone-mild"), "phone-mild", 3, 1)
    again = capture.capture_page(_canvas("phone-mild"), "phone-mild", 3, 1)
    other_page = capture.capture_page(_canvas("phone-mild"), "phone-mild", 3, 2)
    other_seed = capture.capture_page(_canvas("phone-mild"), "phone-mild", 4, 1)
    assert first == again
    assert first.jpeg != other_page.jpeg and first.jpeg != other_seed.jpeg


def test_the_scan_is_image_only_with_one_page_image_each_and_no_metadata(tmp_path: Path):
    path = tmp_path / "0625_s23_42.pdf"
    capture.write_scan(_scan("phone-mild"), [PAGE_PT, PAGE_PT], path)
    with fitz.open(path) as doc:
        assert doc.page_count == 2
        for page in doc:
            assert str(page.get_text("text")).strip() == ""
            assert len(page.get_images()) == 1
            assert (page.rect.width, page.rect.height) == PAGE_PT
        fields = {
            k: v for k, v in (doc.metadata or {}).items() if k not in ("format", "encryption")
        }
        assert fields and not any(fields.values())
    assert capture.text_characters(path) == 0


def test_the_scan_bytes_do_not_depend_on_when_it_was_written(tmp_path: Path):
    pages = _scan("phone-moderate")
    capture.write_scan(pages, [PAGE_PT, PAGE_PT], tmp_path / "a.pdf")
    capture.write_scan(pages, [PAGE_PT, PAGE_PT], tmp_path / "b.pdf")
    assert (tmp_path / "a.pdf").read_bytes() == (tmp_path / "b.pdf").read_bytes()


def test_a_pdf_with_a_text_layer_is_counted_as_having_text(tmp_path: Path):
    doc = fitz.open()
    doc.new_page(width=300, height=400).insert_text((40, 60), "Q1 answer")
    path = tmp_path / "text.pdf"
    doc.save(path)
    doc.close()
    assert capture.text_characters(path) >= 8
    with pytest.raises(ValueError, match="text"):
        capture.require_image_only(path)


def test_scan_page_and_size_counts_must_match(tmp_path: Path):
    with pytest.raises(ValueError, match="sizes"):
        capture.write_scan(_scan("phone-mild"), [PAGE_PT], tmp_path / "x.pdf")


def test_scan_names_are_the_neutral_paper_stem_only(tmp_path: Path):
    assert capture.scan_path(tmp_path, "0625_s23_42") == tmp_path / "0625_s23_42.pdf"
    for stem in ("0625_s23_42_full", "0625_s23_42-truth", "marks_0625_s23_42", "../0625_s23_42"):
        with pytest.raises(ValueError, match="stem"):
            capture.scan_path(tmp_path, stem)
