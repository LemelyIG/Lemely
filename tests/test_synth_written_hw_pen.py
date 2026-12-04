"""Pen paths: ruled lines are straight, freehand lines wobble, and both ink the page."""

from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written.hw.pen import MM, freehand_path, pen_path, ruled_path
from scripts.synth_written.hw.persona import WriterPersona, make_persona

DPI = 100
PPP = DPI / 72


def _persona(pen: str = "black") -> WriterPersona:
    return dataclasses.replace(
        make_persona("t", 3),
        pen=pen,  # type: ignore[arg-type]
        primary_font="Kalam",
        secondary_font="Patrick Hand",
        neatness_sigma=0.7,
        pressure=0.75,
    )


def _canvas(w: int = 600, h: int = 400) -> Image.Image:
    return Image.new("RGB", (w, h), (255, 255, 255))


def _deviation(path: np.ndarray) -> np.ndarray:
    """Perpendicular distance of every point from the chord between the path's two ends."""
    chord = path[-1] - path[0]
    unit = chord / np.hypot(*chord)
    rel = path - path[0]
    return np.abs(rel[:, 0] * unit[1] - rel[:, 1] * unit[0])


def test_ruled_line_ends_are_jittered_within_point_three_millimetres():
    for seed in range(40):
        path = ruled_path([(100.0, 200.0), (400.0, 230.0)], seed)
        assert np.hypot(*(path[0] - (100.0, 200.0))) <= 0.3 * MM + 1e-9
        assert np.hypot(*(path[-1] - (400.0, 230.0))) <= 0.3 * MM + 1e-9


def test_ruled_line_is_straight_to_five_hundredths_of_a_millimetre():
    for seed in range(40):
        path = ruled_path([(100.0, 200.0), (400.0, 230.0)], seed)
        assert len(path) > 10
        assert _deviation(path).max() <= 0.05 * MM + 1e-9


def test_ruled_lines_differ_by_seed_and_repeat_for_one_seed():
    a = ruled_path([(10.0, 10.0), (200.0, 10.0)], 1)
    assert np.array_equal(a, ruled_path([(10.0, 10.0), (200.0, 10.0)], 1))
    assert not np.array_equal(a, ruled_path([(10.0, 10.0), (200.0, 10.0)], 2))


def test_ruled_polyline_keeps_each_segment_straight():
    path = ruled_path([(50.0, 50.0), (250.0, 50.0), (250.0, 200.0)], 5)
    assert np.hypot(*(path[0] - (50.0, 50.0))) <= 0.3 * MM + 1e-9
    assert np.hypot(*(path[-1] - (250.0, 200.0))) <= 0.3 * MM + 1e-9
    corner = int(np.argmin(np.hypot(path[:, 0] - 250.0, path[:, 1] - 50.0)))
    assert _deviation(path[: corner + 1]).max() <= 0.05 * MM + 0.3 * MM  # end-jitter slack only


def test_freehand_wobble_peaks_between_two_and_six_tenths_of_a_millimetre():
    peaks = []
    for seed in range(60):
        path = freehand_path([(100.0, 200.0), (400.0, 200.0)], seed)
        peak = _deviation(path).max() / MM
        assert 0.2 - 1e-6 <= peak <= 0.6 + 1e-6, (seed, peak)
        peaks.append(peak)
    assert max(peaks) - min(peaks) > 0.15  # the amplitude really varies between lines


def test_freehand_line_keeps_its_end_points():
    path = freehand_path([(100.0, 200.0), (400.0, 260.0)], 7)
    assert path[0] == pytest.approx((100.0, 200.0), abs=1e-6)
    assert path[-1] == pytest.approx((400.0, 260.0), abs=1e-6)


def test_freehand_through_several_points_passes_close_to_each():
    pts = [(50.0, 300.0), (150.0, 220.0), (250.0, 200.0), (350.0, 230.0)]
    path = freehand_path(pts, 3)
    for p in pts:
        assert np.hypot(path[:, 0] - p[0], path[:, 1] - p[1]).min() <= 0.7 * MM


def test_pen_path_inks_along_the_path_and_nowhere_else():
    canvas = _canvas()
    result = pen_path(canvas, DPI, [(60.0, 100.0), (380.0, 100.0)], _persona(), 1, ruled=True)
    arr = np.asarray(canvas, dtype=np.int32).sum(axis=2)
    inked = np.argwhere(arr < 3 * 255 - 30)
    assert len(inked) > 100
    ys = inked[:, 0] / PPP
    xs = inked[:, 1] / PPP
    assert ys.min() >= 100.0 - 2.0 and ys.max() <= 100.0 + 2.0
    assert xs.min() >= 60.0 - 3.0 and xs.max() <= 380.0 + 3.0
    x0, y0, x1, y1 = result.bbox_pt
    assert x0 <= xs.min() + 0.6 and x1 >= xs.max() - 0.6
    assert y0 <= ys.min() + 0.6 and y1 >= ys.max() - 0.6


def test_pen_path_is_deterministic_and_seed_sensitive():
    def draw(seed: int) -> bytes:
        canvas = _canvas()
        pen_path(canvas, DPI, [(40.0, 60.0), (300.0, 160.0)], _persona(), seed, ruled=False)
        return canvas.tobytes()

    assert draw(4) == draw(4)
    assert draw(4) != draw(5)


def test_pen_path_reports_the_centreline_it_drew():
    result = pen_path(_canvas(), DPI, [(60.0, 100.0), (380.0, 100.0)], _persona(), 2, ruled=True)
    path = np.asarray(result.points_pt)
    assert path.shape[1] == 2
    assert np.hypot(*(path[0] - (60.0, 100.0))) <= 0.3 * MM + 1e-9


def test_slower_strokes_are_wider():
    def width(speed: float) -> float:
        return pen_path(
            _canvas(), DPI, [(40.0, 60.0), (300.0, 60.0)], _persona(), 1, ruled=False, speed=speed
        ).width_mm

    assert width(0.5) > width(0.75) > width(1.0)


def test_slower_stroke_leaves_more_ink():
    def ink(speed: float) -> int:
        canvas = _canvas()
        pen_path(
            canvas, DPI, [(40.0, 60.0), (300.0, 60.0)], _persona(), 1, ruled=False, speed=speed
        )
        return int((np.asarray(canvas, dtype=np.int32).sum(axis=2) < 3 * 200).sum())

    assert ink(0.5) > ink(1.0)


def test_ruled_and_freehand_paths_ink_differently():
    ruled, free = _canvas(), _canvas()
    pen_path(ruled, DPI, [(40.0, 60.0), (300.0, 120.0)], _persona(), 1, ruled=True)
    pen_path(free, DPI, [(40.0, 60.0), (300.0, 120.0)], _persona(), 1, ruled=False)
    assert ruled.tobytes() != free.tobytes()


def test_path_off_the_page_is_flagged_clipped_not_dropped():
    result = pen_path(_canvas(), DPI, [(-50.0, 60.0), (100.0, 60.0)], _persona(), 1, ruled=True)
    assert result.clipped
    assert len(result.points_pt) > 2


def test_a_single_point_is_refused():
    with pytest.raises(ValueError, match="two points"):
        pen_path(_canvas(), DPI, [(10.0, 10.0)], _persona(), 1, ruled=True)
    assert math.isclose(MM, 72 / 25.4)
