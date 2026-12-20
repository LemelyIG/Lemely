"""Unit tests for lemely.io.scan_render (#260, #249): the preview and crop renders."""

from __future__ import annotations

import io
import itertools
import pickle
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageOps

from lemely.io.rasterise import iter_scan_pages, rasterise_scan_to_pages, single_channel_or_rgb
from lemely.io.reread import padded_crop_rect
from lemely.io.scan_render import (
    CROP_RENDER_DPI,
    EXIF_ORIENTATION_TAG,
    MAX_CROP_PX,
    PAGE_OUTLINE_RGB,
    PREVIEW_LONG_EDGE_PX,
    RenderRefused,
    crop_image_scan,
    crop_pdf_scan,
    outline_box_png,
    outline_stroke_px,
    page_image_scan,
    page_pdf_scan,
    pdf_crop_plan,
    render_preview_png,
)
from tests.fakes_reader_agreement import (
    dark_pixels,
    expected_upright,
    oriented_tiff,
    wide_grey_scan,
)
from tests.pdf_fakes import empty_page_tree_pdf
from tests.sandbox_fixtures import sandboxed  # noqa: F401

_REASONS = ("no_pages", "page_out_of_range", "page_too_large", "box_unusable")
_BOX = [100, 100, 300, 400]  # [ymin, xmin, ymax, xmax]
_UPRIGHT_SIZE = (600, 300)


def _pdf(*, pages: int = 1, width: float = 595.0, height: float = 842.0) -> bytes:
    """A blank synthetic PDF of ``pages`` pages of the given size in points."""
    doc = pymupdf.open()
    try:
        for _ in range(pages):
            doc.new_page(width=width, height=height)
        data: bytes = doc.tobytes()
    finally:
        doc.close()
    return data


def _phone_photo() -> bytes:
    """A JPEG stored sideways with EXIF orientation 6, a red mark at ``_BOX`` upright."""
    width, height = _UPRIGHT_SIZE
    image = Image.new("RGB", (width, height), (255, 255, 255))
    ymin, xmin, ymax, xmax = _BOX
    ImageDraw.Draw(image).rectangle(
        (
            xmin / 1000 * width,
            ymin / 1000 * height,
            xmax / 1000 * width - 1,
            ymax / 1000 * height - 1,
        ),
        fill=(255, 0, 0),
    )
    exif = Image.Exif()
    exif[EXIF_ORIENTATION_TAG] = 6
    buf = io.BytesIO()
    # Orientation 6 stores the page turned a quarter: ROTATE_90 is the inverse
    # of the ROTATE_270 that exif_transpose applies for it.
    image.transpose(Image.Transpose.ROTATE_90).save(
        buf, format="JPEG", exif=exif.tobytes(), quality=95
    )
    return buf.getvalue()


class RenderPreviewPngTests(unittest.TestCase):
    def test_render_preview_png_draws_page_one_of_a_pdf_at_72_dpi(self) -> None:
        png = render_preview_png(_pdf(pages=2, width=595.0, height=842.0))
        self.assertEqual(Image.open(io.BytesIO(png)).size, (595, 842))
        self.assertLessEqual(max(Image.open(io.BytesIO(png)).size), PREVIEW_LONG_EDGE_PX)

    def test_render_preview_png_refuses_a_document_with_no_pages(self) -> None:
        with self.assertRaises(RenderRefused) as caught:
            render_preview_png(empty_page_tree_pdf())
        self.assertEqual(caught.exception.reason, "no_pages")
        self.assertEqual(str(caught.exception), "Stored scan has no pages")


