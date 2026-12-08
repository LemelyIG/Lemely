"""Table writing: headings, column precision, and centred handwriting inside detected cells.

Measured from the boxes the renderer reports having inked, never from pixels.
"""
# ruff: noqa: RUF001 - entries use the minus sign students write

from __future__ import annotations

import dataclasses

import numpy as np
import pytest
from PIL import Image

from scripts.synth_written import tables
from scripts.synth_written.diagrams import Ctx
from scripts.synth_written.hw.persona import make_persona
from scripts.synth_written.lattice import Cell

DPI = 100
SEEDS = range(20)
PX = DPI / 72.0
CELL = (100.0, 100.0, 160.0, 125.0)
VALUES = [12.34, 14.26, 9.0, 20.51, 17.88]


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


def _grid(rows: int, cols: int, *, fillable: bool = True) -> list[list[Cell]]:
    return [
        [
            Cell(
                (100.0 + 60.0 * c, 100.0 + 25.0 * r, 160.0 + 60.0 * c, 125.0 + 25.0 * r),
                "",
                fillable,
            )
            for c in range(cols)
        ]
        for r in range(rows)
    ]


def _dark(ctx: Ctx, box: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = (round(v * PX) for v in box)
    pixels = np.asarray(ctx.canvas)[y0:y1, x0:x1]
    return bool((pixels < 200).any())


def test_a_correct_column_uses_one_decimal_place_throughout():
    for seed in SEEDS:
        column = tables.format_column(VALUES, 1, variant="correct", seed=seed)
        assert column.texts == ("12.3", "14.3", "9.0", "20.5", "17.9")
        assert set(column.decimal_places) == {1}
        assert column.bad_index is None


def test_an_inconsistent_column_has_exactly_one_entry_of_another_precision():
    changed = set()
    for seed in SEEDS:
        column = tables.format_column(VALUES, 1, variant="inconsistent", seed=seed)
        assert column.bad_index is not None
        odd = [i for i, dp in enumerate(column.decimal_places) if dp != 1]
        assert odd == [column.bad_index], seed
        bad = column.bad_index
        assert column.decimal_places[bad] in (0, 2)
        assert column.texts[bad] == f"{VALUES[bad]:.{column.decimal_places[bad]}f}"
        changed.add(bad)
    assert len(changed) > 1


def test_an_inconsistent_whole_number_column_adds_a_decimal_place():
    column = tables.format_column([3.0, 5.0, 8.0], 0, variant="inconsistent", seed=2)
    assert sorted(column.decimal_places) == [0, 0, 1]


def test_an_inconsistent_column_needs_at_least_three_entries():
    with pytest.raises(ValueError, match="three"):
        tables.format_column([1.0, 2.0], 1, variant="inconsistent", seed=1)


def test_unknown_column_variants_are_refused():
    with pytest.raises(ValueError, match="variant"):
        tables.format_column(VALUES, 1, variant="odd", seed=1)  # type: ignore[arg-type]


def test_headings_follow_the_chosen_style():
    assert tables.heading("t", "s", "slash") == "t / s"
    assert tables.heading("t", "s", "brackets") == "t (s)"
    assert tables.heading("t", "s", "bare") == "t s"
    assert tables.heading("t", "s", "no_unit") == "t"
    assert tables.heading("t", "s", "reversed") == "s / t"
    with pytest.raises(ValueError, match="style"):
        tables.heading("t", "s", "loud")  # type: ignore[arg-type]


def test_text_is_centred_in_its_cell_with_jitter():
    xs = set()
    for seed in SEEDS:
        ctx = _ctx(seed)
        drawn = tables.write_cell(ctx, CELL, "12.3")
        assert drawn.measures["inside"] == 1.0, seed
        assert drawn.measures["centre_offset_x"] <= 0.25, seed
        assert drawn.measures["centre_offset_y"] <= 0.3, seed
        xs.add(round(drawn.measures["centre_offset_x"], 3))
        assert _dark(ctx, CELL)
    assert len(xs) > 5


def test_ink_stays_inside_the_cell():
    for seed in SEEDS:
        ctx = _ctx(seed)
        tables.write_cell(ctx, CELL, "20.5")
        outside = np.asarray(ctx.canvas).copy()
        x0, y0, x1, y1 = (round(v * PX) for v in CELL)
        outside[y0 - 1 : y1 + 1, x0 - 1 : x1 + 1] = 255
        assert (outside >= 200).all(), seed


def test_text_in_a_tight_cell_still_lands_wholly_inside_it():
    tight = (100.0, 100.0, 135.0, 125.0)
    for seed in SEEDS:
        drawn = tables.write_cell(_ctx(seed), tight, "12.3")
        assert drawn.measures["inside"] == 1.0, seed


def test_text_that_does_not_fit_the_cell_is_refused_before_any_ink():
    ctx = _ctx(1)
    before = ctx.canvas.tobytes()
    with pytest.raises(ValueError, match="fit"):
        tables.write_cell(ctx, (100.0, 100.0, 110.0, 125.0), "12345.678")
    assert ctx.canvas.tobytes() == before


def test_a_table_writes_its_headings_and_every_column():
    for seed in SEEDS:
        ctx = _ctx(seed)
        cells = _grid(4, 2)
        columns = [["1.2", "3.4", "5.6"], ["10", "20", "30"]]
        drawn = tables.write_table(ctx, cells, ["t / s", "T / C"], columns)
        assert drawn.measures["cells_written"] == 8.0
        assert all(_dark(ctx, c.bbox) for row in cells for c in row), seed


def test_a_table_without_headings_starts_at_its_first_row():
    ctx = _ctx(2)
    cells = _grid(2, 2)
    drawn = tables.write_table(ctx, cells, None, [["1", "2"], ["3", "4"]])
    assert drawn.measures["cells_written"] == 4.0


def test_a_table_refuses_a_mismatched_shape_or_a_printed_cell():
    ctx = _ctx(1)
    with pytest.raises(ValueError, match="columns"):
        tables.write_table(ctx, _grid(3, 2), None, [["1", "2", "3"]])
    with pytest.raises(ValueError, match="rows"):
        tables.write_table(ctx, _grid(3, 2), None, [["1", "2"], ["3", "4"]])
    with pytest.raises(ValueError, match="fillable"):
        tables.write_table(ctx, _grid(2, 2, fillable=False), None, [["1", "2"], ["3", "4"]])


def _columns(variants: tuple[tables.ColumnVariant, ...], seed: int) -> list[tables.Column]:
    return [
        tables.format_column(VALUES[:3], 1, variant=v, seed=seed + 10 * i)
        for i, v in enumerate(variants)
    ]


def test_a_table_of_consistent_columns_reports_no_inconsistent_entries():
    for seed in SEEDS:
        drawn = tables.write_table(
            _ctx(seed), _grid(3, 2), None, _columns(("correct", "correct"), seed)
        )
        assert drawn.measures["inconsistent_entries"] == 0.0, seed


def test_each_inconsistent_column_adds_one_inconsistent_entry():
    for seed in SEEDS:
        one = tables.write_table(
            _ctx(seed), _grid(3, 2), None, _columns(("correct", "inconsistent"), seed)
        )
        both = tables.write_table(
            _ctx(seed), _grid(3, 2), None, _columns(("inconsistent", "inconsistent"), seed)
        )
        assert one.measures["inconsistent_entries"] == 1.0, seed
        assert both.measures["inconsistent_entries"] == 2.0, seed


def test_the_inconsistent_count_comes_from_the_columns_bad_index():
    column = tables.format_column(VALUES[:3], 1, variant="inconsistent", seed=4)
    assert column.bad_index is not None
    cleared = dataclasses.replace(column, bad_index=None)
    marked = tables.write_table(_ctx(4), _grid(3, 1), None, [column])
    unmarked = tables.write_table(_ctx(4), _grid(3, 1), None, [cleared])
    assert marked.measures["inconsistent_entries"] == 1.0
    assert unmarked.measures["inconsistent_entries"] == 0.0


def test_a_table_inks_the_text_of_a_formatted_column():
    ctx = _ctx(3)
    cells = _grid(3, 1)
    column = tables.format_column(VALUES[:3], 1, variant="inconsistent", seed=3)
    drawn = tables.write_table(ctx, cells, None, [column])
    assert drawn.measures["cells_written"] == 3.0
    assert all(_dark(ctx, row[0].bbox) for row in cells)


def test_plain_text_columns_report_no_inconsistent_entries():
    drawn = tables.write_table(_ctx(2), _grid(2, 2), None, [["1", "2"], ["3", "4"]])
    assert drawn.measures["inconsistent_entries"] == 0.0


def test_a_column_with_the_wrong_row_count_is_refused_whatever_its_type():
    column = tables.format_column(VALUES[:3], 1, variant="correct", seed=1)
    with pytest.raises(ValueError, match="rows"):
        tables.write_table(_ctx(1), _grid(2, 1), None, [column])


def test_tables_are_deterministic():
    def run(seed: int) -> bytes:
        ctx = _ctx(seed)
        tables.write_table(ctx, _grid(3, 2), ["t / s", "T / C"], [["1", "2"], ["3", "4"]])
        return ctx.canvas.tobytes()

    assert run(2) == run(2)
    assert run(2) != run(3)


# ----------------------------------------------------- significant figures and decimal places


@pytest.mark.parametrize(
    ("text", "sf", "dp"),
    [
        ("11.1", 3, 1),
        ("20.0", 3, 1),
        ("20", 2, 0),
        ("6.67", 3, 2),
        ("0.28", 2, 2),
        ("0.050", 2, 3),
        ("-1.5", 2, 1),
        ("−2.8", 2, 1),
        ("100", 3, 0),
        ("4.17 A", 3, 2),
        ("s", None, None),
        ("°C", None, None),
        ("t / s", None, None),
        ("", None, None),
    ],
)
def test_significant_figures_and_decimal_places_are_counted_apart(text, sf, dp):
    assert tables.significant_figures(text) == sf
    assert tables.decimal_places(text) == dp


def _entries(*texts: str) -> list[tuple[int, int, str]]:
    return [(1, c, text) for c, text in enumerate(texts)]


@pytest.mark.parametrize(
    ("texts", "sf_min", "sf_max", "sf_spread", "dp_spread"),
    [
        (("11.1", "6.67", "4.17"), 3.0, 3.0, 0.0, 1.0),  # consistent s.f., unequal decimal places
        (("11", "6.7", "4.2"), 2.0, 2.0, 0.0, 1.0),
        (("11.1", "6.7", "4.2"), 2.0, 3.0, 1.0, 0.0),  # equal decimal places, mixed s.f.
        (("20.6", "20.0", "20.0"), 3.0, 3.0, 0.0, 0.0),
        (("s", "°C", "°C"), 0.0, 0.0, 0.0, 0.0),  # no numbers: nothing to be inconsistent
    ],
)
def test_write_entries_measures_significant_figures_separately_from_decimal_places(
    texts, sf_min, sf_max, sf_spread, dp_spread
):
    drawn = tables.write_entries(_ctx(1), _grid(2, 3), _entries(*texts))
    got = drawn.measures
    assert (got["sf_min"], got["sf_max"], got["sf_spread"], got["dp_spread"]) == (
        sf_min,
        sf_max,
        sf_spread,
        dp_spread,
    )
    assert got["cells_written"] == float(len(texts))
