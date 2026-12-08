"""Capture channels and the PDF wrapper: the bytes carry what the channel promises."""

from __future__ import annotations

import io
from collections import Counter

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageOps

from scripts.synthcap import camera, channels, pdfwrap
from scripts.synthcap.common import rng
from scripts.synthcap.params import Params
from tests.missing_pages_synth import make_pdf

PARAMS = Params.load()
STD_LUMA = [
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113,
    92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99,
]  # fmt: skip


def estimate_q(im: Image.Image) -> int:
    """The libjpeg quality whose luma quantisation table equals the file's."""
    table = list(im.quantization[0])
    for q in range(1, 101):
        scale = 5000 // q if q < 50 else 200 - 2 * q
        if [min(255, max(1, (v * scale + 50) // 100)) for v in STD_LUMA] == table:
            return q
    raise AssertionError("no libjpeg quality matches the table")


def chroma_subsampling(data: bytes) -> int:
    from PIL import JpegImagePlugin

    with Image.open(io.BytesIO(data)) as im:
        return JpegImagePlugin.get_sampling(im)  # 0 = 4:4:4, 1 = 4:2:2, 2 = 4:2:0


@pytest.fixture(scope="module")
def page() -> Image.Image:
    doc = pymupdf.open(stream=make_pdf("0625/22/M/J/25", variant=1, pages=3), filetype="pdf")
    pix = doc[1].get_pixmap(dpi=100, alpha=False)
    doc.close()
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _camera_plan(**pins) -> camera.CameraPlan:
    base = camera.plan_camera(PARAMS, "clean", rng("ch-cam"))
    zero = {
        "tilt_x_deg": 0.0, "tilt_y_deg": 0.0, "inplane_deg": 0.0, "fill": 0.8, "turn_deg": 0,
        "turn_exif": False, "noise_sigma": 0.0, "isp_unsharp": 0.0, "defocus_sigma": 0.0,
    }  # fmt: skip
    return base.pinned(**{**zero, **pins})


def _capture(page, channel_name, **pins):
    gen = rng("ch", channel_name)
    cam = _camera_plan(**pins)
    chan = channels.plan_channel(PARAMS, channel_name, gen, scale=0.12)
    quad = camera.place_quad(page.size, chan.frame_wh, cam)
    frame, _ = camera.warp_page(
        page, quad, chan.frame_wh, Image.new("RGB", chan.frame_wh, (50, 40, 30))
    )
    data, applied = channels.encode_capture(frame, chan, cam, quad, gen)
    return data, applied, chan, frame


# -------------------------------------------------------------------------------- plans


def test_channel_shares_follow_the_params() -> None:
    counts = Counter(channels.choose_channel(PARAMS, rng("share", i)) for i in range(4000))
    for name in channels.CHANNELS:
        assert abs(counts[name] / 4000 - PARAMS.value("channel_share", name)) < 0.03


def test_native_frames_and_quality_follow_the_published_ranges() -> None:
    plans = [channels.plan_channel(PARAMS, "native", rng("n", i)) for i in range(500)]
    lo, hi = PARAMS.value("channel.native.long_edge", "range")
    assert all(lo - 8 <= p.frame_wh[1] <= hi + 8 and p.frame_wh[0] < p.frame_wh[1] for p in plans)
    assert Counter(p.frame_wh[1] // 100 for p in plans).most_common(1)[0][0] in (
        39,
        40,
    )  # the 12 MP mode
    assert all(p.subsampling == channels.SUBSAMPLING_420 for p in plans)
    iphone = [p.jpeg_q for p in plans if p.device == "iphone"]
    assert iphone and min(iphone) >= 88 and max(iphone) <= 96
    android = [p.jpeg_q for p in plans if p.device == "android"]
    assert min(android) >= 80 and max(android) <= 96 and min(android) < 88  # the q 80-95 half
    assert 0.10 < len(iphone) / len(plans) < 0.24  # Apple's share in Egypt


def test_in_app_frames_are_portrait_and_one_of_the_three_sizes() -> None:
    plans = [channels.plan_channel(PARAMS, "inapp", rng("a", i)) for i in range(300)]
    assert {p.frame_wh for p in plans} == {(480, 640), (720, 1280), (1080, 1920)}
    assert all(p.jpeg_q == 92 for p in plans)
    lo, hi = PARAMS.value("channel.inapp.corner_error", "range")
    assert all(lo <= p.corner_error <= hi for p in plans)
    assert max(w / h for w, h in {p.frame_wh for p in plans}) < 1.0  # portrait


def test_scanner_app_messaging_and_flatbed_plans() -> None:
    scan = [channels.plan_channel(PARAMS, "scanapp", rng("s", i)) for i in range(300)]
    assert all(1700 <= p.out_long_edge <= 2500 and 70 <= p.jpeg_q <= 90 for p in scan)
    assert 0.4 < sum(p.doc_filter is not None for p in scan) / 300 < 0.6
    assert {p.doc_filter for p in scan} == {None, "stretch", "binarise"}
    msg = [channels.plan_channel(PARAMS, "messaging", rng("m", i)) for i in range(500)]
    assert all(60 <= p.jpeg_q <= 85 and p.progressive for p in msg)
    sizes = Counter(p.out_long_edge for p in msg)
    assert sizes[1600] / 500 > 0.85 and any(1920 <= s <= 3000 for s in sizes)
    flat = channels.plan_channel(PARAMS, "flatbed", rng("f"))
    assert flat.jpeg_q == 37 and flat.subsampling == channels.SUBSAMPLING_420


def test_scale_shrinks_frames_and_pins_work() -> None:
    full = channels.plan_channel(PARAMS, "native", rng("x"))
    small = channels.plan_channel(PARAMS, "native", rng("x"), scale=0.1)
    assert small.frame_wh[1] == pytest.approx(full.frame_wh[1] * 0.1, abs=10)
    assert channels.plan_channel(PARAMS, "native", rng("x"), overrides={"jpeg_q": 50}).jpeg_q == 50
    with pytest.raises(KeyError):
        full.pinned(nope=1)
    with pytest.raises(ValueError, match="unknown channel"):
        channels.plan_channel(PARAMS, "carrier-pigeon", rng("x"))


# ---------------------------------------------------------------------------------- bytes


def test_native_jpeg_has_the_planned_quality_and_420_subsampling(page) -> None:
    data, applied, chan, frame = _capture(page, "native")
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "JPEG" and im.size == frame.size
        assert estimate_q(im) == chan.jpeg_q
    assert chroma_subsampling(data) == 2
    assert applied["exif_orientation"] is None


@pytest.mark.parametrize("turn", [90, 180, 270])
def test_a_whole_turn_in_exif_reads_upright_and_baked_in_stays_sideways(page, turn) -> None:
    upright, _, _, frame = _capture(page, "native")
    tagged, applied, _, _ = _capture(page, "native", turn_deg=turn, turn_exif=True)
    with Image.open(io.BytesIO(tagged)) as im:
        assert im.size == (frame.size[1], frame.size[0]) if turn != 180 else im.size == frame.size
        fixed = ImageOps.exif_transpose(im)
    assert applied["exif_orientation"] in (3, 6, 8)
    assert fixed.size == frame.size
    reference = np.asarray(Image.open(io.BytesIO(upright)).convert("L"), dtype=float)
    got = np.asarray(fixed.convert("L"), dtype=float)
    assert (
        np.abs(reference - got).mean() < 12
    )  # the same picture, up to JPEG and nearest-rotation loss
    baked, info, _, _ = _capture(page, "native", turn_deg=turn, turn_exif=False)
    with Image.open(io.BytesIO(baked)) as im:
        assert im.getexif().get(0x0112) in (None, 1)
        assert ImageOps.exif_transpose(im).size == im.size  # nothing to undo
    assert info["exif_orientation"] is None and info["turned_cw"] == turn


def test_in_app_capture_is_a_double_jpeg_with_the_page_stretched_to_the_frame(page) -> None:
    data, applied, chan, frame = _capture(page, "inapp")
    with Image.open(io.BytesIO(data)) as im:
        assert im.size == chan.frame_wh and not im.getexif()
        assert estimate_q(im) == 92
        grey = np.asarray(im.convert("L"), dtype=float)
    assert applied["passes"] == 2
    border = np.concatenate(
        [grey[:3].ravel(), grey[-3:].ravel(), grey[:, :3].ravel(), grey[:, -3:].ravel()]
    )
    assert np.mean(border > 150) > 0.9  # the page runs to the frame edge
    assert np.mean(grey > 150) > 0.7
    # without the page-finding warp the desk would show: the camera frame is mostly desk
    assert np.asarray(frame.convert("L"), dtype=float).mean() < grey.mean()


def test_in_app_corner_error_moves_the_found_quad_and_a_bigger_error_costs_edge_quality(
    page,
) -> None:
    gen_a, gen_b = rng("e", 1), rng("e", 1)
    cam = _camera_plan()
    chan = channels.plan_channel(PARAMS, "inapp", rng("e", 0), scale=0.4)
    quad = camera.place_quad(page.size, chan.frame_wh, cam)
    frame, _ = camera.warp_page(
        page, quad, chan.frame_wh, Image.new("RGB", chan.frame_wh, (50, 40, 30))
    )
    _, small = channels.encode_capture(frame, chan.pinned(corner_error=0.0), cam, quad, gen_a)
    _, big = channels.encode_capture(frame, chan.pinned(corner_error=0.04), cam, quad, gen_b)
    err_small = np.abs(np.array(small["found_quad"]) - quad).max()
    err_big = np.abs(np.array(big["found_quad"]) - quad).max()
    assert err_small <= 1.0 and err_big > err_small + 2.0  # small only from clipping to the frame


def test_scanner_app_page_is_a_dewarped_a4_and_binarising_leaves_two_levels(page) -> None:
    data, applied, chan, _ = _capture(page, "scanapp")
    with Image.open(io.BytesIO(data)) as im:
        assert im.size[1] / im.size[0] == pytest.approx(channels.A4_ASPECT, rel=0.02)
        assert estimate_q(im) == chan.jpeg_q
    gen = rng("scan-filter")
    cam = _camera_plan()
    base = channels.plan_channel(PARAMS, "scanapp", rng("sf"), scale=0.12)
    quad = camera.place_quad(page.size, base.frame_wh, cam)
    frame, _ = camera.warp_page(
        page, quad, base.frame_wh, Image.new("RGB", base.frame_wh, (50, 40, 30))
    )
    bw_data, _ = channels.encode_capture(
        frame, base.pinned(doc_filter="binarise", jpeg_q=95), cam, quad, gen
    )
    grey = np.asarray(Image.open(io.BytesIO(bw_data)).convert("L"))
    assert np.mean((grey < 40) | (grey > 215)) > 0.97
    plain, _ = channels.encode_capture(
        frame, base.pinned(doc_filter=None, jpeg_q=95), cam, quad, gen
    )
    plain_grey = np.asarray(Image.open(io.BytesIO(plain)).convert("L"))
    assert (
        np.mean((plain_grey < 40) | (plain_grey > 215)) < np.mean((grey < 40) | (grey > 215)) - 0.03
    )
    stretched = channels._document_filter(frame, "stretch")
    assert np.asarray(stretched.convert("L")).max() == 255  # paper pushed to white


def test_messaging_resends_a_native_jpeg_smaller_progressive_without_exif(page) -> None:
    data, applied, chan, frame = _capture(page, "messaging", turn_deg=90, turn_exif=True)
    with Image.open(io.BytesIO(data)) as im:
        assert max(im.size) == chan.out_long_edge
        assert im.info.get("progressive") or im.info.get("progression")
        assert not im.getexif()
        assert estimate_q(im) == chan.jpeg_q
    assert chan.jpeg_q <= 85 and applied["first_q"] >= 80
    # the chat app applied the tag before dropping it: upright (portrait like the camera frame)
    with Image.open(io.BytesIO(data)) as im:
        assert im.size[0] < im.size[1]


def test_messaging_keeps_a_baked_in_turn_because_no_tag_exists_to_fix_it(page) -> None:
    data, _, _, _ = _capture(page, "messaging", turn_deg=90, turn_exif=False)
    with Image.open(io.BytesIO(data)) as im:
        assert im.size[0] > im.size[1]  # sideways stays sideways


def test_flatbed_pins_the_paper_and_carries_q37_ringing(page) -> None:
    data, applied = channels.encode_flatbed(page, PARAMS, rng("fb"))
    with Image.open(io.BytesIO(data)) as im:
        assert estimate_q(im) == 37 and im.size == page.size
        grey = np.asarray(im.convert("L"), dtype=float)
    assert chroma_subsampling(data) == 2
    assert 0.6 < applied["flat_share"] < 0.97
    assert int(np.median(grey)) == 252  # paper pinned at one grey, as the Epson anchors
    assert (np.abs(grey - 252) < 1.5).mean() > 0.6
    near_ink = grey[(grey > 200) & (grey != 252)]
    assert near_ink.size > 100  # ringing around the ink: paper-ish pixels that are not exactly 252
    better, _ = channels.encode_flatbed(page, PARAMS, rng("fb"), quality=90)
    assert len(better) > len(data) * 1.5


def test_a_non_camera_channel_cannot_encode_a_capture(page) -> None:
    _, _, chan, frame = _capture(page, "native")
    with pytest.raises(ValueError, match="not a camera channel"):
        channels.encode_capture(
            frame, chan.pinned(name="flatbed"), _camera_plan(), np.zeros((4, 2)), rng("x")
        )


def test_encoding_is_deterministic(page) -> None:
    assert _capture(page, "inapp")[0] == _capture(page, "inapp")[0]
    assert _capture(page, "messaging")[0] == _capture(page, "messaging")[0]


# ------------------------------------------------------------------------------ the PDF


def test_the_pdf_has_one_page_per_jpeg_at_its_pixel_size_and_round_trips_exactly(page) -> None:
    pages = [
        channels.jpeg_bytes(Image.new("RGB", (301, 401), (200, 10, 10)), 85),
        channels.jpeg_bytes(Image.new("RGB", (120, 90), (10, 200, 10)), 60, progressive=True),
        channels.jpeg_bytes(Image.new("L", (64, 64), 128).convert("RGB"), 50),
    ]
    pdf = pdfwrap.assemble_pdf(pages)
    assert pdf == pdfwrap.assemble_pdf(pages)  # no clock, no random ID
    assert pdfwrap.extract_jpegs(pdf) == pages  # byte for byte, never re-encoded
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        assert doc.page_count == 3
        assert [(round(p.rect.width), round(p.rect.height)) for p in doc] == [
            (301, 401),
            (120, 90),
            (64, 64),
        ]
        assert doc[0].get_pixmap(dpi=72).pixel(10, 10)[:3] == pytest.approx((200, 10, 10), abs=12)
    finally:
        doc.close()


def test_extract_falls_back_to_pymupdf_for_a_pdf_not_written_here(page) -> None:
    jpeg = channels.jpeg_bytes(page, 90)
    doc = pymupdf.open()
    sheet = doc.new_page(width=page.width, height=page.height)
    sheet.insert_image(sheet.rect, stream=jpeg)
    foreign = doc.tobytes()
    doc.close()
    got = pdfwrap.extract_jpegs(foreign)
    assert len(got) == 1 and got[0][:2] == b"\xff\xd8"
    with pytest.raises(ValueError, match="at least one"):
        pdfwrap.assemble_pdf([])
    with pytest.raises(ValueError, match="JPEG"):
        pdfwrap.assemble_pdf([b"\x89PNG" + b"\x00" * 100])


def test_scan_limits_flag_a_generated_file_that_would_be_refused(page, monkeypatch) -> None:
    jpegs = [channels.jpeg_bytes(page, 80)]
    pdf = pdfwrap.assemble_pdf(jpegs)
    assert pdfwrap.check_limits(jpegs, pdf) == []
    monkeypatch.setattr(pdfwrap, "MAX_PAGE_PX", 1000)
    monkeypatch.setattr(pdfwrap, "MAX_SCAN_BYTES", 100)
    monkeypatch.setattr(pdfwrap, "MAX_SCAN_PAGES", 0)
    problems = pdfwrap.check_limits(jpegs, pdf)
    assert len(problems) == 3 and any("exceeds 100" in p for p in problems)


def test_a_full_size_native_frame_and_every_planned_page_respect_lemelys_limits() -> None:
    for name in ("native", "inapp", "scanapp", "messaging"):
        for i in range(60):
            chan = channels.plan_channel(PARAMS, name, rng("lim", name, i))
            w, h = chan.frame_wh
            assert w * h <= pdfwrap.MAX_PAGE_PX, (name, chan.frame_wh)
            if chan.out_long_edge:
                assert chan.out_long_edge <= 4096 or name == "scanapp"