class CropPdfScanTests(unittest.TestCase):
    def test_crop_pdf_scan_crops_the_named_page_of_a_pdf(self) -> None:
        png = crop_pdf_scan(_pdf(pages=3), 1, list(_BOX))
        width, height = Image.open(io.BytesIO(png)).size
        self.assertGreater(width, 0)
        self.assertLessEqual(width * height, MAX_CROP_PX)

    def test_crop_pdf_scan_refuses_a_page_out_of_range_without_rendering(self) -> None:
        scan = _pdf(pages=3)
        with (
            patch.object(pymupdf.Document, "load_page") as load_page,
            self.assertRaises(RenderRefused) as caught,
        ):
            crop_pdf_scan(scan, 9, list(_BOX))
        load_page.assert_not_called()
        self.assertEqual(caught.exception.reason, "page_out_of_range")
        self.assertEqual(str(caught.exception), "Stored crop region names page 10 of a 3-page scan")
        self.assertEqual(caught.exception.fields, {"page_count": 3})

    def test_crop_pdf_scan_refuses_a_page_too_large_to_render(self) -> None:
        # A whole-page box on a 500,000 pt page is over the render ceiling even
        # at 1 dpi, so it is refused before anything is rasterised; the file is
        # a few hundred bytes.
        scan = _pdf(pages=3, width=500_000.0, height=500_000.0)
        self.assertLess(len(scan), 2_000)
        with self.assertRaises(RenderRefused) as caught:
            crop_pdf_scan(scan, 1, [0, 0, 1000, 1000])
        self.assertEqual(caught.exception.reason, "page_too_large")
        self.assertEqual(str(caught.exception), "This scan's pages are too large to render")
        self.assertEqual(caught.exception.fields, {"width_pt": 500_000.0, "height_pt": 500_000.0})

    def test_pdf_crop_plan_renders_an_a4_box_at_the_crop_dpi(self) -> None:
        plan = pdf_crop_plan(pymupdf.Rect(0, 0, 595, 842), list(_BOX))
        assert plan is not None
        self.assertEqual(plan.dpi, CROP_RENDER_DPI)


