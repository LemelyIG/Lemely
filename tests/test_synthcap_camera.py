"""Camera model: plans stay in range; each geometric and photometric step is measurable."""

from __future__ import annotations

import math

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageFilter

from scripts.synthcap import camera
from scripts.synthcap.common import TIERS, rng
from scripts.synthcap.params import Params
from tests.missing_pages_synth import make_pdf

PARAMS = Params.load()


@pytest.fixture(scope="module")
def page() -> Image.Image:
    doc = pymupdf.open(stream=make_pdf("0625/22/M/J/25", variant=1, pages=3), filetype="pdf")
    pix = doc[1].get_pixmap(dpi=60, alpha=False)
    doc.close()
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def _plan(tier: str = "clean", seed: int = 0, **pins: float) -> camera.CameraPlan:
    base = camera.plan_camera(PARAMS, tier, rng("camera-test", tier, seed))
    zero = {
        "tilt_x_deg": 0.0, "tilt_y_deg": 0.0, "inplane_deg": 0.0, "light_gradient": 0.0,
        "shadow_darkening": 0.0, "shadow_penumbra": 0.0, "shadow_area": 0.0,
        "exposure_ev": 0.0, "wb_r": 1.0, "wb_b": 1.0, "defocus_sigma": 0.0, "motion_len": 0.0,
        "noise_sigma": 0.0, "chroma_noise": 0.0, "isp_unsharp": 0.0, "turn_deg": 0,
        "turn_exif": False, "fill": 0.6, "far_framing": False,
    }  # fmt: skip
    return base.pinned(**{**zero, **pins})


def _scene(page: Image.Image, plan: camera.CameraPlan, frame=(300, 400), bg=(60, 45, 35)):
    quad = camera.place_quad(page.size, frame, plan)
    frame_img, mask = camera.warp_page(page, quad, frame, Image.new("RGB", frame, bg))
    return quad, frame_img, mask


# ------------------------------------------------------------------------------- plans


def test_plans_are_deterministic_and_pinnable() -> None:
    a = camera.plan_camera(PARAMS, "typical", rng("p", 1))
    assert a == camera.plan_camera(PARAMS, "typical", rng("p", 1))
    assert a != camera.plan_camera(PARAMS, "typical", rng("p", 2))
    assert a.pinned(defocus_sigma=2.5).defocus_sigma == 2.5
    assert a.record()["fill"] == a.fill
    with pytest.raises(KeyError, match="unknown CameraPlan"):
        a.pinned(no_such_field=1)
    sweep = camera.plan_camera(PARAMS, "typical", rng("p", 1), overrides={"noise_sigma": 9.0})
    assert sweep.noise_sigma == 9.0 and sweep.defocus_sigma == a.defocus_sigma


@pytest.mark.parametrize("tier", TIERS)
def test_every_drawn_number_stays_inside_its_tier_range(tier) -> None:
    plans = [camera.plan_camera(PARAMS, tier, rng("range", tier, i)) for i in range(400)]

    def inside(name: str, values: list[float], *, absolute: bool = False) -> None:
        lo, hi = PARAMS.tier_range(name, tier)
        for v in values:
            v = abs(v) if absolute else v
            assert lo - 1e-9 <= v <= hi + 1e-9, (name, v)

    near = [p for p in plans if not p.far_framing]
    far = [p for p in plans if p.far_framing]
    inside("scene.page_fill", [p.fill for p in near])
    if far:
        inside("scene.page_fill_far", [p.fill for p in far])
    inside("camera.inplane_deg", [p.inplane_deg for p in plans], absolute=True)
    inside("camera.defocus_sigma", [p.defocus_sigma for p in plans])
    inside("camera.noise_sigma", [p.noise_sigma for p in plans])
    inside("camera.exposure_ev", [p.exposure_ev for p in plans])
    inside("camera.wb_gain_r", [p.wb_r for p in plans])
    inside("camera.lighting_gradient", [p.light_gradient for p in plans])
    inside("camera.motion_len", [p.motion_len for p in plans])
    inside("camera.isp_unsharp", [p.isp_unsharp for p in plans])
    tilts = [max(abs(p.tilt_x_deg), abs(p.tilt_y_deg)) for p in plans]
    assert max(tilts) <= {"clean": 3.0, "typical": 15.0, "hard": 30.0}[tier] + 1e-9
    shadowed = [p for p in plans if p.shadow_darkening > 0]
    share = len(shadowed) / len(plans)
    expected = PARAMS.tier_range("camera.shadow_p", tier)[0]
    assert abs(share - expected) < 0.08
    for p in shadowed:
        lo, hi = PARAMS.tier_range("camera.shadow_area", tier)
        assert lo <= p.shadow_area <= hi


