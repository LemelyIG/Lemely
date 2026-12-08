"""SmartDoc ground-truth measurement: geometry of one quadrilateral and the summary."""

from __future__ import annotations

import gzip
import math

import numpy as np
import pytest

from scripts.synthcap import measure_smartdoc as m
from scripts.synthcap.params import Params


def _quad(cx: float, cy: float, w: float, h: float, angle_deg: float = 0.0) -> np.ndarray:
    a = math.radians(angle_deg)
    rot = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    base = np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])
    return base @ rot.T + np.array([cx, cy])


def test_area_of_a_rectangle_is_width_times_height() -> None:
    assert m.polygon_area(_quad(500, 500, 300, 400)) == pytest.approx(120_000)
    assert m.polygon_area(_quad(500, 500, 300, 400, 30)) == pytest.approx(120_000)


@pytest.mark.parametrize("angle", [0.0, 3.0, -7.5, 20.0, 44.0, -44.0])
def test_inplane_angle_is_recovered_and_wrapped_to_the_nearest_axis(angle) -> None:
    assert m.inplane_angle_deg(_quad(960, 540, 500, 700, angle)) == pytest.approx(angle, abs=1e-6)
    # a page lying on its side reads as the same small angle, not 90 + angle
    side = _quad(960, 540, 700, 500, angle)
    assert m.inplane_angle_deg(side) == pytest.approx(angle, abs=1e-6)


def test_fill_measures_follow_the_quad() -> None:
    full = m.frame_metrics(_quad(960, 540, 763, 1080))  # an A4 page as tall as the frame
    assert full["lin_fill"] == pytest.approx(1.0)
    assert full["fill_area"] == pytest.approx(763 * 1080 / (1920 * 1080), rel=1e-6)
    assert full["fill_34"] == pytest.approx(0.943, abs=1e-3)  # fills a 3:4 frame's long side
    half = m.frame_metrics(_quad(960, 540, 381.5, 540))
    assert half["lin_fill"] == pytest.approx(0.5)
    assert half["fill_34"] == pytest.approx(0.943 / 4, abs=1e-3)
    assert full["inside"]
    assert not m.frame_metrics(_quad(100, 100, 700, 700))["inside"]


def _row(quad: np.ndarray, bg: str = "background01", model: str = "letter001") -> dict[str, str]:
    (tl, tr, br, bl) = quad
    return {
        "bg_name": bg,
        "model_name": model,
        "tl_x": str(tl[0]), "tl_y": str(tl[1]),
        "tr_x": str(tr[0]), "tr_y": str(tr[1]),
        "br_x": str(br[0]), "br_y": str(br[1]),
        "bl_x": str(bl[0]), "bl_y": str(bl[1]),
    }  # fmt: skip


def test_measure_summarises_only_frames_fully_inside_and_counts_the_rest() -> None:
    rows = [_row(_quad(960, 540, 300 + 10 * i, 424 + 14 * i, angle_deg=i % 7)) for i in range(40)]
    rows.append(_row(_quad(50, 50, 800, 1000), model="tax002"))  # partly outside
    out = m.measure(rows)
    assert out["frames"] == 41 and out["frames_inside"] == 40
    assert out["share_partly_outside"] == pytest.approx(1 / 41)
    assert out["videos"] == 2
    assert out["fill_34"]["n"] == 40
    assert out["fill_34"]["min"] < out["fill_34"]["p50"] < out["fill_34"]["max"]
    assert out["inplane_abs"]["max"] == pytest.approx(6.0, abs=1e-6)
    with pytest.raises(ValueError, match="inside"):
        m.measure([_row(_quad(50, 50, 800, 1000))])


def test_a_gzipped_csv_loads(tmp_path) -> None:
    header = "bg_name,model_name,tl_x,tl_y,tr_x,tr_y,br_x,br_y,bl_x,bl_y"
    text = header + "\nbackground01,l1,1,2,3,4,5,6,7,8\n"
    path = tmp_path / "metadata.csv.gz"
    path.write_bytes(gzip.compress(text.encode()))
    assert m.load(path)[0]["bl_y"] == "8"


def test_params_carry_the_measured_ranges_with_their_source() -> None:
    params = Params.load()
    far = params.param("scene.page_fill_far")
    assert far.source == "SD15" and far.conf == "M"
    assert params.tier_range("scene.page_fill_far", "hard") == (0.096, 0.539)
    tilt = params.param("camera.inplane_deg")
    assert (
        tilt.source.startswith("SD15")
        and params.tier_range("camera.inplane_deg", "hard")[1] == 25.4
    )
    assert params.tier_range("scene.page_fill", "typical") == (0.45, 0.88)  # close framing: still G
    assert params.param("scene.page_fill").conf == "G"