class CropImageScanTests(unittest.TestCase):
    def test_crop_image_scan_matches_the_route_helper_it_replaces(self) -> None:
        scan = _phone_photo()
        upright = ImageOps.exif_transpose(Image.open(io.BytesIO(scan))).convert("RGB")
        self.assertEqual(upright.size, _UPRIGHT_SIZE)
        rect = padded_crop_rect(upright.width, upright.height, list(_BOX))
        region = upright.crop(rect)
        want = region.resize((region.width * 2, region.height * 2), Image.Resampling.LANCZOS)

        got = Image.open(io.BytesIO(crop_image_scan(scan, list(_BOX)))).convert("RGB")

        self.assertEqual(got.size, want.size)
        self.assertEqual(got.tobytes(), want.tobytes())

    @pytest.mark.usefixtures("sandboxed")
    def test_crop_agrees_with_extraction_for_an_oriented_tiff(self) -> None:
        """#275: Pillow turns a TIFF upright when it loads it and drops the
        orientation tag, and its header already reports the upright size.
        The crop read the tag before the load and turned the region again,
        so a box extraction drew around the mark cropped blank paper.
        Extraction boxes the mark on its upright page (0-1000, as the model
        does); the crop of that box is the same padded region of
        ``expected_upright`` (an independent upright frame), upscaled as the
        crop upscales, pixel for pixel."""
        for compression, orientation in itertools.product(("raw", "tiff_lzw"), (6, 8)):
            with self.subTest(compression=compression, orientation=orientation):
                scan = oriented_tiff(
                    "L", (600, 300), orientation, compression=compression, mark=(20, 30, 120, 90)
                )
                with tempfile.TemporaryDirectory() as scratch:
                    path = Path(scratch) / "scan.tif"
                    path.write_bytes(scan)
                    (page,) = rasterise_scan_to_pages(path)
                with Image.open(io.BytesIO(page.png_bytes)) as decoded:
                    dark = decoded.convert("L").point(lambda v: 255 if v < 128 else 0).getbbox()
                assert dark is not None
                left, top, right, bottom = dark
                box = [
                    top * 1000 // page.height,
                    left * 1000 // page.width,
                    -(-bottom * 1000 // page.height),
                    -(-right * 1000 // page.width),
                ]

                png = crop_image_scan(scan, box)

                upright = expected_upright(scan).convert("RGB")
                region = upright.crop(padded_crop_rect(upright.width, upright.height, box))
                want = region.resize(
                    (region.width * 2, region.height * 2), Image.Resampling.LANCZOS
                )
                with Image.open(io.BytesIO(png)) as crop:
                    got = crop.convert("RGB")
                self.assertEqual(got.size, want.size)
                self.assertEqual(got.tobytes(), want.tobytes())
                self.assertGreater(dark_pixels(png, got.size), 100)

    @pytest.mark.usefixtures("sandboxed")
    def test_an_all_ink_crop_of_a_wide_grey_scan_keeps_extractions_tone(self) -> None:
        """#275: wide grey is scaled by a full scale inferred from the
        image's maximum. The crop must infer it from the whole image, as
        extraction does, not from the region: a region that is all ink is
        flat, and a flat image maps to white, so the teacher was shown blank
        paper where the model read ink. 12-bit samples in a 16-bit
        container: ink 200 is about 12 in "L", paper 4000 about 249."""
        scan = wide_grey_scan("I;16", (400, 300), 4000, 200, (0, 0, 400, 200), image_format="PNG")
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "scan.png"
            path.write_bytes(scan)
            (page,) = rasterise_scan_to_pages(path)
        with Image.open(io.BytesIO(page.png_bytes)) as decoded:
            extracted_ink = decoded.convert("L").getpixel((200, 50))
        self.assertLessEqual(abs(cast("int", extracted_ink) - round(200 * 255 / 4095)), 1)

        # [ymin, xmin, ymax, xmax]: well inside the ink, padding included.
        png = crop_image_scan(scan, [100, 300, 300, 700])

        with Image.open(io.BytesIO(png)) as crop:
            self.assertEqual(crop.convert("L").getextrema(), (extracted_ink, extracted_ink))

    def test_crop_image_scan_refuses_a_page_the_single_image_lacks(self) -> None:
        with self.assertRaises(RenderRefused) as caught:
            crop_image_scan(_phone_photo(), list(_BOX), page=1)
        self.assertEqual(caught.exception.reason, "page_out_of_range")
        self.assertEqual(str(caught.exception), "Stored crop region names page 2 of a 1-page scan")


#: The transparent scans' page: (width, height), the ink box in pixels
#: (left, top, right, bottom), and a 0-1000 box over it and one over blank
#: canvas only, padding included ([ymin, xmin, ymax, xmax]).
_CANVAS_SIZE = (400, 300)
_CANVAS_INK = (40, 30, 160, 120)
_INK_BOX = [100, 100, 400, 400]
_BLANK_BOX = [700, 700, 900, 900]


def _png(image: Image.Image, **params: object) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG", **params)
    return buf.getvalue()


def _low_bit_grey_png(
    bits: int, size: tuple[int, int], canvas: int, ink: int, ink_box: tuple[int, int, int, int]
) -> bytes:
    """A ``bits``-deep grey PNG (IHDR colour type 0) whose ``tRNS`` key is ``canvas``.

    Written by hand: Pillow saves grey at 8 bits only. ``canvas`` and ``ink``
    are raw samples (0 to ``2**bits - 1``), ``ink`` filling ``ink_box``.
    """
    width, height = size
    left, top, right, bottom = ink_box
    rows = bytearray()
    for y in range(height):
        acc, held, row = 0, 0, bytearray(b"\x00")
        for x in range(width):
            acc = (acc << bits) | (ink if left <= x < right and top <= y < bottom else canvas)
            held += bits
            if held == 8:
                row.append(acc)
                acc, held = 0, 0
        if held:
            row.append((acc << (8 - held)) & 0xFF)
        rows += row

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bits, 0, 0, 0, 0))
        + chunk(b"tRNS", struct.pack(">H", canvas))
        + chunk(b"IDAT", zlib.compress(bytes(rows)))
        + chunk(b"IEND", b"")
    )


