"""Scene: each element is present when sampled, absent at p = 0, and within its bounds."""

from __future__ import annotations

import numpy as np
import pymupdf
import pytest
from PIL import Image

from scripts.synthcap import camera, scene
from scripts.synthcap.common import TIERS, canonical_json, rng
from scripts.synthcap.params import Params
from tests.missing_pages_synth import make_pdf

PARAMS = Params.load()
FRAME = (330, 440)


@pytest.fixture(scope="module")
def pages() -> list[Image.Image]:
    doc = pymupdf.open(stream=make_pdf("0625/22/M/J/25", variant=1, pages=4), filetype="pdf")
    out = []
    for i in range(4):
        pix = doc[i].get_pixmap(dpi=50, alpha=False)
        out.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    doc.close()
    return out


def _plain(**pins) -> scene.ScenePlan:
    base = scene.plan_scene(PARAMS, "clean", rng("scene-test"))
    zero = {
        "paper_tint": 252, "show_through": 0.0, "curl": 0.0, "fold": False, "spine": False,
        "spine_share": 0.0, "spread": False, "finger": False, "finger_area": 0.0,
        "crop_edge": "", "crop_cut": 0.0, "background": "dark_plain", "finger_footer": False,
    }  # fmt: skip
    return base.pinned(**{**zero, **pins})


def _cam(**pins) -> camera.CameraPlan:
    base = camera.plan_camera(PARAMS, "clean", rng("scene-cam"))
    zero = {
        "tilt_x_deg": 0.0,
        "tilt_y_deg": 0.0,
        "inplane_deg": 0.0,
        "fill": 0.6,
        "far_framing": False,
    }
    return base.pinned(**{**zero, **pins})


def _compose(pages, plan, cam=None, frame=FRAME):
    return scene.compose_scene(
        pages[2], plan, cam or _cam(), frame, "t", reverse=pages[3], facing=pages[1]
    )


# ------------------------------------------------------------------------------- plans


def test_plans_are_deterministic_and_pinnable() -> None:
    a = scene.plan_scene(PARAMS, "typical", rng("sp", 1))
    assert a == scene.plan_scene(PARAMS, "typical", rng("sp", 1))
    assert a != scene.plan_scene(PARAMS, "typical", rng("sp", 2))
    assert a.pinned(curl=0.02).curl == 0.02
    with pytest.raises(KeyError, match="unknown ScenePlan"):
        a.pinned(nope=1)
    assert canonical_json(a.record())


def test_clean_scenes_carry_none_of_the_nuisances() -> None:
    for i in range(300):
        p = scene.plan_scene(PARAMS, "clean", rng("clean", i))
        assert not (p.finger or p.spine or p.spread or p.fold or p.crop_edge)
        assert p.curl == 0.0 and p.background == "dark_plain"
        assert 245 <= p.paper_tint <= 252


@pytest.mark.parametrize(("tier", "name", "attr"), [
    ("typical", "scene.finger_p", "finger"),
    ("hard", "scene.finger_p", "finger"),
    ("typical", "scene.spine_p", "spine"),
    ("hard", "scene.spread_p", "spread"),
    ("typical", "scene.crop_p", "crop_edge"),
    ("hard", "scene.crop_p", "crop_edge"),
    ("hard", "scene.fold_p", "fold"),
])  # fmt: skip
def test_each_element_appears_at_its_tier_probability(tier, name, attr) -> None:
    plans = [scene.plan_scene(PARAMS, tier, rng("share", tier, name, i)) for i in range(1500)]
    share = sum(bool(getattr(p, attr)) for p in plans) / len(plans)
    expected = PARAMS.tier_range(name, tier)[0]
    if attr == "spine":
        expected *= 1.0 - PARAMS.tier_range("scene.spread_p", tier)[0]  # a spread has its own spine
    assert abs(share - expected) < 0.04, (tier, name, share, expected)


def test_typical_has_no_spreads_and_hard_may_have_footer_fingers() -> None:
    typical = [scene.plan_scene(PARAMS, "typical", rng("ty", i)) for i in range(800)]
    assert not any(p.spread for p in typical)
    hard = [scene.plan_scene(PARAMS, "hard", rng("hd", i)) for i in range(800)]
    assert any(p.finger_footer and p.finger_edge == "bottom" for p in hard)
    assert not any(p.finger_footer for p in typical)
    sizes = [p.finger_area for p in hard if p.finger]
    lo, hi = PARAMS.tier_range("scene.finger_area", "hard")
    assert sizes and all(lo <= s <= hi for s in sizes)
    curls = [p.curl for p in hard]
    assert max(curls) > 0.03 and min(curls) >= 0.015


# ------------------------------------------------------------------------------- the desk


@pytest.mark.parametrize("kind", ["dark_plain", "wood", "cloth", "notebook", "grey_desk",
                                  "white_desk", "cream_desk", "patterned_cloth"])  # fmt: skip
