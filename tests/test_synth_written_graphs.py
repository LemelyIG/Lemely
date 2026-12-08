"""Graphs on a ruled grid: scales, plotted crosses, best-fit lines and gradient triangles.

Each correct variant meets its criterion and each named error breaks it, measured from the
centrelines the renderer reports having drawn (plan section 6, graphs).
"""

from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written import graphs
from scripts.synth_written.diagrams import Ctx
from scripts.synth_written.hw.persona import make_persona

DPI = 100
BBOX = (100.0, 120.0, 360.0, 315.0)
GRID = {"pitch_x": 6.5, "pitch_y": 6.5, "columns": 40, "rows": 30, "x_axis": None, "y_axis": None}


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


def _data(seed: int) -> tuple[list[float], list[float]]:
    rng = np.random.default_rng(seed)
    start, slope, base = rng.uniform(0, 10), rng.uniform(0.8, 6.0), rng.uniform(0, 30)
    xs = [start + 6.0 * i for i in range(7)]
    ys = [base + slope * (x - start) + float(rng.normal(0, 0.15 * slope)) for x in xs]
    return xs, ys


def _mantissa(step: float) -> float:
    return round(step / 10 ** math.floor(math.log10(step)), 6)


def _feasible(variant: str) -> list[int]:
    """Seeds whose data a grid of this size can take with the given scale variant."""
    found = []
    for seed in range(80):
        xs, ys = _data(seed)
        try:
            graphs.choose_scale(BBOX, GRID, xs, ys, variant=variant)  # type: ignore[arg-type]
        except ValueError:
            continue
        found.append(seed)
    return found[:20]


SEEDS = _feasible("correct")
AWKWARD_SEEDS = _feasible("awkward")
SMALL_SEEDS = _feasible("small")


def test_most_data_can_be_scaled_by_every_variant():
    assert min(len(SEEDS), len(AWKWARD_SEEDS), len(SMALL_SEEDS)) == 20


def test_correct_scale_fills_more_than_half_the_grid_with_a_nice_step():
    for seed in SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
        m = graphs.scale_measures(gm, xs, ys)
        assert 0.5 < m["fill_x"] <= 1.0 and 0.5 < m["fill_y"] <= 1.0, (seed, m)
        assert m["nice"] == 1.0
        assert _mantissa(gm.x_step) in (1.0, 2.0, 5.0)
        assert _mantissa(gm.y_step) in (1.0, 2.0, 5.0)


def test_every_plotted_point_lies_inside_the_grid():
    for seed in SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
        for x, y in zip(xs, ys, strict=True):
            px, py = gm.to_page(x, y)
            assert BBOX[0] <= px <= BBOX[2] and BBOX[1] <= py <= BBOX[3]


def test_awkward_scale_still_fills_the_grid_but_is_not_a_nice_step():
    for seed in AWKWARD_SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="awkward")
        m = graphs.scale_measures(gm, xs, ys)
        assert m["nice"] == 0.0, seed
        assert m["fill_x"] > 0.5 and m["fill_y"] > 0.5, (seed, m)
        assert _mantissa(gm.x_step) in (1.5, 3.0, 6.0, 7.0, 9.0)


def test_small_scale_leaves_the_data_under_half_the_grid():
    for seed in SMALL_SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="small")
        m = graphs.scale_measures(gm, xs, ys)
        assert m["fill_x"] <= 0.5 and m["fill_y"] <= 0.5, (seed, m)
        assert m["nice"] == 1.0


def test_scale_maps_data_to_the_page_and_back():
    xs, ys = _data(SEEDS[1])
    gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
    for x, y in zip(xs, ys, strict=True):
        assert gm.from_page(*gm.to_page(x, y)) == pytest.approx((x, y))
    assert gm.to_page(gm.x_min, gm.y_min) == pytest.approx((BBOX[0], BBOX[3]))


def test_printed_axes_give_the_same_mapping_as_the_detected_transform():
    grid = {**GRID, "x_axis": {"a": 6.5, "b": 100.0}, "y_axis": {"a": -6.5, "b": 315.0}}
    gm = graphs.from_axes(BBOX, grid)
    assert gm.to_page(20.0, 10.0) == pytest.approx((230.0, 250.0))
    assert gm.from_page(230.0, 250.0) == pytest.approx((20.0, 10.0))
    with pytest.raises(ValueError, match="axes"):
        graphs.from_axes(BBOX, GRID)


def test_unfillable_data_is_refused():
    with pytest.raises(ValueError, match="cannot"):
        graphs.choose_scale(BBOX, GRID, [1.0, 1.0], [1.0, 2.0], variant="correct")