def _transparent_scans() -> dict[str, bytes]:
    """Dark ink on a transparent canvas whose hidden colour is black, one per way of saying so.

    A drawing or tablet app exports its canvas as black under alpha 0; a
    palette, grey or RGB PNG names a transparent index or sample instead
    (``tRNS``). The 16-bit one holds 12-bit samples: its canvas, 4000, is
    the key, and would be grey 249 if it were not composited. The 2- and
    4-bit ones key a mid-grey canvas (sample 1 and 5, both grey 85 once
    Pillow scales them) around black ink (#291).
    """
    size, ink = _CANVAS_SIZE, _CANVAS_INK
    rgba = Image.new("RGBA", size, (0, 0, 0, 0))
    rgba.paste((0, 0, 0, 255), ink)
    grey_alpha = Image.new("LA", size, (0, 0))
    grey_alpha.paste((0, 255), ink)
    palette = Image.new("P", size, 0)
    palette.putpalette([0, 0, 0, 10, 10, 10])
    palette.paste(1, ink)
    grey = Image.new("L", size, 0)
    grey.paste(10, ink)
    rgb = Image.new("RGB", size, (0, 0, 0))
    rgb.paste((10, 10, 10), ink)
    return {
        "RGBA": _png(rgba),
        "LA": _png(grey_alpha),
        "P tRNS": _png(palette, transparency=0),
        "L tRNS": _png(grey, transparency=0),
        "RGB tRNS": _png(rgb, transparency=(0, 0, 0)),
        "I;16 tRNS": _png(
            Image.open(
                io.BytesIO(wide_grey_scan("I;16", size, 4000, 200, ink, image_format="PNG"))
            ),
            transparency=4000,
        ),
        "L;2 tRNS": _low_bit_grey_png(2, size, 1, 0, ink),
        "L;4 tRNS": _low_bit_grey_png(4, size, 5, 0, ink),
    }


def _grey(png: bytes) -> Image.Image:
    with Image.open(io.BytesIO(png)) as opened:
        return opened.convert("L")


