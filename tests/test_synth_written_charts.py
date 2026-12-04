"""Statistical charts: histogram bars and pie sectors, correct variants and named errors.

Measured from the centrelines the renderer reports having drawn, never from pixels.
"""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written import charts, graphs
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
    "x_axis": {"a": 2.6, "b": 100.0},  # 10 data units = 26 pt = 4 small squares
    "y_axis": {"a": -26.0, "b": 295.0},  # 1 unit of density = 26 pt = 4 small squares
}
CLASSES = [(0.0, 5.0, 4.0), (5.0, 10.0, 6.0), (10.0, 20.0, 4.0), (20.0, 25.0, 3.0)]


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


def test_histogram_bars_have_frequency_density_heights_within_half_a_square():
    for seed in SEEDS:
        drawn = charts.draw_histogram(_ctx(seed), _gm(), CLASSES, variant="correct")
        assert drawn.measures["max_height_error_squares"] <= 0.5, seed
        assert drawn.measures["bad_bars"] == 0.0
        assert len(drawn.shapes) == len(CLASSES)
        assert all(shape.kind == "bar" for shape in drawn.shapes)


def test_histogram_bar_edges_sit_on_the_class_boundaries():
    for seed in SEEDS:
        drawn = charts.draw_histogram(_ctx(seed), _gm(), CLASSES, variant="correct")
        assert drawn.measures["max_edge_error_squares"] <= 0.5, seed


def test_histogram_error_draws_one_bar_at_its_frequency_not_its_density():
    for seed in SEEDS:
        drawn = charts.draw_histogram(_ctx(seed), _gm(), CLASSES, variant="frequency")
        assert drawn.measures["bad_bars"] == 1.0, seed
        errors = drawn.series["height_error_squares"]
        bad = int(drawn.series["bad_index"][0])
        assert errors[bad] >= 5.0
        assert all(e <= 0.5 for i, e in enumerate(errors) if i != bad)


def test_histogram_error_needs_a_class_whose_width_is_not_one():
    unit = [(0.0, 1.0, 2.0), (1.0, 2.0, 3.0)]
    with pytest.raises(ValueError, match="width"):
        charts.draw_histogram(_ctx(1), _gm(), unit, variant="frequency")


def test_pie_sectors_match_their_angles_within_one_and_a_half_degrees():
    for seed in SEEDS:
        drawn = charts.draw_pie(
            _ctx(seed), (230.0, 230.0), [0.35, 0.25, 0.2, 0.2], variant="correct"
        )
        assert drawn.measures["max_angle_error_deg"] <= 1.5, seed
        assert drawn.measures["bad_dividers"] == 0.0
        kinds = [shape.kind for shape in drawn.shapes]
        assert kinds.count("pie_outline") == 1 and kinds.count("pie_divider") == 4


def test_pie_error_moves_one_or_two_dividers_by_six_degrees_or_more():
    seen = set()
    for seed in SEEDS:
        drawn = charts.draw_pie(
            _ctx(seed), (230.0, 230.0), [0.35, 0.25, 0.2, 0.2], variant="angles"
        )
        bad = int(drawn.measures["bad_dividers"])
        assert bad in (1, 2), seed
        seen.add(bad)
        assert drawn.measures["max_angle_error_deg"] >= 6.0
    assert seen == {1, 2}


def test_pie_sector_angles_come_from_the_drawn_dividers():
    drawn = charts.draw_pie(_ctx(1), (230.0, 230.0), [0.5, 0.25, 0.25], variant="correct")
    angles = drawn.series["sector_angle_deg"]
    assert sum(angles) == pytest.approx(360.0, abs=1e-6)
    assert angles == pytest.approx((180.0, 90.0, 90.0), abs=1.5)


def test_charts_are_deterministic_and_leave_ink():
    def run(seed: int) -> bytes:
        ctx = _ctx(seed)
        charts.draw_histogram(ctx, _gm(), CLASSES, variant="correct")
        charts.draw_pie(ctx, (230.0, 230.0), [0.5, 0.5], variant="correct")
        return ctx.canvas.tobytes()

    assert run(2) == run(2)
    assert run(2) != run(3)
    assert (np.asarray(Image.frombytes("RGB", (500, 500), run(2))) < 200).any()


def test_unknown_variants_and_bad_fractions_are_refused():
    with pytest.raises(ValueError, match="variant"):
        charts.draw_histogram(_ctx(1), _gm(), CLASSES, variant="tall")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="variant"):
        charts.draw_pie(_ctx(1), (230.0, 230.0), [0.5, 0.5], variant="odd")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="sum to 1"):
        charts.draw_pie(_ctx(1), (230.0, 230.0), [0.5, 0.4], variant="correct")


def test_pie_error_never_moves_a_divider_beside_a_narrow_sector():
    fractions = [0.04, 0.48, 0.48]
    for seed in SEEDS:
        drawn = charts.draw_pie(_ctx(seed), (230.0, 230.0), fractions, variant="angles")
        assert abs(drawn.series["sector_error_deg"][0]) <= 1.5, seed
        assert drawn.measures["bad_dividers"] >= 1.0


def test_pie_error_needs_a_boundary_between_two_wide_sectors():
    with pytest.raises(ValueError, match="boundary"):
        charts.draw_pie(_ctx(1), (230.0, 230.0), [0.05] * 20, variant="angles")