def test_plots_land_within_four_tenths_of_a_small_square():
    for seed in SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
        drawn = graphs.plot_crosses(_ctx(seed), gm, xs, ys, variant="correct")
        assert drawn.measures["max_offset_squares"] <= 0.4, seed
        assert drawn.measures["bad_points"] == 0.0
        assert len(drawn.shapes) == 2 * len(xs)


def test_plot_error_puts_one_or_two_points_at_least_one_and_a_half_squares_off():
    seen = set()
    for seed in SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
        drawn = graphs.plot_crosses(_ctx(seed), gm, xs, ys, variant="offset")
        bad = int(drawn.measures["bad_points"])
        assert bad in (1, 2), seed
        seen.add(bad)
        offsets = drawn.series["offset_squares"]
        assert sum(o >= 1.5 for o in offsets) == bad
        assert all(o <= 0.4 for o in offsets if o < 1.5)
    assert seen == {1, 2}


def test_fit_line_is_a_thin_ruled_balanced_best_fit():
    for seed in SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
        drawn = graphs.draw_fit_line(_ctx(seed), gm, xs, ys, variant="correct")
        m = drawn.measures
        assert m["balance_difference"] <= 1.0, seed
        assert m["width_mm"] <= 0.5
        assert m["segments"] == 1.0
        first, last = drawn.shapes[0].points[0], drawn.shapes[0].points[-1]
        px = [gm.to_page(x, y)[0] for x, y in zip(xs, ys, strict=True)]
        assert first[0] <= min(px) + 6.5 and last[0] >= max(px) - 6.5


def test_dot_to_dot_line_visits_every_point():
    xs, ys = _data(SEEDS[2])
    gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
    drawn = graphs.draw_fit_line(_ctx(1), gm, xs, ys, variant="dot_to_dot")
    assert drawn.measures["segments"] == float(len(xs) - 1)


def test_line_forced_through_the_origin_starts_at_the_axes_crossing():
    for seed in SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
        drawn = graphs.draw_fit_line(_ctx(seed), gm, xs, ys, variant="through_origin")
        assert drawn.measures["origin_distance_squares"] <= 0.5, seed


def test_thick_line_is_at_least_one_and_a_quarter_millimetres_wide():
    xs, ys = _data(SEEDS[3])
    gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
    drawn = graphs.draw_fit_line(_ctx(1), gm, xs, ys, variant="thick")
    assert drawn.measures["width_mm"] >= 1.25


def test_gradient_triangle_is_large_or_small_by_its_share_of_the_line():
    for seed in SEEDS:
        xs, ys = _data(seed)
        gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
        big = graphs.draw_gradient_triangle(_ctx(seed), gm, xs, ys, variant="large")
        small = graphs.draw_gradient_triangle(_ctx(seed), gm, xs, ys, variant="small")
        assert big.measures["span_fraction"] >= 0.5, seed
        assert small.measures["span_fraction"] <= 0.25, seed
        assert [s.kind for s in big.shapes] == ["triangle"] * 3


def test_unknown_variants_are_refused():
    xs, ys = _data(SEEDS[1])
    gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
    with pytest.raises(ValueError, match="variant"):
        graphs.choose_scale(BBOX, GRID, xs, ys, variant="huge")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="variant"):
        graphs.plot_crosses(_ctx(1), gm, xs, ys, variant="wild")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="variant"):
        graphs.draw_fit_line(_ctx(1), gm, xs, ys, variant="wavy")  # type: ignore[arg-type]


def test_gradient_triangle_is_in_pencil_even_for_a_pen_writer():
    xs, ys = _data(SEEDS[0])
    gm = graphs.choose_scale(BBOX, GRID, xs, ys, variant="correct")
    ctx = _ctx(1)
    graphs.draw_gradient_triangle(ctx, gm, xs, ys, variant="large")
    darkest = np.asarray(ctx.canvas, dtype=np.int32).min()
    assert 90 < darkest < 220  # pencil is light grey; a black pen reaches below 60


X_QUANTITY, Y_QUANTITY = ("t", "s"), ("T", "°C")