def _extracted(scan: bytes) -> Image.Image:
    """The page the marker is sent, as "L"."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "scan"
        path.write_bytes(scan)
        (page,) = iter_scan_pages(path, 200.0)
    return _grey(page.png_bytes)


class TransparentScanTests(unittest.TestCase):
    """Final review R3, I2: a transparent canvas reached the marker, and the
    crop, as black, while the student's ink was on it. The marker, the
    crop and the preview must all show white canvas and dark ink."""

    def test_every_transparent_scan_reads_white_with_its_ink_on_every_path(self) -> None:
        for name, scan in _transparent_scans().items():
            with self.subTest(scan=name):
                with Image.open(io.BytesIO(scan)) as opened:
                    self.assertTrue(
                        opened.mode in ("RGBA", "LA") or "transparency" in opened.info, name
                    )
                marker = _extracted(scan)
                self.assertEqual(marker.getpixel((350, 250)), 255)
                self.assertLess(cast("int", marker.getpixel((100, 75))), 64)

                self.assertEqual(_grey(crop_image_scan(scan, _BLANK_BOX)).getextrema(), (255, 255))
                ink_low, _ = cast(
                    "tuple[int, int]", _grey(crop_image_scan(scan, _INK_BOX)).getextrema()
                )
                self.assertLess(ink_low, 64)

                preview = _grey(render_preview_png(scan))
                width, height = preview.size
                self.assertEqual(preview.getpixel((width * 7 // 8, height * 5 // 6)), 255)
                self.assertLess(cast("int", preview.getpixel((width // 4, height // 4))), 64)

    def test_a_keyed_page_is_copied_unless_the_caller_gives_it_up(self) -> None:
        """An "L" or "RGB" page with a key is the one mode the conversion
        returns as it is, so compositing it writes into the caller's image
        unless the caller says it is done with it (``in_place``)."""
        for mode, canvas in (("L", 0), ("RGB", (0, 0, 0))):
            with self.subTest(mode=mode):
                page = Image.new(mode, (4, 2), canvas)
                page.info["transparency"] = canvas

                kept = single_channel_or_rgb(page)

                self.assertIsNot(kept, page)
                self.assertEqual(kept.convert("L").getextrema(), (255, 255))
                self.assertEqual(page.getpixel((0, 0)), canvas)
                self.assertEqual(page.info["transparency"], canvas)

                given_up = single_channel_or_rgb(page, in_place=True)

                self.assertIs(given_up, page)
                self.assertEqual(page.convert("L").getextrema(), (255, 255))
                self.assertNotIn("transparency", page.info)


def _oriented(image: Image.Image, image_format: str, orientation: int, **params: object) -> bytes:
    """``image`` (upright) stored as a camera stores it for EXIF ``orientation`` 6, tagged so."""
    assert orientation == 6
    exif = Image.Exif()
    exif[EXIF_ORIENTATION_TAG] = orientation
    buf = io.BytesIO()
    # Orientation 6 stores the page turned a quarter: ROTATE_90 undoes the
    # ROTATE_270 that exif_transpose applies for it.
    image.transpose(Image.Transpose.ROTATE_90).save(
        buf, format=image_format, exif=exif.tobytes(), **params
    )
    return buf.getvalue()


def _marked_page(size: tuple[int, int]) -> Image.Image:
    """A white "L" page with a dark mark in its top-left corner and a grey bar along its foot."""
    width, height = size
    page = Image.new("L", size, 255)
    page.paste(20, (width // 10, height // 10, width // 3, height // 4))
    page.paste(128, (0, height * 9 // 10, width, height))
    return page


def _image_previews() -> dict[str, bytes]:
    """Image scans the MuPDF preview drew unlike the marker (final review R3, I1)."""
    page = _marked_page((300, 600))
    return {
        # MuPDF honours EXIF orientation in a JPEG only.
        "PNG, eXIf orientation 6": _oriented(page, "PNG", 6),
        "TIFF, Orientation 6": oriented_tiff(
            "L", (600, 300), 6, compression="raw", mark=(20, 30, 120, 90)
        ),
        # 12-bit samples in a 16-bit container: MuPDF drew them nearly black.
        "TIFF, 12-bit grey": wide_grey_scan(
            "I;16", (400, 300), 4000, 200, (40, 30, 160, 120), image_format="TIFF"
        ),
        "TIFF, normalised float grey": wide_grey_scan(
            "F", (400, 300), 0.95, 0.05, (40, 30, 160, 120), image_format="TIFF"
        ),
        # MuPDF cannot open a WebP at all.
        "WebP, EXIF orientation 6": _oriented(page.convert("RGB"), "WEBP", 6, lossless=True),
    }


class ImagePreviewTests(unittest.TestCase):
    """Final review R3, I1: an image's preview is the marker's view of it."""

    def test_an_image_preview_is_the_page_the_marker_is_sent(self) -> None:
        for name, scan in _image_previews().items():
            with self.subTest(scan=name):
                marker = _extracted(scan)
                self.assertLessEqual(max(marker.size), PREVIEW_LONG_EDGE_PX)

                preview = _grey(render_preview_png(scan))

                self.assertEqual(preview.size, marker.size)
                self.assertEqual(preview.tobytes(), marker.tobytes())

    def test_a_large_image_preview_is_the_marker_page_scaled_to_the_preview(self) -> None:
        """Past the preview's size the page is reduced before it is turned
        upright; it must still be the marker's page, scaled."""
        scan = _oriented(_marked_page((1200, 1800)), "PNG", 6)
        marker = _extracted(scan)
        self.assertEqual(marker.size, (1200, 1800))

        preview = _grey(render_preview_png(scan))

        self.assertEqual(preview.size, (561, PREVIEW_LONG_EDGE_PX))
        want = marker.resize(preview.size, Image.Resampling.LANCZOS, reducing_gap=3.0)
        difference = sum(
            abs(got - expected)
            for got, expected in zip(preview.tobytes(), want.tobytes(), strict=True)
        )
        self.assertLess(difference / (preview.width * preview.height), 1.0)
        self.assertEqual(preview.getpixel((100, 120)), want.getpixel((100, 120)))


