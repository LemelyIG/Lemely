"""Curves and tangents on printed axes: correct variants and named errors.

Measured from the centrelines the renderer reports having drawn, never from pixels.
"""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written import curves, graphs
from scripts.synth_written.diagrams import Ctx
from scripts.synth_written.hw.persona import make_persona

DPI = 100
SEEDS = range(20)
BBOX = (100.0, 100.0, 360.0, 295.0)
GRID = {
    "pitch_x": 6.5,
    "pitch_y": 6.5,
    "columns": 40,
    "rows": 30,
    "x_axis": {"a": 6.5, "b": 100.0},  # one data unit per small square
    "y_axis": {"a": -6.5, "b": 295.0},
}


def _f(x: float) -> float:
    return 0.02 * x * x + 1.0


def _df(x: float) -> float:
    return 0.04 * x


def _ctx(seed: int) -> Ctx:
    persona = dataclasses.replace(
        make_persona("t", 3),
        pen="black",
        primary_font="Kalam",
        secondary_font="Patrick Hand",
        neatness_sigma=0.7,
        pressure=0.75,
    )
    return Ctx(Image.new("RGB", (500, 500), (255, 255, 255)), DPI, persona, seed)


def _gm() -> graphs.GridMap:
    return graphs.from_axes(BBOX, GRID)


def test_a_smooth_curve_stays_within_half_a_square_of_the_true_curve():
    for seed in SEEDS:
        drawn = curves.draw_curve(_ctx(seed), _gm(), _f, 2.0, 30.0, variant="smooth")
        assert drawn.measures["max_deviation_squares"] <= 0.5, seed
        (shape,) = drawn.shapes
        assert shape.kind == "curve"
        gm = _gm()
        start, end = gm.to_page(2.0, _f(2.0)), gm.to_page(30.0, _f(30.0))
        assert (
            abs(shape.points[0][0] - start[0]) <= 1.5 * 6.5
            and abs(shape.points[-1][0] - end[0]) <= 1.5 * 6.5
        )


def test_a_sagging_curve_misses_the_true_curve_by_at_least_one_square():
    for seed in SEEDS:
        drawn = curves.draw_curve(_ctx(seed), _gm(), _f, 2.0, 30.0, variant="sag")
        assert 1.0 <= drawn.measures["max_deviation_squares"] <= 3.5, seed


def test_a_curve_that_leaves_the_grid_is_refused():
    with pytest.raises(ValueError, match="grid"):
        curves.draw_curve(_ctx(1), _gm(), lambda x: 5.0 * x, 2.0, 30.0, variant="smooth")
    with pytest.raises(ValueError, match="grid"):
        curves.draw_curve(_ctx(1), _gm(), lambda x: 0.1 * x, 2.0, 45.0, variant="smooth")


def test_a_curve_is_freehand_so_its_pen_width_follows_the_drawing_speed():
    widths = {
        round(
            curves.draw_curve(_ctx(seed), _gm(), _f, 2.0, 30.0, variant="smooth")
            .shapes[0]
            .width_mm,
            3,
        )
        for seed in SEEDS
    }
    assert len(widths) > 1 and max(widths) > 0.36  # a ruled line is always 0.35 mm


def test_a_tangent_touches_the_curve_at_x_with_the_curve_gradient():
    for seed in SEEDS:
        drawn = curves.draw_tangent(_ctx(seed), _gm(), _f, _df, 20.0, variant="correct")
        assert drawn.measures["touch_offset_squares"] <= 0.4, seed
        assert drawn.measures["gradient_error"] <= 0.08, seed
        assert drawn.measures["gradient"] == pytest.approx(_df(20.0), rel=0.08)
        assert [shape.kind for shape in drawn.shapes] == ["tangent"]


def test_a_tangent_error_can_have_the_wrong_gradient():
    for seed in SEEDS:
        drawn = curves.draw_tangent(_ctx(seed), _gm(), _f, _df, 20.0, variant="slope")
        assert drawn.measures["gradient_error"] >= 0.3, seed
        assert drawn.measures["touch_offset_squares"] <= 0.4


def test_a_tangent_error_can_miss_the_point_of_contact():
    for seed in SEEDS:
        drawn = curves.draw_tangent(_ctx(seed), _gm(), _f, _df, 20.0, variant="offset")
        assert drawn.measures["touch_offset_squares"] >= 1.5, seed
        assert drawn.measures["gradient_error"] <= 0.08