def _dark(ctx: Ctx, box: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = (round(v * DPI / 72.0) for v in box)
    return bool((np.asarray(ctx.canvas)[y0:y1, x0:x1] < 200).any())


def test_axis_label_texts_follow_the_variant():
    texts = graphs.axis_label_texts
    assert texts(X_QUANTITY, Y_QUANTITY, "correct") == ("t / s", "T / °C")
    assert texts(X_QUANTITY, Y_QUANTITY, "reversed") == ("T / °C", "t / s")
    assert texts(X_QUANTITY, Y_QUANTITY, "no_unit") == ("t", "T")
    assert texts(X_QUANTITY, Y_QUANTITY, "missing") == (None, None)
    with pytest.raises(ValueError, match="variant"):
        texts(X_QUANTITY, Y_QUANTITY, "loud")  # type: ignore[arg-type]


def test_axis_labels_sit_below_the_x_axis_and_above_the_y_axis():
    gm = graphs.GridMap(BBOX, 6.5, 6.5, 6.5, 100.0, -6.5, 315.0)
    for seed in SEEDS[:8]:
        ctx = _ctx(seed)
        drawn = graphs.draw_axis_labels(ctx, gm, X_QUANTITY, Y_QUANTITY, variant="correct")
        assert drawn.measures["labels_drawn"] == 2.0
        assert _dark(ctx, (BBOX[0], BBOX[3] + 1.0, BBOX[2], BBOX[3] + 40.0)), seed
        assert _dark(ctx, (BBOX[0], BBOX[1] - 40.0, BBOX[2], BBOX[1] - 1.0)), seed
        assert not _dark(ctx, BBOX)  # nothing is written over the grid


def test_missing_axis_labels_draw_nothing():
    gm = graphs.GridMap(BBOX, 6.5, 6.5, 6.5, 100.0, -6.5, 315.0)
    ctx = _ctx(1)
    drawn = graphs.draw_axis_labels(ctx, gm, X_QUANTITY, Y_QUANTITY, variant="missing")
    assert drawn.measures["labels_drawn"] == 0.0
    assert not _dark(ctx, (0.0, 0.0, 360.0, 360.0))


def test_axis_labels_go_in_the_cells_the_paper_has_room_for():
    gm = graphs.GridMap(BBOX, 6.5, 6.5, 6.5, 100.0, -6.5, 315.0)
    x_cell, y_cell = (150.0, 335.0, 300.0, 365.0), (250.0, 80.0, 350.0, 110.0)
    for seed in SEEDS[:4]:
        ctx = _ctx(seed)
        graphs.draw_axis_labels(
            ctx, gm, X_QUANTITY, Y_QUANTITY, variant="correct", cells=(x_cell, y_cell)
        )
        assert _dark(ctx, x_cell) and _dark(ctx, y_cell), seed
        assert not _dark(ctx, (BBOX[0], 80.0, 249.0, 110.0)), seed  # the y label's default band
    ctx = _ctx(1)  # None keeps a label's own band
    graphs.draw_axis_labels(
        ctx, gm, X_QUANTITY, Y_QUANTITY, variant="correct", cells=(None, y_cell)
    )
    assert _dark(ctx, (BBOX[0], BBOX[3] + 1.0, BBOX[2], BBOX[3] + 40.0)) and _dark(ctx, y_cell)


# ------------------------------------------------------------- axis identity (cert gap G2)


@pytest.mark.parametrize(
    ("variant", "x_ok", "y_ok"),
    [
        ("correct", 1.0, 1.0),
        ("reversed", 0.0, 0.0),  # each axis carries the other's quantity and unit
        ("no_unit", 0.0, 0.0),
        ("missing", 0.0, 0.0),
        ("x_missing", 0.0, 1.0),
        ("y_missing", 1.0, 0.0),
    ],
)
def test_axis_labels_report_whether_each_axis_carries_its_own_quantity_and_unit(
    variant, x_ok, y_ok
):
    gm = graphs.GridMap(BBOX, 6.5, 6.5, 6.5, 100.0, -6.5, 315.0)
    drawn = graphs.draw_axis_labels(_ctx(1), gm, X_QUANTITY, Y_QUANTITY, variant=variant)
    assert (drawn.measures["x_label_ok"], drawn.measures["y_label_ok"]) == (x_ok, y_ok)


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("t / s", True),
        ("t (s)", True),
        ("t s", True),
        ("  t / s ", True),
        ("s / t", False),  # the unit first
        ("t", False),
        ("T / °C", False),  # the other axis's label
        ("t / min", False),
        (None, False),
    ],
)
def test_a_label_names_its_own_quantity_with_its_own_unit(text, ok):
    assert graphs.label_ok(text, "t", "s") is ok


def test_the_one_label_variants_leave_the_other_axis_labelled():
    assert graphs.axis_label_texts(X_QUANTITY, Y_QUANTITY, "x_missing") == (None, "T / °C")
    assert graphs.axis_label_texts(X_QUANTITY, Y_QUANTITY, "y_missing") == ("t / s", None)


# ------------------------------------------------- best-fit judgement (cert gap G3)

XS = [10.0, 30.0, 50.0, 70.0, 90.0]
YS = [1.17, 1.40, 1.82, 2.15, 2.35]  # 0625/63 1c: the line meets the y axis well above the origin


def _origin_gm() -> graphs.GridMap:
    """Axes from (0, 0): 25 units of x and 1 of y per large square."""
    return graphs.GridMap(BBOX, 6.5, 6.5, 2.6, BBOX[0], -65.0, BBOX[3])