def test_far_framing_only_appears_where_the_tier_allows_it() -> None:
    share = {
        tier: sum(
            camera.plan_camera(PARAMS, tier, rng("far", tier, i)).far_framing for i in range(600)
        )
        / 600
        for tier in TIERS
    }
    assert share["clean"] == 0.0
    assert 0.12 < share["typical"] < 0.28  # 0.20
    assert 0.40 < share["hard"] < 0.60  # 0.50


def test_hard_tier_reaches_past_the_published_upper_ends() -> None:
    plans = [camera.plan_camera(PARAMS, "hard", rng("hard", i)) for i in range(800)]
    assert max(max(abs(p.tilt_x_deg), abs(p.tilt_y_deg)) for p in plans) > 25.0
    assert max(p.noise_sigma for p in plans) > 13.0
    assert max(abs(p.inplane_deg) for p in plans) > 22.0
    assert min(p.fill for p in plans if p.far_framing) < 0.14  # SmartDoc's low end


def test_whole_turns_split_into_exif_and_baked_pixels() -> None:
    plans = [camera.plan_camera(PARAMS, "hard", rng("turn", i)) for i in range(800)]
    exif = sum(p.turn_deg > 0 and p.turn_exif for p in plans) / len(plans)
    baked = sum(p.turn_deg > 0 and not p.turn_exif for p in plans) / len(plans)
    assert abs(exif - 0.25) < 0.06 and abs(baked - 0.075) < 0.05  # 0.25, then 0.10 of the rest
    assert {p.turn_deg for p in plans} == {0, 90, 180, 270}
    assert all(
        p.turn_deg == 0
        for p in (camera.plan_camera(PARAMS, "clean", rng("t", i)) for i in range(100))
    )


# ------------------------------------------------------------------------------ geometry


def test_fill_is_met_and_the_page_stays_inside_the_frame(page) -> None:
    for fill in (0.2, 0.5, 0.8):
        plan = _plan(fill=fill)
        quad = camera.place_quad(page.size, (300, 400), plan)
        assert camera.polygon_area(quad) / (300 * 400) == pytest.approx(fill, rel=0.02)
        assert (
            quad.min() >= -1e-6
            and quad[:, 0].max() <= 300 + 1e-6
            and quad[:, 1].max() <= 400 + 1e-6
        )


def test_a_fill_too_large_to_fit_backs_off_instead_of_cropping(page) -> None:
    quad = camera.place_quad(
        page.size, (300, 400), _plan(fill=0.99, tilt_x_deg=20.0, inplane_deg=15.0)
    )
    assert quad.min() >= -1e-6 and quad[:, 0].max() <= 300 + 1e-6 and quad[:, 1].max() <= 400 + 1e-6
    assert camera.polygon_area(quad) / (300 * 400) < 0.99


def test_in_plane_rotation_is_the_top_edge_angle_and_tilt_makes_a_keystone(page) -> None:
    flat = camera.place_quad(page.size, (300, 400), _plan(inplane_deg=12.0))
    dx, dy = flat[1] - flat[0]
    assert math.degrees(math.atan2(dy, dx)) == pytest.approx(12.0, abs=0.3)
    straight = camera.place_quad(page.size, (300, 400), _plan())
    assert np.allclose(straight[0, 0], straight[3, 0], atol=0.5)  # left edge vertical
    tilted = camera.place_quad(page.size, (300, 400), _plan(tilt_x_deg=25.0))
    top, bottom = np.linalg.norm(tilted[1] - tilted[0]), np.linalg.norm(tilted[2] - tilted[3])
    assert abs(top - bottom) / max(top, bottom) > 0.08  # a keystone, not a rectangle
    assert tilted[0, 0] != pytest.approx(tilted[3, 0], abs=1.0)


@pytest.mark.parametrize("edge", ["left", "right", "top", "bottom"])
def test_a_crop_pushes_the_asked_share_of_the_page_past_one_edge(page, edge) -> None:
    plan = _plan(fill=0.5)
    quad = camera.place_quad(page.size, (300, 400), plan, crop=(edge, 0.1))
    box_w = quad[:, 0].max() - quad[:, 0].min()
    box_h = quad[:, 1].max() - quad[:, 1].min()
    out = {
        "left": -quad[:, 0].min() / box_w, "right": (quad[:, 0].max() - 300) / box_w,
        "top": -quad[:, 1].min() / box_h, "bottom": (quad[:, 1].max() - 400) / box_h,
    }  # fmt: skip
    assert out[edge] == pytest.approx(0.1, abs=0.01)
    with pytest.raises(ValueError, match="crop edge"):
        camera.place_quad(page.size, (300, 400), plan, crop=("middle", 0.1))