class RenderRefusedTests(unittest.TestCase):
    def test_render_refused_pickles_with_message_reason_and_fields(self) -> None:
        for reason in _REASONS:
            with self.subTest(reason=reason):
                fields = {"width_pt": 8000.0}
                back = pickle.loads(pickle.dumps(RenderRefused("m", reason, fields)))  # noqa: S301
                self.assertIs(type(back), RenderRefused)
                self.assertEqual(str(back), "m")
                self.assertEqual(back.reason, reason)
                self.assertEqual(back.fields, fields)

                bare = pickle.loads(pickle.dumps(RenderRefused("m", reason)))  # noqa: S301
                self.assertIs(type(bare), RenderRefused)
                self.assertEqual(str(bare), "m")
                self.assertEqual(bare.reason, reason)
                self.assertEqual(bare.fields, {})

    def test_render_refused_keeps_all_three_values_in_args(self) -> None:
        exc = RenderRefused("m", "page_too_large", {"width_px": 1.0})
        self.assertEqual(exc.args, ("m", "page_too_large", {"width_px": 1.0}))


def _white_png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _contrast_against_white(rgb: tuple[int, int, int]) -> float:
    """WCAG 2 contrast ratio of ``rgb`` on white."""

    def channel(v: int) -> float:
        c = v / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in rgb)
    return 1.05 / (0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05)


def test_the_page_outline_is_the_owners_pale_blue() -> None:
    assert PAGE_OUTLINE_RGB == (0xB9, 0xCE, 0xDC)
    # Pale on white (about 1.6:1): the stroke, not a darker colour, keeps it visible.
    assert 1.5 < _contrast_against_white(PAGE_OUTLINE_RGB) < 1.7


def test_outline_box_png_draws_the_outline_around_the_box_and_leaves_the_rest() -> None:
    # box = [ymin, xmin, ymax, xmax] on a 0-1000 grid -> x 200..400, y 50..150 px
    out = Image.open(io.BytesIO(outline_box_png(_white_png(1000, 500), [100, 200, 300, 400])))
    out = out.convert("RGB")

    assert out.size == (1000, 500)
    stroke = outline_stroke_px(1000, 500)
    assert stroke == 6, "a heavy stroke: the pale colour is kept exact, not darkened"
    pad = stroke + stroke // 2
    mid_y = 100
    band = [out.getpixel((x, mid_y)) for x in range(200 - pad - 4, 200 - pad + stroke + 4)]
    assert [px == PAGE_OUTLINE_RGB for px in band].count(True) == stroke
    assert set(band) == {PAGE_OUTLINE_RGB, (255, 255, 255)}, "no ring of any other colour"
    assert out.getpixel((200 - 1, mid_y)) == (255, 255, 255), "the stroke stays off the box itself"
    assert out.getpixel((300, 100)) == (255, 255, 255), "the box interior stays untouched"
    assert out.getpixel((800, 400)) == (255, 255, 255), "the page outside stays untouched"
    colours = {colour for _, colour in out.getcolors(maxcolors=1000 * 500) or []}
    assert colours == {PAGE_OUTLINE_RGB, (255, 255, 255)}, "only the outline colour is added"


def test_outline_stroke_grows_with_the_page_and_never_thins_below_six_pixels() -> None:
    assert outline_stroke_px(300, 400) == 6
    assert outline_stroke_px(1240, 1754) == 11
    assert outline_stroke_px(2480, 3508) == 23