def test_every_desk_kind_renders_at_the_asked_size_and_is_seeded(kind) -> None:
    a = scene.make_background(kind, (300, 400), 5)
    assert a.size == (300, 400) and a.mode == "RGB"
    assert np.array_equal(np.asarray(a), np.asarray(scene.make_background(kind, (300, 400), 5)))
    assert not np.array_equal(np.asarray(a), np.asarray(scene.make_background(kind, (300, 400), 6)))


def test_white_and_cream_desks_are_low_contrast_against_paper_and_dark_ones_are_not() -> None:
    def lum(kind: str) -> float:
        return float(np.asarray(scene.make_background(kind, (200, 260), 1).convert("L")).mean())

    assert lum("white_desk") > 225 and lum("cream_desk") > 220
    assert lum("dark_plain") < 80 and lum("wood") < 140
    assert (
        len(
            {round(lum(k)) for k in ("dark_plain", "wood", "cloth", "grey_desk", "patterned_cloth")}
        )
        >= 4
    )
    with pytest.raises(ValueError, match="unknown background"):
        scene.make_background("lava", (10, 10), 1)


# ------------------------------------------------------------------------------- the page


def test_paper_tint_sets_the_white_level_and_grain_is_small(pages) -> None:
    prep = scene.prepare_page(pages[2], _plain(paper_tint=236), rng("tint"))
    arr = np.asarray(prep.image.convert("L"), dtype=float)
    assert np.percentile(arr, 90) == pytest.approx(236, abs=3)
    assert prep.page_box == (0, 0, *pages[2].size)
    assert prep.image.size == pages[2].size


def test_show_through_darkens_where_the_mirrored_reverse_has_ink(pages) -> None:
    page = Image.new("RGB", (200, 280), (255, 255, 255))
    reverse = Image.new("RGB", (200, 280), (255, 255, 255))
    reverse.paste((0, 0, 0), (10, 100, 70, 160))  # ink at the left of the reverse
    on = scene.prepare_page(page, _plain(show_through=0.10), rng("st"), reverse=reverse)
    off = scene.prepare_page(page, _plain(show_through=0.0), rng("st"), reverse=reverse)
    mirrored = np.asarray(on.image.convert("L"), float)[100:160, 130:190].mean()  # right side
    elsewhere = np.asarray(on.image.convert("L"), float)[100:160, 10:70].mean()
    assert elsewhere - mirrored == pytest.approx(0.10 * 252, abs=4)
    assert np.asarray(off.image.convert("L"), float)[100:160, 130:190].mean() == pytest.approx(
        elsewhere, abs=2
    )
    assert on.applied["show_through"] == 0.10 and "show_through" not in off.applied


def test_curl_displaces_content_near_the_spine_by_at_most_the_asked_share(pages) -> None:
    arr = np.asarray(pages[2])
    flat, zero = scene.curl_page(arr, 0.0, "right")
    assert zero == 0.0 and flat is arr
    out, disp = scene.curl_page(arr, 0.03, "right")
    assert disp == pytest.approx(0.03 * arr.shape[1], rel=0.01)
    far = slice(
        0, int(0.5 * arr.shape[1])
    )  # far from the spine: untouched (shading is spine-side only)
    assert np.array_equal(out[:, far], arr[:, far])
    assert np.abs(out[:, -20:].astype(int) - arr[:, -20:].astype(int)).mean() > 2
    left, d2 = scene.curl_page(arr, 0.03, "left")
    assert np.array_equal(left[:, -int(0.5 * arr.shape[1]) :], arr[:, -int(0.5 * arr.shape[1]) :])
    assert d2 == pytest.approx(disp)


def test_fold_line_darkens_a_thin_band_and_leaves_the_rest(pages) -> None:
    arr = np.full((200, 300, 3), 240, np.uint8)
    out = scene.fold_line(arr, "vertical", 0.5)
    changed = np.where(np.abs(out.astype(int) - arr.astype(int)).max(axis=(0, 2)) > 0)[0]
    assert changed.size and changed.min() > 100 and changed.max() < 200
    assert out[:, 150].mean() < 240 * 0.9
    horizontal = scene.fold_line(arr, "horizontal", 0.25)
    assert horizontal[50].mean() < 240 * 0.9 and horizontal[150].mean() == pytest.approx(240, abs=1)


def test_a_spine_adds_the_facing_pages_edge_and_a_spread_is_a_landscape_pair(pages) -> None:
    w, h = pages[2].size
    one = scene.prepare_page(pages[2], _plain(spine=True, spine_share=0.06, spine_side="left"),
                             rng("sp"), facing=pages[1])  # fmt: skip
    assert one.image.width > w and one.image.height == h
    assert one.page_box[0] == one.image.width - w and one.page_box[2] == one.image.width
    right = scene.prepare_page(
        pages[2], _plain(spine=True, spine_share=0.06, spine_side="right"), rng("sp")
    )
    assert right.page_box[0] == 0 and right.page_box[2] == w and right.image.width > w
    spread = scene.prepare_page(
        pages[2], _plain(spread=True, spine_side="left"), rng("sp"), facing=pages[1]
    )
    assert spread.image.width == 2 * w and spread.page_box == (w, 0, 2 * w, h)
    assert 1.2 < spread.image.width / spread.image.height < 1.62  # passes locate_page's aspect test
    assert spread.applied["spread"] and not one.applied["spread"]