def test_a_tangent_needs_a_nonzero_gradient_and_a_variant_it_knows():
    with pytest.raises(ValueError, match="gradient"):
        curves.draw_tangent(_ctx(1), _gm(), _f, lambda x: 0.0, 20.0, variant="correct")
    with pytest.raises(ValueError, match="variant"):
        curves.draw_tangent(_ctx(1), _gm(), _f, _df, 20.0, variant="wavy")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="variant"):
        curves.draw_curve(_ctx(1), _gm(), _f, 2.0, 30.0, variant="wavy")  # type: ignore[arg-type]


def test_curves_are_deterministic_and_leave_ink():
    def run(seed: int) -> bytes:
        ctx = _ctx(seed)
        curves.draw_curve(ctx, _gm(), _f, 2.0, 30.0, variant="smooth")
        curves.draw_tangent(ctx, _gm(), _f, _df, 20.0, variant="correct")
        return ctx.canvas.tobytes()

    assert run(2) == run(2)
    assert run(2) != run(3)
    assert (np.asarray(Image.frombytes("RGB", (500, 500), run(2))) < 200).any()


# ------------------------------------------------- curve against line judgement (cert gap G3)

CROSS_X = [2.0, 8.0, 14.0, 20.0, 26.0]


def _crosses(seed: int):
    return graphs.plot_crosses(
        _ctx(seed), _gm(), CROSS_X, [_f(x) for x in CROSS_X], variant="correct"
    )


def test_a_smooth_curve_lies_within_a_square_of_the_crosses_and_is_thin_and_continuous():
    for seed in range(8):
        plots = _crosses(seed)
        drawn = curves.draw_curve(
            _ctx(seed), _gm(), _f, 2.0, 26.0, variant="smooth", crosses=plots.shapes
        )
        m = drawn.measures
        assert m["max_residual_squares"] <= 1.0, seed
        assert m["rms_residual_squares"] <= m["max_residual_squares"]
        assert m["max_gap_mm"] == 0.0
        assert m["width_mm"] <= 0.8
        assert m["curvature_squares"] >= 2.0  # it is a curve, not a line


def test_a_straight_line_on_the_same_crosses_is_not_curved_and_misses_them():
    for seed in range(8):
        plots = _crosses(seed)
        line = graphs.draw_fit_line(
            _ctx(seed), _gm(), CROSS_X, [_f(x) for x in CROSS_X], variant="correct",
            crosses=plots.shapes,
        )  # fmt: skip
        assert line.measures["curvature_squares"] <= 0.3, seed
        assert line.measures["max_residual_squares"] >= 1.5, seed


def test_a_curve_measures_no_residual_without_the_crosses():
    drawn = curves.draw_curve(_ctx(1), _gm(), _f, 2.0, 26.0, variant="smooth")
    assert "max_residual_squares" not in drawn.measures
    assert set(drawn.measures) == {"max_deviation_squares", "width_mm"}


def test_a_thick_curve_is_drawn_over_and_is_wider_than_a_thin_one_but_as_true():
    for seed in range(6):
        plots = _crosses(seed)
        thick = curves.draw_curve(
            _ctx(seed), _gm(), _f, 2.0, 26.0, variant="thick", crosses=plots.shapes
        )
        thin = curves.draw_curve(
            _ctx(seed), _gm(), _f, 2.0, 26.0, variant="smooth", crosses=plots.shapes
        )
        assert len(thick.shapes) == 3 and len(thin.shapes) == 1
        assert thick.measures["width_mm"] >= 1.25 and thin.measures["width_mm"] <= 0.8
        assert thick.measures["max_deviation_squares"] <= 0.5


def test_a_sagging_curve_leaves_the_true_curve_between_crosses():
    seen = 0
    for seed in range(12):
        plots = _crosses(seed)
        try:
            sag = curves.draw_curve(
                _ctx(seed), _gm(), _f, 2.0, 26.0, variant="sag", crosses=plots.shapes
            )
        except RuntimeError:
            continue
        seen += 1
        assert sag.measures["max_deviation_squares"] >= 1.2
    assert seen >= 6
