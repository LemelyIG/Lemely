"""The run checker grades photographs against the published ranges, not params.toml alone."""

from __future__ import annotations

import copy
import io
import json
from typing import Any

import pytest
from PIL import Image

from scripts.synthcap import build, check_ranges
from scripts.synthcap.params import Params

PARAMS = Params.load()
GOOD_QUAD = [[100.0, 100.0], [900.0, 100.0], [900.0, 1100.0], [100.0, 1100.0]]  # upright page


def _jpeg(size: tuple[int, int], quality: int, subsampling: int = 2) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 200, 200)).save(
        buf, format="JPEG", quality=quality, subsampling=subsampling
    )
    return buf.getvalue()


def _truth(tier: str = "typical", channel: str = "native", **camera: Any) -> dict[str, Any]:
    cam = {
        "inplane_deg": 1.0, "tilt_x_deg": 2.0, "tilt_y_deg": -3.0, "noise_sigma": 3.0,
        "shadow_area": 0.0, "far_framing": False,
    }  # fmt: skip
    cam.update(camera)
    return {
        "plan": {
            "tier": tier,
            "channel": {"name": channel, "frame_wh": [1000, 1200]},
            "camera": cam,
            "scene": {"spread": False},
        },
        "scene": {"page_quad": GOOD_QUAD, "page_visible_share": 1.0},
    }


NATIVE = _jpeg((3600, 2700), 92)


def test_the_shipped_params_stay_inside_the_published_ranges() -> None:
    assert check_ranges.params_problems(PARAMS) == []


@pytest.mark.parametrize(
    ("name", "tier", "widened"),
    [
        ("camera.inplane_deg", "typical", [0.0, 20.0]),
        ("camera.noise_sigma", "hard", [5.0, 30.0]),
        ("camera.shadow_area", "typical", [0.05, 0.9]),
        ("scene.page_fill_far", "hard", [0.01, 0.539]),
        ("camera.tilt_deg", "clean", [0.0, 9.0]),
    ],
)
def test_a_parameter_range_wider_than_the_literature_is_reported(name, tier, widened) -> None:
    raw = copy.deepcopy(PARAMS.raw)
    node = raw
    for part in name.split("."):
        node = node[part]
    node[tier] = widened
    problems = check_ranges.params_problems(Params(raw))
    assert any(name in p and tier in p for p in problems), problems


def test_a_photo_inside_every_range_has_no_problems() -> None:
    assert check_ranges.photo_problems(NATIVE, _truth()) == []


@pytest.mark.parametrize(
    ("jpeg", "truth", "needle"),
    [
        (_jpeg((2000, 1500), 92), _truth(), "native long edge"),
        (_jpeg((3600, 2700), 50), _truth(), "native jpeg q"),
        (NATIVE, _truth(inplane_deg=12.0), "in-plane"),
        (NATIVE, _truth(tilt_x_deg=16.0), "tilt"),
        (NATIVE, _truth(noise_sigma=9.0), "noise sigma"),
        (NATIVE, _truth(shadow_area=0.6), "shadow area"),
        (NATIVE, _truth(far_framing=True), "far fill"),  # 0.83 is close framing, not far
        (_jpeg((1600, 1200), 95), _truth(channel="messaging"), "messaging jpeg q"),
        (_jpeg((800, 600), 92), _truth(channel="inapp"), "in-app size"),
        (_jpeg((640, 480), 80), _truth(channel="inapp"), "in-app jpeg q"),
        (_jpeg((2500, 3300), 37, subsampling=0), _truth(channel="flatbed"), "4:2:0"),
        (_jpeg((2500, 3300), 99, subsampling=2), _truth(channel="flatbed"), "flatbed jpeg q"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_each_published_range_catches_a_planted_violation(jpeg, truth, needle) -> None:
    problems = check_ranges.photo_problems(jpeg, truth)
    assert any(needle in p for p in problems), problems


def test_a_tilted_page_edge_is_measured_from_the_quad_not_taken_from_the_plan() -> None:
    truth = _truth()
    truth["scene"]["page_quad"] = [[100, 100], [900, 500], [700, 1100], [60, 900]]  # ~26.6 deg
    m = check_ranges.measure(NATIVE, truth)
    assert 26 < m["edge_angle"] < 27 and 0.4 < m["fill"] < 0.6
    truth["scene"]["page_quad"] = [[100, 100], [900, 900], [800, 1100], [60, 900]]  # ~45 deg
    assert check_ranges.measure(NATIVE, truth)["edge_angle"] == pytest.approx(45.0)
    truth["scene"]["page_visible_share"] = 0.8  # cropped: no fill or angle is claimed
    assert "fill" not in check_ranges.measure(NATIVE, truth)


def test_a_run_directory_is_checked_photo_by_photo_and_the_cli_exits_one_on_a_violation(
    tmp_path, capsys
) -> None:
    (tmp_path / "g1").mkdir()
    (tmp_path / "g1" / "01.jpg").write_bytes(NATIVE)
    (tmp_path / "g1" / "01.truth.json").write_text(json.dumps(_truth()))
    assert build.main(["check", str(tmp_path)]) == 0
    capsys.readouterr()
    (tmp_path / "g1" / "02.jpg").write_bytes(_jpeg((2000, 1500), 92))
    (tmp_path / "g1" / "02.truth.json").write_text(json.dumps(_truth()))
    (tmp_path / "g1" / "03.jpg").write_bytes(NATIVE)  # a photo with no sidecar
    assert build.main(["check", str(tmp_path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert set(report["problems"]) == {"g1/02.jpg", "g1/03.jpg"}
    assert report["photos"] == 2 and report["channels"] == {"native": 2}


def test_the_hard_tier_may_pass_the_published_edge_angle_but_typical_may_not() -> None:
    steep = [[100, 100], [900, 700], [800, 1100], [60, 900]]  # about 36.9 degrees
    for tier, flagged in (("hard", False), ("typical", True)):
        truth = _truth(tier=tier, inplane_deg=0.5, noise_sigma=6.0 if tier == "hard" else 3.0)
        truth["scene"]["page_quad"] = steep
        found = [p for p in check_ranges.photo_problems(NATIVE, truth) if "edge angle" in p]
        assert bool(found) is flagged, (tier, found)


def test_the_report_lists_what_was_observed_per_tier_and_channel(tmp_path) -> None:
    (tmp_path / "g").mkdir()
    for n in (1, 2, 3):
        (tmp_path / "g" / f"0{n}.jpg").write_bytes(NATIVE)
        (tmp_path / "g" / f"0{n}.truth.json").write_text(json.dumps(_truth()))
    observed = check_ranges.check_run(tmp_path)["observed"]
    assert observed["native.long_edge"] == {"n": 3, "min": 3600, "median": 3600, "max": 3600}
    assert observed["native.jpeg_q"]["median"] == 92
    assert observed["typical.fill_close"]["n"] == 3 and "typical.edge_angle_deg" in observed