# ------------------------------------------------------------------------------- fingers


@pytest.mark.parametrize("edge", scene.EDGES)
def test_a_finger_presses_from_the_asked_edge_with_about_the_asked_area(pages, edge) -> None:
    plan = _plain(finger=True, finger_area=0.04, finger_edge=edge)
    cam = _cam(fill=0.55)
    res = _compose(pages, plan, cam)
    assert res.truth["finger_area_measured"] == pytest.approx(0.04, rel=0.35)
    bare = _compose(pages, _plain(), cam)
    diff = np.abs(np.asarray(res.frame, int) - np.asarray(bare.frame, int)).sum(axis=2) > 40
    ys, xs = np.where(diff)
    assert ys.size > 100
    quad = res.page_quad
    centre = quad.mean(axis=0)
    pull = {"left": centre[0] - xs.mean(), "right": xs.mean() - centre[0],
            "top": centre[1] - ys.mean(), "bottom": ys.mean() - centre[1]}[edge]  # fmt: skip
    assert pull > 0  # the thumb's centroid lies on that side of the page


def test_no_finger_means_no_change_and_a_footer_finger_hides_the_footer(pages) -> None:
    res = _compose(pages, _plain())
    assert res.truth["finger_area_measured"] == 0.0 and res.truth["footer_visible_share"] > 0.97
    covered = _compose(
        pages, _plain(finger=True, finger_area=0.06, finger_edge="bottom", finger_footer=True)
    )
    assert covered.truth["footer_visible_share"] < 0.8
    assert covered.truth["footer_visible_share"] < res.truth["footer_visible_share"] - 0.2


# ------------------------------------------------------------------------------ composing


def test_a_clean_scene_is_readable_with_the_page_inside_the_frame(pages) -> None:
    res = _compose(pages, _plain())
    assert res.truth["unreadable"] is False and res.truth["unreadable_reasons"] == []
    assert res.truth["page_visible_share"] > 0.99
    q = res.page_quad
    assert q.min() >= -1 and q[:, 0].max() <= FRAME[0] + 1 and q[:, 1].max() <= FRAME[1] + 1
    assert res.frame.size == FRAME and res.mask.shape == (FRAME[1], FRAME[0])
    assert canonical_json(res.truth)  # JSON round trip works


@pytest.mark.parametrize("edge", scene.EDGES)
def test_a_cropped_photo_is_unreadable_and_says_how_much_is_missing(pages, edge) -> None:
    res = _compose(pages, _plain(crop_edge=edge, crop_cut=0.08))
    assert "cropped" in res.truth["unreadable_reasons"] and res.truth["unreadable"]
    assert 0.85 < res.truth["page_visible_share"] < 0.97
    if edge == "bottom":
        assert res.truth["footer_visible_share"] < 0.7  # the code is the part that goes first


def test_a_spread_is_unreadable_by_definition(pages) -> None:
    res = _compose(pages, _plain(spread=True), _cam(fill=0.5))
    assert res.truth["unreadable_reasons"] == ["spread"]
    box = res.truth["page_quad"]
    prep = res.truth["prepared_quad"]
    # the page itself is the right half of what is in the frame
    assert camera.polygon_area(np.array(box)) == pytest.approx(
        camera.polygon_area(np.array(prep)) / 2, rel=0.05
    )


def test_the_spine_strip_makes_the_prepared_quad_larger_than_the_page_quad(pages) -> None:
    res = _compose(pages, _plain(spine=True, spine_share=0.07, spine_side="left"))
    assert camera.polygon_area(res.prepared_quad) > camera.polygon_area(res.page_quad) * 1.03
    assert res.truth["unreadable"] is False


def test_composition_is_deterministic_and_every_tier_composes(pages) -> None:
    plan = scene.plan_scene(PARAMS, "hard", rng("d", 3))
    cam = camera.plan_camera(PARAMS, "hard", rng("d", 4))
    a = scene.compose_scene(pages[2], plan, cam, FRAME, "x", reverse=pages[3], facing=pages[1])
    b = scene.compose_scene(pages[2], plan, cam, FRAME, "x", reverse=pages[3], facing=pages[1])
    assert a.frame.tobytes() == b.frame.tobytes() and a.truth == b.truth
    for tier in TIERS:
        for i in range(12):
            res = scene.compose_scene(
                pages[2], scene.plan_scene(PARAMS, tier, rng("all", tier, i)),
                camera.plan_camera(PARAMS, tier, rng("allc", tier, i)), FRAME, (tier, i),
                reverse=pages[3], facing=pages[1],
            )  # fmt: skip
            assert res.frame.size == FRAME and 0.0 <= res.truth["page_visible_share"] <= 1.0001
            assert res.truth["unreadable"] == bool(res.truth["unreadable_reasons"])
