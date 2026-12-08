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


# ----------------------------------------------- bars that are wrong on the grid (cert gap G8)

BASE_Y = 295.0


def _tall() -> graphs.GridMap:
    """One unit of density is ten small squares tall, so the bars are tall enough to shorten."""
    return graphs.from_axes(BBOX, {**GRID, "y_axis": {"a": -65.0, "b": BASE_Y}})


def _top(shape) -> float:
    return min(y for _, y in shape.points)


def _target_top(gm: graphs.GridMap, i: int) -> float:
    lo, hi, f = CLASSES[i]
    return gm.to_page(0.0, f / (hi - lo))[1]


def _spoilt(variant: str, seed: int) -> tuple[charts.Drawn, int]:
    drawn = charts.draw_histogram(_ctx(seed), _tall(), CLASSES, variant=variant)
    (bad,) = (int(i) for i in drawn.series["bad_index"])
    return drawn, bad


def test_an_under_height_bar_is_a_square_or_more_too_short_and_on_the_grid():
    gm = _tall()
    for seed in SEEDS:
        drawn, bad = _spoilt("under", seed)
        assert drawn.measures["bad_bars"] == 1.0
        assert 1.0 <= drawn.series["height_error_squares"][bad] <= 3.5, seed
        assert _top(drawn.shapes[bad]) > _target_top(gm, bad) + 0.5 * gm.pitch_y  # below the target
        assert _top(drawn.shapes[bad]) < BASE_Y - 0.5 * gm.pitch_y  # and still a bar
        assert drawn.series["edge_error_squares"][bad] <= 0.5
        assert drawn.measures["max_height_error_squares"] <= 0.5  # the other bars are right


def test_an_over_height_bar_is_a_square_or_more_too_tall_and_on_the_grid():
    gm = _tall()
    for seed in SEEDS:
        drawn, bad = _spoilt("over", seed)
        assert drawn.measures["bad_bars"] == 1.0
        assert 1.0 <= drawn.series["height_error_squares"][bad] <= 3.5, seed
        assert _top(drawn.shapes[bad]) < _target_top(gm, bad) - 0.5 * gm.pitch_y
        assert _top(drawn.shapes[bad]) >= BBOX[1] - 1.0  # inside the printed grid
        assert drawn.measures["max_height_error_squares"] <= 0.5


def test_a_wrong_width_bar_has_a_wall_a_square_or_more_off_and_the_right_height():
    for seed in SEEDS:
        drawn, bad = _spoilt("wrong_width", seed)
        assert drawn.measures["bad_bars"] == 1.0
        assert 1.0 <= drawn.series["edge_error_squares"][bad] <= 3.5, seed
        assert drawn.measures["max_edge_error_squares"] >= 1.0
        assert drawn.series["height_error_squares"][bad] <= 0.5  # only its width is wrong
        others = [e for i, e in enumerate(drawn.series["edge_error_squares"]) if i != bad]
        assert max(others) <= 0.5
        xs = [x for x, _ in drawn.shapes[bad].points]
        assert BBOX[0] - 1.0 <= min(xs) and max(xs) <= BBOX[2] + 1.0  # on the grid


def test_a_near_height_bar_is_nearly_right_not_a_wrong_bar():
    for seed in SEEDS:
        drawn = charts.draw_histogram(_ctx(seed), _tall(), CLASSES, variant="near_height")
        (near,) = (int(i) for i in drawn.series["near_index"])
        assert 0.6 <= drawn.series["height_error_squares"][near] <= 0.9, seed
        assert drawn.series["edge_error_squares"][near] <= 0.5  # the width is right
        assert drawn.measures["bad_bars"] == 0.0  # a near miss is not a bad bar
        assert 0.6 <= drawn.measures["max_height_error_squares"] <= 0.9
        assert drawn.series["bad_index"] == ()


def test_the_correct_variant_reports_no_near_or_bad_bar():
    drawn = charts.draw_histogram(_ctx(1), _tall(), CLASSES, variant="correct")
    assert drawn.series["bad_index"] == () and drawn.series["near_index"] == ()


def _unit_square_gm() -> graphs.GridMap:
    """One data unit per small square across, ten squares per unit of density up."""
    return graphs.from_axes(
        BBOX, {**GRID, "x_axis": {"a": 6.5, "b": 100.0}, "y_axis": {"a": -65.0, "b": BASE_Y}}
    )


@pytest.mark.parametrize(
    ("variant", "classes"),
    [
        ("under", [(0.0, 5.0, 0.5)]),  # a bar one square tall cannot be drawn shorter
        ("over", [(0.0, 5.0, 14.5)]),  # a bar at the top of the grid cannot be drawn taller
    ],
)
def test_a_height_error_that_does_not_fit_the_grid_is_refused(variant, classes):
    with pytest.raises(ValueError, match="grid"):
        charts.draw_histogram(_ctx(1), _unit_square_gm(), classes, variant=variant)


def test_a_bar_as_wide_as_the_grid_can_only_be_drawn_too_narrow():
    drawn = charts.draw_histogram(
        _ctx(1), _unit_square_gm(), [(0.0, 40.0, 20.0)], variant="wrong_width"
    )
    assert drawn.series["edge_error_squares"][0] >= 1.0
    xs = [x for x, _ in drawn.shapes[0].points]
    assert max(xs) < BBOX[2] - 0.5 * 6.5  # the right wall stops short of the class boundary


def test_every_error_variant_is_deterministic():
    for variant in ("under", "over", "wrong_width", "near_height", "frequency"):
        a = charts.draw_histogram(_ctx(4), _tall(), CLASSES, variant=variant)
        b = charts.draw_histogram(_ctx(4), _tall(), CLASSES, variant=variant)
        assert a.measures == b.measures and a.series == b.series