def test_warp_puts_the_page_in_the_quad_with_no_dark_fringe(page) -> None:
    plan = _plan(fill=0.55)
    quad, frame, mask = _scene(page, plan, bg=(255, 0, 0))
    area = float(mask.sum())
    assert area == pytest.approx(camera.polygon_area(quad), rel=0.03)
    arr = np.asarray(frame).astype(int)
    edge = (mask > 0.05) & (mask < 0.95)
    assert edge.sum() > 50
    # blend pixels between white paper and red desk never go darker than both of them
    assert arr[edge][:, 1].min() >= 0 and np.percentile(arr[edge].sum(axis=1), 5) > 255 * 0.9
    inside = mask > 0.99
    assert np.median(arr[inside]) > 200  # white paper
    assert (arr[mask == 0][:, 0] == 255).all() and (arr[mask == 0][:, 1] == 0).all()  # desk


# ---------------------------------------------------------------------------- photometrics


def _mean(img: np.ndarray, mask: np.ndarray) -> np.ndarray:
    return img[mask > 0.99].mean(axis=0)


def _photo(page, plan, seed="s"):
    quad, frame, mask = _scene(page, plan)
    out, applied = camera.apply_photometrics(frame, quad, mask, plan, seed)
    return quad, np.asarray(frame), np.asarray(out), mask, applied


def test_with_every_effect_off_the_photo_is_nearly_the_frame(page) -> None:
    _, before, after, mask, _ = _photo(page, _plan())
    assert np.abs(before.astype(int) - after.astype(int)).mean() < 2.0
    assert after.shape == before.shape


def test_exposure_scales_light_and_overexposure_clips_the_paper(page) -> None:
    tinted = Image.eval(page, lambda v: int(v * 0.94))  # grey-white paper, not pure 255
    _, _, base, mask, _ = _photo(tinted, _plan())
    _, _, dark, _, _ = _photo(tinted, _plan(exposure_ev=-1.5))
    _, _, bright, _, _ = _photo(tinted, _plan(exposure_ev=1.0))
    ratio = _mean(dark, mask).mean() / _mean(base, mask).mean()
    assert 0.5 < ratio < 0.7  # 2 ** -1.5 in linear light is 0.62 after the gamma
    assert (bright[mask > 0.99] >= 254).mean() > 0.8  # highlights clip
    assert (base[mask > 0.99] >= 254).mean() < 0.05


def test_white_balance_gains_move_red_and_blue_only(page) -> None:
    _, _, base, mask, _ = _photo(page, _plan(exposure_ev=-1.0))
    _, _, warm, _, _ = _photo(page, _plan(exposure_ev=-1.0, wb_r=1.15, wb_b=0.8))
    b, w = _mean(base, mask), _mean(warm, mask)
    assert w[0] > b[0] + 5 and w[2] < b[2] - 10
    assert abs(w[1] - b[1]) < 3