def _residuals(drawn, crosses, gm) -> list[float]:
    """Each cross's distance (small squares) from the infinite line through the stroke's ends."""
    pts = np.asarray(drawn.shapes[len(drawn.shapes) // 2].points)
    a, d = pts[0], pts[-1] - pts[0]
    return [
        abs(d[0] * (cy - a[1]) - d[1] * (cx - a[0])) / float(np.hypot(*d)) / gm.pitch_x
        for cx, cy in graphs.cross_centres(crosses)
    ]


def test_cross_centres_are_where_the_drawn_arms_meet_and_within_the_plot_tolerance():
    gm = _origin_gm()
    plots = graphs.plot_crosses(_ctx(3), gm, XS, YS, variant="correct")
    centres = graphs.cross_centres(plots.shapes)
    assert len(centres) == len(XS)
    for (cx, cy), (x, y) in zip(centres, zip(XS, YS, strict=True), strict=True):
        tx, ty = gm.to_page(x, y)
        assert math.hypot(cx - tx, cy - ty) <= graphs.PLOT_TOLERANCE_SQUARES * 6.5 + 1e-6
    with pytest.raises(ValueError, match="two arms"):
        graphs.cross_centres(plots.shapes[:-1])


def test_the_residuals_are_those_of_the_crosses_as_drawn_from_the_line_as_drawn():
    gm = _origin_gm()
    for seed in range(6):
        plots = graphs.plot_crosses(_ctx(seed), gm, XS, YS, variant="correct")
        drawn = graphs.draw_fit_line(
            _ctx(seed), gm, XS, YS, variant="correct", crosses=plots.shapes
        )
        squares = _residuals(drawn, plots.shapes, gm)
        assert drawn.measures["max_residual_squares"] == pytest.approx(max(squares))
        assert drawn.measures["rms_residual_squares"] == pytest.approx(
            math.sqrt(sum(r * r for r in squares) / len(squares))
        )


def test_a_line_judged_on_the_crosses_drawn_misses_when_the_crosses_are_not_on_the_data():
    gm = _origin_gm()
    high = [y + 0.5 for y in YS]  # every plot half a newton (five squares) too high
    plots = graphs.plot_crosses(_ctx(2), gm, XS, high, variant="correct")
    against_own = graphs.draw_fit_line(_ctx(2), gm, XS, YS, variant="correct", crosses=plots.shapes)
    against_data = graphs.draw_fit_line(_ctx(2), gm, XS, YS, variant="correct")
    assert against_own.measures["max_residual_squares"] >= 3.0
    assert against_data.measures["max_residual_squares"] <= 1.0


def test_a_best_fit_line_lies_within_a_square_of_every_cross_and_a_forced_origin_line_does_not():
    gm = _origin_gm()
    for seed in range(8):
        plots = graphs.plot_crosses(_ctx(seed), gm, XS, YS, variant="correct")
        good = graphs.draw_fit_line(_ctx(seed), gm, XS, YS, variant="correct", crosses=plots.shapes)
        forced = graphs.draw_fit_line(
            _ctx(seed), gm, XS, YS, variant="through_origin", crosses=plots.shapes
        )
        assert good.measures["max_residual_squares"] <= 1.0, seed
        assert forced.measures["max_residual_squares"] >= 3.0, seed
        assert forced.measures["origin_distance_squares"] <= 0.5


def test_a_broken_line_lifts_the_pen_but_lies_on_the_data():
    gm = _origin_gm()
    for seed in range(8):
        plots = graphs.plot_crosses(_ctx(seed), gm, XS, YS, variant="correct")
        broken = graphs.draw_fit_line(
            _ctx(seed), gm, XS, YS, variant="broken", crosses=plots.shapes
        )
        assert len(broken.shapes) == 2, seed
        assert 3.0 <= broken.measures["max_gap_mm"] <= 8.0, seed
        assert broken.measures["max_residual_squares"] <= 1.0, seed
        assert broken.measures["balance_difference"] <= 1.0, seed
        for variant in ("correct", "thick", "through_origin", "dot_to_dot"):
            whole = graphs.draw_fit_line(
                _ctx(seed), gm, XS, YS, variant=variant, crosses=plots.shapes
            )
            assert whole.measures["max_gap_mm"] == 0.0, (seed, variant)


def test_a_ruled_line_is_straight_and_a_line_through_the_points_follows_them():
    gm = _origin_gm()
    plots = graphs.plot_crosses(_ctx(1), gm, XS, YS, variant="correct")
    straight = graphs.draw_fit_line(_ctx(1), gm, XS, YS, variant="correct", crosses=plots.shapes)
    assert straight.measures["curvature_squares"] <= 0.3
    bent = [3.0, 1.0, 3.0, 1.0, 3.0]  # a zig-zag has a long way to stray from its chord
    zig = graphs.draw_fit_line(_ctx(1), gm, XS, bent, variant="dot_to_dot")
    assert zig.measures["curvature_squares"] >= 3.0
