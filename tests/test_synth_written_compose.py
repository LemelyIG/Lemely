"""Placing a response spec's text blocks on a question page (plan sections 3.4, 3.5, 7).

Ink is measured from the pixels this module added to a blank copy of the page, and the blocks
are checked against the regions the geometry stage found, so a block can neither leave its
region nor land on a neighbour's.
"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written import compose
from scripts.synth_written.geometry import LeafGeometry, Region
from scripts.synth_written.hw.persona import make_persona

DPI = 100
PAGE_PT = (600.0, 800.0)
PERSONA = make_persona("w01", 7)
WORKING = Region("working", 1, (100.0, 300.0, 480.0, 420.0))
UNIT = Region(
    "unit_line", 1, (200.0, 438.0, 420.0, 452.0), ((200.0, 450.0, 420.0),), printed_unit="N"
)
RULES = Region(
    "answer",
    1,
    (100.0, 500.0, 480.0, 562.0),
    ((100.0, 520.0, 480.0), (100.0, 540.0, 480.0), (100.0, 560.0, 480.0)),
)


def _blank() -> Image.Image:
    size = (round(PAGE_PT[0] * DPI / 72), round(PAGE_PT[1] * DPI / 72))
    return Image.new("RGB", size, (255, 255, 255))


def _leaf(*regions: Region, leaf_id: str = "2b") -> LeafGeometry:
    return LeafGeometry(leaf_id, 1, 2, regions)


def _ink(canvas: Image.Image) -> np.ndarray:
    return (np.abs(np.asarray(canvas, dtype=int) - 255).sum(axis=2) > 60).astype(int)


def _ink_box(canvas: Image.Image) -> tuple[float, float, float, float]:
    ys, xs = np.nonzero(_ink(canvas))
    k = DPI / 72.0
    return (xs.min() / k, ys.min() / k, (xs.max() + 1) / k, (ys.max() + 1) / k)


def _within(box, region_box, *, slack=1.0) -> bool:
    return (
        region_box[0] - slack <= box[0]
        and box[2] <= region_box[2] + slack
        and region_box[1] - slack <= box[1]
        and box[3] <= region_box[3] + slack
    )


def _compose(leaf: LeafGeometry, spec: dict, *, seed: int = 5, canvas=None):
    canvas = canvas if canvas is not None else _blank()
    return canvas, compose.compose_leaf({1: canvas}, DPI, PERSONA, seed, leaf, spec)


def _spec(*blocks: dict, strikes=()) -> dict:
    return {"leaf_id": "2b", "class": "full", "blocks": list(blocks), "strikes": list(strikes)}


WORK_LINES = ["F = m v / t", "= 0.16 x 18 / 0.12", "= 24"]


def test_working_lines_stay_in_the_band_with_a_seeded_indent_and_pitch():
    canvas, out = _compose(_leaf(WORKING), _spec({"region": "working", "lines": WORK_LINES}))
    (block,) = out.blocks
    assert _within(_ink_box(canvas), WORKING.bbox)
    assert compose.PITCH_PT[0] <= block.pitch_pt <= compose.PITCH_PT[1]
    assert compose.PITCH_PT == (14.0, 18.0)
    assert all(0.0 <= i <= compose.MAX_INDENT_PT for i in block.indents_pt)
    assert compose.MAX_INDENT_PT == 12.0
    assert len(set(block.indents_pt)) > 1
    for box, indent, baseline in zip(
        block.line_bboxes, block.indents_pt, block.baselines_pt, strict=True
    ):
        assert box[1] < baseline < box[3] + 1.0
        assert WORKING.bbox[0] + indent <= box[0] <= WORKING.bbox[0] + indent + 8.0
    steps = np.diff(block.baselines_pt)
    assert np.allclose(steps, block.pitch_pt)
    assert block.lines == tuple(WORK_LINES)


def test_a_working_block_taller_than_its_band_does_not_fit():
    band = Region("working", 1, (100.0, 300.0, 480.0, 340.0))
    with pytest.raises(compose.FitError, match="does not fit"):
        _compose(_leaf(band), _spec({"region": "working", "lines": WORK_LINES}))


def test_a_working_line_wraps_inside_the_band_width():
    long = "the force is the change in momentum divided by the time taken for the change " * 2
    canvas, out = _compose(_leaf(WORKING), _spec({"region": "working", "lines": [long]}))
    assert _within(_ink_box(canvas), WORKING.bbox)
    assert out.blocks[0].rows > 1


def test_an_answer_sits_on_its_rule_and_starts_near_its_left_end():
    canvas, out = _compose(_leaf(UNIT), _spec({"region": "unit_line", "text": "28"}))
    x0, y, x1 = UNIT.lines[0]
    box = out.blocks[0].line_bboxes[0]
    assert box == pytest.approx(_ink_box(canvas), abs=1.0)
    assert UNIT.bbox[1] - 8.0 <= box[1] and y - 3.0 <= box[3] <= y + 1.0
    assert x0 <= box[0] <= x0 + compose.MAX_ANSWER_INDENT_PT + 6.0
    assert box[2] <= x1
    assert compose.MAX_ANSWER_INDENT_PT == 6.0


def test_the_printed_unit_is_never_repeated():
    for text in ("28 N", "28N", "28 n"):
        with pytest.raises(ValueError, match="printed unit"):
            _compose(_leaf(UNIT), _spec({"region": "unit_line", "text": text}))
    spaced = Region("unit_line", 1, UNIT.bbox, UNIT.lines, printed_unit="m / s2")
    with pytest.raises(ValueError, match="printed unit"):
        _compose(_leaf(spaced), _spec({"region": "unit_line", "text": "3 m/s2"}))
    plain = Region("unit_line", 1, UNIT.bbox, UNIT.lines)
    _compose(_leaf(plain), _spec({"region": "unit_line", "text": "28 N"}))


def test_an_answer_wider_than_its_rule_does_not_fit():
    with pytest.raises(compose.FitError, match="does not fit"):
        _compose(_leaf(UNIT), _spec({"region": "unit_line", "text": "twenty eight " * 6}))


def test_each_input_line_goes_on_its_own_rule_and_wrapped_rows_take_the_next():
    canvas, out = _compose(_leaf(RULES), _spec({"region": "answer", "lines": ["it doubles", "x"]}))
    (block,) = out.blocks
    assert len(block.baselines_pt) == 2
    for baseline, rule in zip(block.baselines_pt, RULES.lines[:2], strict=False):
        assert rule[1] - 4.0 <= baseline <= rule[1]
    assert _within(_ink_box(canvas), RULES.bbox, slack=4.0)
    third = np.asarray(canvas)[round(552 * DPI / 72) :, :]
    assert (np.abs(third.astype(int) - 255).sum(axis=2) > 60).sum() == 0

    many = "the force is the change in momentum divided by the time taken " * 6
    with pytest.raises(compose.FitError, match="does not fit"):
        _compose(_leaf(RULES), _spec({"region": "answer", "lines": [many]}))
    _, wrapped = _compose(
        _leaf(RULES),
        _spec({"region": "answer", "lines": ["the force is the change in momentum"]}),
    )
    assert wrapped.blocks[0].rows == 1


def test_blocks_take_successive_regions_of_their_kind_and_never_share_one():
    other = Region("answer", 1, (100.0, 600.0, 480.0, 622.0), ((100.0, 620.0, 480.0),))
    canvas, out = _compose(
        _leaf(RULES, other),
        _spec({"region": "answer", "text": "first"}, {"region": "answer", "text": "second"}),
    )
    first, second = out.blocks
    assert _within(first.line_bboxes[0], RULES.bbox, slack=4.0)
    assert _within(second.line_bboxes[0], other.bbox, slack=4.0)
    with pytest.raises(ValueError, match="no region"):
        _compose(
            _leaf(other),
            _spec({"region": "answer", "text": "a"}, {"region": "answer", "text": "b"}),
        )


def test_a_block_with_no_matching_region_is_a_hard_error():
    with pytest.raises(ValueError, match="no region"):
        _compose(_leaf(UNIT), _spec({"region": "working", "lines": ["x"]}))


def test_only_text_regions_are_placed_here():
    grid = Region("grid", 1, (100.0, 100.0, 300.0, 300.0))
    with pytest.raises(ValueError, match="not a text region"):
        _compose(_leaf(grid), _spec({"region": "grid", "lines": ["x"]}))


def test_a_block_has_either_lines_or_text_and_it_must_not_be_empty():
    for block in (
        {"region": "working"},
        {"region": "working", "lines": ["a"], "text": "a"},
        {"region": "working", "lines": []},
        {"region": "working", "lines": ["  "]},
    ):
        with pytest.raises(ValueError, match="lines or text"):
            _compose(_leaf(WORKING), _spec(block))


def test_a_spec_for_another_leaf_or_pen_is_refused():
    wrong_leaf = {"leaf_id": "3a", "blocks": [{"region": "working", "lines": ["x"]}]}
    with pytest.raises(ValueError, match="leaf"):
        compose.compose_leaf({1: _blank()}, DPI, PERSONA, 5, _leaf(WORKING), wrong_leaf)
    other_pen = next(p for p in ("blue", "black", "pencil") if p != PERSONA.pen)
    spec = {**_spec({"region": "working", "lines": ["x"]}), "pen": other_pen}
    with pytest.raises(ValueError, match="pen"):
        compose.compose_leaf({1: _blank()}, DPI, PERSONA, 5, _leaf(WORKING), spec)
    spec["pen"] = PERSONA.pen
    compose.compose_leaf({1: _blank()}, DPI, PERSONA, 5, _leaf(WORKING), spec)


def test_a_struck_line_gets_more_ink_and_its_kind_is_recorded():
    plain_canvas, plain = _compose(
        _leaf(WORKING), _spec({"region": "working", "lines": WORK_LINES})
    )
    struck_canvas, struck = _compose(
        _leaf(WORKING),
        _spec({"region": "working", "lines": WORK_LINES}, strikes=[{"block": 0, "line": 1}]),
    )
    box = plain.blocks[0].line_bboxes[1]
    k = DPI / 72.0
    window = (
        slice(round(box[1] * k), round(box[3] * k)),
        slice(round(box[0] * k), round(box[2] * k)),
    )
    assert _ink(struck_canvas)[window].sum() > 1.1 * _ink(plain_canvas)[window].sum()
    ((line, kind),) = struck.blocks[0].strikes
    assert line == 1 and kind in ("single", "double", "scribble")
    assert plain.blocks[0].strikes == ()
    # line 0 down to its baseline: below that its descenders meet the strike on line 1
    above = slice(
        round(plain.blocks[0].line_bboxes[0][1] * k), round(plain.blocks[0].baselines_pt[0] * k)
    )
    assert np.array_equal(_ink(plain_canvas)[above], _ink(struck_canvas)[above])


def test_a_strike_must_name_a_real_block_and_line():
    for strike in ({"block": 3, "line": 0}, {"block": 0, "line": 9}, {"block": 0, "line": -1}):
        with pytest.raises(ValueError, match="strike"):
            _compose(
                _leaf(WORKING),
                _spec({"region": "working", "lines": WORK_LINES}, strikes=[strike]),
            )


def test_a_strike_may_name_its_kind():
    _, out = _compose(
        _leaf(WORKING),
        _spec(
            {"region": "working", "lines": WORK_LINES},
            strikes=[{"block": 0, "line": 0, "kind": "double"}],
        ),
    )
    assert out.blocks[0].strikes == ((0, "double"),)


def test_placement_is_deterministic_and_local_to_the_leaf():
    spec = _spec({"region": "working", "lines": WORK_LINES})
    a, first = _compose(_leaf(WORKING), spec)
    b, again = _compose(_leaf(WORKING), spec)
    assert first == again and np.array_equal(np.asarray(a), np.asarray(b))
    other_seed = _compose(_leaf(WORKING), spec, seed=6)[1]
    assert other_seed != first

    neighbour = LeafGeometry("2c", 1, 1, (UNIT,))
    neighbour_spec = {"leaf_id": "2c", "blocks": [{"region": "unit_line", "text": "5"}]}
    canvas = _blank()
    compose.compose_leaf({1: canvas}, DPI, PERSONA, 5, neighbour, neighbour_spec)
    compose.compose_leaf({1: canvas}, DPI, PERSONA, 5, _leaf(WORKING), spec)
    k = DPI / 72.0
    band = (slice(round(290 * k), round(430 * k)), slice(None))
    assert np.array_equal(np.asarray(canvas)[band], np.asarray(a)[band])


def test_a_region_on_the_next_page_draws_on_that_pages_canvas_only():
    on_two = Region("working", 2, WORKING.bbox)
    leaf = LeafGeometry("2b", 2, 2, (on_two,))
    one, two = _blank(), _blank()
    compose.compose_leaf(
        {1: one, 2: two}, DPI, PERSONA, 5, leaf, _spec({"region": "working", "lines": ["x = 3"]})
    )
    assert _ink(one).sum() == 0 and _ink(two).sum() > 0
    with pytest.raises(ValueError, match="page"):
        compose.compose_leaf(
            {1: one}, DPI, PERSONA, 5, leaf, _spec({"region": "working", "lines": ["x"]})
        )


def test_a_line_that_would_land_on_printed_text_is_refused():
    on_the_rule = (210.0, 440.0, 250.0, 452.0)
    with pytest.raises(ValueError, match="printed text"):
        compose.compose_leaf(
            {1: _blank()}, DPI, PERSONA, 5, _leaf(UNIT),
            _spec({"region": "unit_line", "text": "28"}),
            printed={1: [on_the_rule]},
        )  # fmt: skip
    far = (210.0, 300.0, 250.0, 330.0)
    other_page = (210.0, 440.0, 250.0, 452.0)
    compose.compose_leaf(
        {1: _blank()}, DPI, PERSONA, 5, _leaf(UNIT),
        _spec({"region": "unit_line", "text": "28"}),
        printed={1: [far], 2: [other_page]},
    )  # fmt: skip
    with pytest.raises(ValueError, match="printed text"):
        compose.compose_leaf(
            {1: _blank()}, DPI, PERSONA, 5, _leaf(WORKING),
            _spec({"region": "working", "lines": WORK_LINES}),
            printed={1: [(100.0, 330.0, 480.0, 360.0)]},
        )  # fmt: skip


def test_a_wrapped_working_line_pushes_the_next_line_down_by_its_rows():
    big = Region("working", 1, (100.0, 300.0, 480.0, 560.0))
    long = "the force is the change in momentum divided by the time taken " * 2
    canvas, out = _compose(_leaf(big), _spec({"region": "working", "lines": [long, "= 24"]}))
    block = out.blocks[0]
    assert block.rows - 1 >= 2
    rows_of_first = block.rows - 1
    assert block.baselines_pt[1] - block.baselines_pt[0] == pytest.approx(
        rows_of_first * block.pitch_pt
    )
    assert _within(_ink_box(canvas), big.bbox)


def test_rules_that_are_unevenly_spaced_refuse_a_wrapped_line():
    uneven = Region(
        "answer",
        1,
        (100.0, 500.0, 480.0, 577.0),
        ((100.0, 520.0, 480.0), (100.0, 540.0, 480.0), (100.0, 575.0, 480.0)),
    )
    many = "the force is the change in momentum divided by the time taken the force is the change"
    with pytest.raises(ValueError, match="unevenly"):
        _compose(_leaf(uneven), _spec({"region": "answer", "lines": [many]}))
    _compose(_leaf(uneven), _spec({"region": "answer", "lines": ["short", "lines"]}))


def test_writing_that_rises_far_above_a_low_band_does_not_fit():
    low = Region("answer", 1, (200.0, 452.0, 420.0, 452.0), ((200.0, 450.0, 420.0),))
    with pytest.raises(compose.FitError, match="does not fit"):
        _compose(_leaf(low), _spec({"region": "answer", "text": "28"}))


def test_a_unit_is_repeated_only_when_the_text_ends_in_it():
    metres = Region("unit_line", 1, UNIT.bbox, UNIT.lines, printed_unit="m")
    _compose(_leaf(metres), _spec({"region": "unit_line", "text": "5 cm"}))
    with pytest.raises(ValueError, match="printed unit"):
        _compose(_leaf(metres), _spec({"region": "unit_line", "text": "5 m"}))


def test_two_leaves_with_the_same_text_are_drawn_differently():
    pixels = []
    for leaf_id in ("2b", "2c"):
        canvas = _blank()
        leaf = LeafGeometry(leaf_id, 1, 2, (WORKING,))
        spec = {"leaf_id": leaf_id, "blocks": [{"region": "working", "lines": WORK_LINES}]}
        compose.compose_leaf({1: canvas}, DPI, PERSONA, 5, leaf, spec)
        pixels.append(np.asarray(canvas))
    assert not np.array_equal(*pixels)


def test_a_strike_may_not_name_the_same_line_twice():
    with pytest.raises(ValueError, match="twice"):
        _compose(
            _leaf(WORKING),
            _spec(
                {"region": "working", "lines": WORK_LINES},
                strikes=[{"block": 0, "line": 1}, {"block": 0, "line": 1, "kind": "double"}],
            ),
        )


def test_an_answer_region_without_a_rule_is_refused():
    bare = Region("answer", 1, (100.0, 500.0, 480.0, 520.0))
    with pytest.raises(ValueError, match="no rule"):
        _compose(_leaf(bare), _spec({"region": "answer", "text": "x"}))


def test_a_line_that_runs_to_more_rows_than_can_be_measured_does_not_fit():
    tall = Region("working", 1, (100.0, 50.0, 480.0, 780.0))
    with pytest.raises(compose.FitError, match="does not fit"):
        _compose(_leaf(tall), _spec({"region": "working", "lines": ["word " * 400]}))


def test_printed_text_beside_or_below_a_line_does_not_block_it():
    for beside in (
        (100.0, 440.0, 190.0, 452.0),  # a prefix left of the rule
        (330.0, 440.0, 380.0, 452.0),  # printed text right of the ink
        (200.0, 458.0, 420.0, 470.0),  # a line below
        (200.0, 420.0, 420.0, 428.0),  # a line above, clear of the ink
    ):
        compose.compose_leaf(
            {1: _blank()}, DPI, PERSONA, 5, _leaf(UNIT),
            _spec({"region": "unit_line", "text": "28"}),
            printed={1: [beside]},
        )  # fmt: skip


def test_all_three_strike_kinds_are_drawn_across_seeds():
    kinds = set()
    for seed in range(12):
        _, out = _compose(
            _leaf(WORKING),
            _spec({"region": "working", "lines": WORK_LINES}, strikes=[{"block": 0, "line": 0}]),
            seed=seed,
        )
        kinds.add(out.blocks[0].strikes[0][1])
    assert kinds == {"single", "double", "scribble"}


def test_a_word_wider_than_its_line_cannot_wrap_and_does_not_fit():
    word = "9" * 90
    with pytest.raises(compose.FitError, match="does not fit"):
        _compose(_leaf(WORKING), _spec({"region": "working", "lines": [word]}))
    with pytest.raises(compose.FitError, match="does not fit"):
        _compose(_leaf(UNIT), _spec({"region": "unit_line", "text": word}))


# ----------------------------------------------------------------------------- typed refusals


def test_a_fit_refusal_is_a_fit_error_that_is_still_a_value_error():  # N9
    assert issubclass(compose.FitError, ValueError)
    band = Region("working", 1, (100.0, 300.0, 480.0, 340.0))
    with pytest.raises(compose.FitError):
        _compose(_leaf(band), _spec({"region": "working", "lines": WORK_LINES}))


def test_a_collision_whose_text_says_does_not_fit_is_not_a_fit_error():  # N9
    # the message of a collision quotes the student's text, so a reader of messages would take
    # this for a fit refusal; the type tells them apart
    words = "does not fit"
    on_the_rule = (210.0, 440.0, 250.0, 452.0)
    with pytest.raises(ValueError, match="printed text") as caught:
        compose.compose_leaf(
            {1: _blank()}, DPI, PERSONA, 5, _leaf(UNIT),
            _spec({"region": "unit_line", "text": words}),
            printed={1: [on_the_rule]},
        )  # fmt: skip
    assert "does not fit" in str(caught.value)
    assert not isinstance(caught.value, compose.FitError)


# ----------------------------------------------------------------------------- printed figures


def test_a_line_that_would_land_on_a_printed_figure_says_so_and_is_not_a_fit_error():  # M-a
    on_the_rule = (210.0, 440.0, 250.0, 452.0)
    with pytest.raises(ValueError, match="printed figure") as caught:
        compose.compose_leaf(
            {1: _blank()}, DPI, PERSONA, 5, _leaf(UNIT),
            _spec({"region": "unit_line", "text": "28"}),
            figures={1: [on_the_rule]},
        )  # fmt: skip
    assert "printed text" not in str(caught.value)
    assert not isinstance(caught.value, compose.FitError)
    with pytest.raises(ValueError, match="printed figure"):
        compose.compose_leaf(
            {1: _blank()}, DPI, PERSONA, 5, _leaf(WORKING),
            _spec({"region": "working", "lines": WORK_LINES}),
            figures={1: [(100.0, 330.0, 480.0, 360.0)]},
        )  # fmt: skip


def test_a_figure_beside_on_another_page_or_far_from_the_ink_does_not_block_it():  # M-a
    compose.compose_leaf(
        {1: _blank()}, DPI, PERSONA, 5, _leaf(UNIT),
        _spec({"region": "unit_line", "text": "28"}),
        figures={1: [(210.0, 300.0, 250.0, 330.0)], 2: [(210.0, 440.0, 250.0, 452.0)]},
    )  # fmt: skip


def test_text_and_figure_collisions_are_told_apart_when_both_are_there():  # M-a
    box = (210.0, 440.0, 250.0, 452.0)
    with pytest.raises(ValueError, match="printed text"):
        compose.compose_leaf(
            {1: _blank()}, DPI, PERSONA, 5, _leaf(UNIT),
            _spec({"region": "unit_line", "text": "28"}),
            printed={1: [box]}, figures={1: [box]},
        )  # fmt: skip