def test_lighting_gradient_drops_luminance_across_the_page(page) -> None:
    plan = _plan(light_gradient=0.5, light_angle_deg=0.0, fill=0.7)
    quad, _, after, mask, _ = _photo(page, plan)
    cols = np.where((mask > 0.99).any(axis=0))[0]
    left, right = cols[: len(cols) // 5], cols[-len(cols) // 5 :]
    lum = after.mean(axis=2)
    page_rows = (mask > 0.99).any(axis=1)
    near = lum[page_rows][:, left].mean()
    far = lum[page_rows][:, right].mean()
    assert near / far > 1.15  # a clear drop from one side to the other (0.5 in linear light)
    flat_quad, _, flat, fmask, _ = _photo(page, _plan(fill=0.7))
    assert (
        flat.mean(axis=2)[page_rows][:, left].mean() / flat.mean(axis=2)[page_rows][:, right].mean()
        < 1.05
    )


def test_cast_shadow_covers_the_asked_share_of_the_page_and_darkens_it(page) -> None:
    plan = _plan(shadow_darkening=0.45, shadow_penumbra=0.02, shadow_area=0.3, fill=0.7)
    quad, _, after, mask, applied = _photo(page, plan)
    assert applied["shadow_area_measured"] == pytest.approx(0.3, abs=0.07)
    _, _, clean, _, _ = _photo(page, _plan(fill=0.7))
    ratio = after.astype(float).mean(axis=2) / np.maximum(clean.astype(float).mean(axis=2), 1.0)
    on_page = mask > 0.99
    dark = ratio[on_page] < 0.8
    assert 0.15 < dark.mean() < 0.45
    assert ratio[on_page][dark].mean() == pytest.approx(0.55 ** (1 / 2.2), abs=0.08)  # linear light


def _sharpness(img: np.ndarray) -> float:
    grey = Image.fromarray(img).convert("L").filter(ImageFilter.FIND_EDGES)
    return float(np.asarray(grey, dtype=float).var())


def test_defocus_reduces_sharpness_in_proportion(page) -> None:
    sharp = _sharpness(_photo(page, _plan())[2])
    # sigma is quoted at a 1000-px page width; this page is a few hundred px wide
    soft = _sharpness(_photo(page, _plan(defocus_sigma=4.0))[2])
    softer = _sharpness(_photo(page, _plan(defocus_sigma=10.0))[2])
    assert sharp > soft * 1.15 and soft > softer * 1.15


def test_motion_blur_smears_along_its_angle_only(page) -> None:
    def directional(plan) -> tuple[float, float]:
        out = _photo(page, plan)[2].astype(float).mean(axis=2)
        return float(np.abs(np.diff(out, axis=1)).mean()), float(
            np.abs(np.diff(out, axis=0)).mean()
        )

    base_x, base_y = directional(_plan())
    horiz_x, horiz_y = directional(_plan(motion_len=0.03, motion_angle_deg=0.0))
    assert horiz_x < base_x * 0.85  # horizontal shake smooths horizontal gradients
    assert horiz_y > horiz_x * 1.1  # and leaves vertical ones sharper than horizontal ones
    applied = _photo(page, _plan(motion_len=0.03))[4]
    assert applied["motion_len_px"] > 0


def test_taps_follow_the_trajectory_length_and_angle() -> None:
    taps = camera.motion_taps(20.0, 0.0, rng("taps"))
    xs = [t[0] for t in taps]
    assert max(xs) - min(xs) >= 16 and len(taps) >= 3
    assert camera.motion_blur(np.zeros((4, 4, 3), np.uint8), 0.2, 0.0, rng("n")).sum() == 0


def test_sensor_noise_matches_the_asked_sigma_at_mid_grey() -> None:
    flat = np.full((400, 400, 3), 128, dtype=np.uint8)
    for sigma in (2.0, 5.0, 12.0):
        noisy = camera.sensor_noise(flat, sigma, 0.0, rng("noise", sigma))
        assert noisy.astype(float).std() == pytest.approx(sigma, rel=0.15)
    assert (camera.sensor_noise(flat, 0.0, 0.0, rng("z")) == flat).all()
    chroma = camera.sensor_noise(flat, 0.0, 3.0, rng("chroma"))
    assert chroma[:, :, 0].astype(float).std() > 2.0
    # noise is signal dependent: brighter areas carry more of it
    bright = camera.sensor_noise(np.full((400, 400, 3), 230, np.uint8), 5.0, 0.0, rng("b"))
    dark = camera.sensor_noise(np.full((400, 400, 3), 30, np.uint8), 5.0, 0.0, rng("d"))
    assert bright.astype(float).std() > dark.astype(float).std() * 1.4


def test_isp_denoises_and_sharpening_makes_halos() -> None:
    noisy = camera.sensor_noise(np.full((300, 300, 3), 128, np.uint8), 8.0, 0.0, rng("isp"))
    soft = camera.isp(noisy, 8.0, 0.0, 600.0)
    assert soft.astype(float).std() < noisy.astype(float).std() * 0.8
    edge = np.zeros((200, 200, 3), np.uint8) + 60
    edge[:, 100:] = 200
    plain = camera.isp(edge, 0.0, 0.0, 600.0).astype(int)
    sharp = camera.isp(edge, 0.0, 1.2, 600.0).astype(int)
    assert sharp[:, 100:110].max() > plain[:, 100:110].max() + 5  # overshoot on the bright side
    assert sharp[:, 90:100].min() < plain[:, 90:100].min() - 5  # undershoot on the dark side


def test_photometrics_are_deterministic_in_their_seed(page) -> None:
    plan = _plan("hard", noise_sigma=6.0, defocus_sigma=1.0, motion_len=0.01, isp_unsharp=0.5)
    a = _photo(page, plan, seed="same")[2]
    assert np.array_equal(a, _photo(page, plan, seed="same")[2])
    assert not np.array_equal(a, _photo(page, plan, seed="other")[2])
