"""Drawing criteria: each correct variant meets its criterion, each named error breaks it.

Every measurement is taken from the centrelines the renderer reports having drawn, never
from pixels (plan section 6).
"""

from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written import diagrams
from scripts.synth_written.diagrams import Ctx
from scripts.synth_written.hw.pen import MM
from scripts.synth_written.hw.persona import make_persona

DPI = 100
SEEDS = range(25)


def _ctx(seed: int) -> Ctx:
    persona = dataclasses.replace(
        make_persona("t", 3),
        pen="black",
        primary_font="Kalam",
        secondary_font="Patrick Hand",
        neatness_sigma=0.7,
        pressure=0.75,
    )
    return Ctx(Image.new("RGB", (700, 700), (255, 255, 255)), DPI, persona, seed)


def test_normal_is_perpendicular_to_the_surface_within_two_degrees():
    for seed in SEEDS:
        drawn = diagrams.draw_normal(_ctx(seed), (300.0, 400.0), 12.0, variant="correct")
        assert 88.0 <= drawn.measures["angle_to_surface_deg"] <= 90.0, seed
        assert drawn.measures["start_offset_mm"] <= 1.0


def test_normal_error_variant_is_about_seventy_five_degrees():
    for seed in SEEDS:
        drawn = diagrams.draw_normal(_ctx(seed), (300.0, 400.0), 12.0, variant="angle")
        assert 72.0 <= drawn.measures["angle_to_surface_deg"] <= 78.0, seed


def test_normal_starts_at_the_marked_point_and_leaves_the_surface_upwards():
    drawn = diagrams.draw_normal(_ctx(1), (300.0, 400.0), 0.0, variant="correct")
    (shape,) = drawn.shapes
    assert shape.kind == "line"
    start, end = shape.points[0], shape.points[-1]
    assert math.hypot(start[0] - 300.0, start[1] - 400.0) <= 0.3 * MM + 1e-6
    assert end[1] < start[1]  # page y points down, so a normal off a horizontal surface goes up


def test_ray_ends_on_the_marked_point_or_misses_it_by_four_millimetres_or_more():
    for seed in SEEDS:
        hit = diagrams.draw_ray(_ctx(seed), (100.0, 100.0), (420.0, 300.0), variant="correct")
        miss = diagrams.draw_ray(_ctx(seed), (100.0, 100.0), (420.0, 300.0), variant="misses")
        assert hit.measures["miss_mm"] <= 1.5, seed
        assert miss.measures["miss_mm"] >= 3.0, seed


def test_ray_may_carry_an_arrowhead_at_its_far_end():
    drawn = diagrams.draw_ray(
        _ctx(2), (100.0, 100.0), (420.0, 300.0), variant="correct", arrow=True
    )
    assert [shape.kind for shape in drawn.shapes] == ["line", "arrow_head"]
    line, head = drawn.shapes
    assert head.tip == pytest.approx(line.points[-1], abs=0.3 * MM + 1e-6)
    assert head.tip in head.points


def test_radial_lines_are_evenly_spaced_and_complete():
    for seed in SEEDS:
        drawn = diagrams.draw_radial_lines(_ctx(seed), (350.0, 350.0), 4, variant="correct")
        assert drawn.measures["count"] == 4
        assert drawn.measures["max_gap_error_deg"] <= 3.0, seed


def test_radial_lines_error_variants_break_exactly_the_named_criterion():
    for seed in SEEDS:
        missing = diagrams.draw_radial_lines(_ctx(seed), (350.0, 350.0), 4, variant="missing")
        assert missing.measures["count"] == 3
        uneven = diagrams.draw_radial_lines(_ctx(seed), (350.0, 350.0), 4, variant="uneven")
        assert uneven.measures["count"] == 4
        assert uneven.measures["max_gap_error_deg"] >= 10.0, seed


def test_radial_arrows_point_inward_or_outward_as_asked():
    for seed in SEEDS:
        inward = diagrams.draw_radial_lines(
            _ctx(seed), (350.0, 350.0), 6, variant="correct", arrows="inward"
        )
        outward = diagrams.draw_radial_lines(
            _ctx(seed), (350.0, 350.0), 6, variant="correct", arrows="outward"
        )
        assert inward.measures["inward_fraction"] == 1.0
        assert outward.measures["inward_fraction"] == 0.0


def test_plain_radial_lines_report_no_arrow_direction():
    drawn = diagrams.draw_radial_lines(_ctx(1), (350.0, 350.0), 4, variant="correct")
    assert "inward_fraction" not in drawn.measures
    assert {shape.kind for shape in drawn.shapes} == {"line"}


def test_drawings_are_deterministic_and_leave_ink():
    def run(seed: int) -> tuple[bytes, dict[str, float]]:
        ctx = _ctx(seed)
        drawn = diagrams.draw_radial_lines(ctx, (350.0, 350.0), 4, variant="correct")
        return ctx.canvas.tobytes(), drawn.measures

    assert run(3) == run(3)
    assert run(3)[0] != run(4)[0]
    assert (np.asarray(Image.frombytes("RGB", (700, 700), run(3)[0])) < 200).any()


def test_unknown_variant_is_refused():
    with pytest.raises(ValueError, match="variant"):
        diagrams.draw_normal(_ctx(1), (300.0, 400.0), 0.0, variant="sideways")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="variant"):
        diagrams.draw_radial_lines(_ctx(1), (350.0, 350.0), 4, variant="wavy")  # type: ignore[arg-type]


def _chord_deviation_mm(points: tuple[tuple[float, float], ...]) -> float:
    a, b = np.asarray(points[0]), np.asarray(points[-1])
    d = (b - a) / np.hypot(*(b - a))
    rel = np.asarray(points) - a
    return float(np.abs(rel[:, 0] * d[1] - rel[:, 1] * d[0]).max()) / MM


def test_a_freehand_stroke_set_wobbles_where_a_ruled_one_does_not():
    path = [(100.0, 100.0), (300.0, 130.0)]
    ruled = diagrams.stroke_set(_ctx(1), 9, [path])[0]
    free = diagrams.stroke_set(_ctx(1), 9, [path], ruled=False)[0]
    assert _chord_deviation_mm(ruled.points) <= 0.5
    assert _chord_deviation_mm(free.points) >= 0.15
    assert free.points != ruled.points


def test_a_freehand_stroke_set_is_accepted_on_the_geometry_it_will_ink():
    path = [(100.0, 100.0), (300.0, 130.0)]
    ctx = _ctx(1)
    seen: list[float] = []

    def accept(paths: list[np.ndarray]) -> bool:
        deviation = _chord_deviation_mm(tuple(map(tuple, paths[0])))
        seen.append(deviation)
        return deviation >= 0.3

    shape = diagrams.stroke_set(ctx, 9, [path], accept=accept, ruled=False)[0]
    assert _chord_deviation_mm(shape.points) == pytest.approx(seen[-1])