def test_a_crop_is_the_answer_unframed_while_the_page_view_is_outlined() -> None:
    """The outline is the whole-page view's: no crop render ever draws it."""
    image = Image.new("RGB", (600, 300), (255, 255, 255))
    ImageDraw.Draw(image).rectangle((150, 75, 299, 149), fill=(0, 0, 0))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    scan = buf.getvalue()
    box = [200, 200, 600, 700]

    crop = Image.open(io.BytesIO(crop_image_scan(scan, box))).convert("RGB")
    page = Image.open(io.BytesIO(page_image_scan(scan, box))).convert("RGB")

    def outline_pixels(img: Image.Image) -> int:
        return sum(
            n
            for n, colour in img.getcolors(img.width * img.height) or []
            if colour == PAGE_OUTLINE_RGB
        )

    assert outline_pixels(crop) == 0, "the crop carries no outline"
    assert outline_pixels(page) > 0, "the whole page does"

    pdf = _pdf()
    pdf_crop = Image.open(io.BytesIO(crop_pdf_scan(pdf, 0, box))).convert("RGB")
    pdf_page = Image.open(io.BytesIO(page_pdf_scan(pdf, 0, box))).convert("RGB")
    assert outline_pixels(pdf_crop) == 0
    assert outline_pixels(pdf_page) > 0


def _multi_frame(image_format: str, frames: list[Image.Image]) -> bytes:
    buf = io.BytesIO()
    frames[0].save(buf, format=image_format, save_all=True, append_images=frames[1:])
    return buf.getvalue()


def _inked(size: tuple[int, int], ink: tuple[int, int, int, int] | None) -> Image.Image:
    page = Image.new("RGB", size, (255, 255, 255))
    if ink is not None:
        page.paste((0, 0, 0), ink)
    return page


class MultiPageTiffTests(unittest.TestCase):
    """#304: a scanner writes a multi-page scan as one TIFF, a frame a page.
    Extraction read frame 0 only, so a student's later pages scored nothing,
    and the crop could not show them."""

    def setUp(self) -> None:
        self.scan = _multi_frame(
            "TIFF", [_inked(_CANVAS_SIZE, None), _inked(_CANVAS_SIZE, _CANVAS_INK)]
        )

    def _pages(self, scan: bytes) -> list[Image.Image]:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "scan"
            path.write_bytes(scan)
            return [_grey(page.png_bytes) for page in iter_scan_pages(path, 200.0)]

    def test_every_frame_is_a_page_for_the_marker(self) -> None:
        pages = self._pages(self.scan)

        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0].getextrema(), (255, 255))
        self.assertLess(cast("int", pages[1].getpixel((100, 75))), 64)
        self.assertEqual(pages[1].getpixel((350, 250)), 255)

    def test_the_crop_cuts_from_the_page_the_box_names(self) -> None:
        self.assertEqual(_grey(crop_image_scan(self.scan, _INK_BOX)).getextrema(), (255, 255))
        ink_low, _ = cast(
            "tuple[int, int]", _grey(crop_image_scan(self.scan, _INK_BOX, page=1)).getextrema()
        )
        self.assertLess(ink_low, 64)

        with self.assertRaises(RenderRefused) as caught:
            crop_image_scan(self.scan, _INK_BOX, page=2)
        self.assertEqual(caught.exception.reason, "page_out_of_range")

    def test_a_phone_photos_second_frame_is_not_a_page(self) -> None:
        """An MPO's second frame is a phone's depth or gain map, not a page."""
        photo = _multi_frame("MPO", [_inked(_CANVAS_SIZE, None), _inked(_CANVAS_SIZE, _CANVAS_INK)])
        with Image.open(io.BytesIO(photo)) as opened:
            self.assertEqual((opened.format, getattr(opened, "n_frames", 1)), ("MPO", 2))

        (page,) = self._pages(photo)

        self.assertEqual(page.getextrema(), (255, 255))
        with self.assertRaises(RenderRefused):
            crop_image_scan(photo, _INK_BOX, page=1)


if __name__ == "__main__":
    unittest.main()
