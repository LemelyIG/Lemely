"""Per-leaf painter bindings: which painter inks a leaf's drawn block, and where its targets lie.

``assemble`` draws a drawn block with the painter of its region kind. ``bindings`` makes those
painters leaf-aware: a spec block names its painter and carries the target geometry the question
paper bounds, and every target must fit the leaf's region. Tests marked ``needs_sources`` run the
real question papers through geometry, assembly and the award engine; they skip without the cache.
"""

from __future__ import annotations

import io
import math
from pathlib import Path

import fitz
import numpy as np
import pytest
from PIL import Image

from scripts.mall_smoke import make_synthetic as m
from scripts.synth_written import assemble, award, bindings, capture, geometry_cli, tables
from scripts.synth_written.diagrams import Ctx
from scripts.synth_written.geometry import LeafGeometry, Region
from scripts.synth_written.hw.persona import make_persona
from scripts.synth_written.lattice import Cell
from scripts.synth_written.sources import qp_name

PERSONA = make_persona("w01", 7)
SOURCES = Path.home() / ".cache" / "lemely-synth" / "sources"
needs_sources = pytest.mark.skipif(
    not (SOURCES / "0625_s25_qp_43.pdf").exists(), reason="the question papers are not cached"
)
DPI = 100
SCAN_DPI = capture.render_dpi("scanner-clean")


def _ctx(seed: int = 5) -> Ctx:
    return Ctx(Image.new("RGB", (900, 1200), (255, 255, 255)), DPI, PERSONA, seed)


def _ink_box(ctx: Ctx) -> tuple[float, float, float, float]:
    ink = np.asarray(ctx.canvas.convert("L")) < 200
    ys, xs = np.nonzero(ink)
    k = 72.0 / ctx.dpi
    return (xs.min() * k, ys.min() * k, (xs.max() + 1) * k, (ys.max() + 1) * k)


# ------------------------------------------------------------------ the registry


def test_a_bound_leaf_names_its_painter_and_region_kind():
    bound = bindings.binding("0625_s25_43", "8a_ii")
    assert (bound.painter, bound.region) == ("radial_lines", "diagram")
    assert bindings.PAINTER_KINDS["radial_lines"] == "diagram"
    with pytest.raises(bindings.BindingError, match="no binding for 0625_s25_43 leaf 5b"):
        bindings.binding("0625_s25_43", "5b")


def test_every_binding_names_a_painter_of_its_own_region_kind():
    assert bindings.BINDINGS
    for bound in bindings.BINDINGS:
        assert bindings.PAINTER_KINDS[bound.painter] == bound.region, bound
    keys = [(b.stem, b.leaf_id, b.index) for b in bindings.BINDINGS]
    assert len(keys) == len(set(keys))


def test_a_block_carries_the_painter_the_target_and_the_variant():
    block = bindings.block("0625_s25_43", "8a_ii", variant="missing", arrows="inward")
    assert block["region"] == "diagram"
    draw = block["draw"]
    assert draw["painter"] == "radial_lines" and draw["n"] == 4
    assert draw["variant"] == "missing" and draw["arrows"] == "inward"
    assert len(draw["centre"]) == 2


def test_the_painters_are_one_per_drawn_region_kind():
    assert set(bindings.painters()) == {"diagram", "grid", "table"}


# ------------------------------------------------------------------ the diagram painter


def _region(box, kind="diagram", **kw):
    return Region(kind, 1, tuple(box), **kw)


def test_the_diagram_painter_draws_the_bound_field_lines_inside_the_region():
    block = bindings.block("0625_s25_43", "8a_ii", variant="correct", arrows="inward")
    centre = block["draw"]["centre"]
    reach = block["draw"]["outer_pt"]
    box = (
        centre[0] - reach - 3,
        centre[1] - reach - 3,
        centre[0] + reach + 3,
        centre[1] + reach + 3,
    )
    ctx = _ctx()
    drawn = bindings.painters()["diagram"](ctx, _region(box), block)
    assert drawn.measures["count"] == 4.0
    assert drawn.measures["inward_fraction"] == 1.0
    ink = _ink_box(ctx)
    assert box[0] - 4 <= ink[0] and ink[2] <= box[2] + 4
    assert box[1] - 4 <= ink[1] and ink[3] <= box[3] + 4
    block = bindings.block("0625_s25_43", "8a_ii", variant="missing", arrows="inward")
    assert bindings.painters()["diagram"](_ctx(), _region(box), block).measures["count"] == 3.0


def test_a_region_that_cannot_hold_the_bound_reach_is_refused():
    block = bindings.block("0625_s25_43", "8a_ii", variant="correct")
    centre = block["draw"]["centre"]
    small = (centre[0] - 20, centre[1] - 20, centre[0] + 20, centre[1] + 20)
    with pytest.raises(ValueError, match=r"radial_lines.*reaches outside"):
        bindings.painters()["diagram"](_ctx(), _region(small), block)


def test_a_block_with_no_painter_or_one_of_another_kind_is_refused():
    with pytest.raises(ValueError, match="names no painter"):
        bindings.painters()["diagram"](_ctx(), _region((0, 0, 300, 300)), {"region": "diagram"})
    wrong = {"region": "diagram", "draw": {"painter": "graph"}}
    with pytest.raises(ValueError, match="'graph' draws a 'grid'"):
        bindings.painters()["diagram"](_ctx(), _region((0, 0, 300, 300)), wrong)


# ------------------------------------------------------------------ the table painter


def _cells(rows: int, cols: int, *, fillable=True) -> tuple[tuple[Cell, ...], ...]:
    return tuple(
        tuple(
            Cell((100.0 + 80 * c, 100.0 + 26 * r, 180.0 + 80 * c, 126.0 + 26 * r), "", fillable)
            for c in range(cols)
        )
        for r in range(rows)
    )


def test_write_entries_inks_only_the_named_cells_and_counts_them():
    cells = _cells(3, 3)
    ctx = _ctx()
    drawn = tables.write_entries(ctx, cells, [(1, 2, "0.28"), (2, 0, "17")])
    assert drawn.measures["cells_written"] == 2.0
    ink = _ink_box(ctx)
    assert ink[1] >= 126 - 1 and ink[0] >= 100 - 1  # nothing in row 0
    assert drawn.measures["max_centre_offset_x"] <= tables.CENTRE_JITTER[0] + 1e-9


def test_write_entries_refuses_a_cell_that_is_not_there_or_not_fillable():
    ctx = _ctx()
    with pytest.raises(ValueError, match=r"no cell \(5, 0\)"):
        tables.write_entries(ctx, _cells(2, 2), [(5, 0, "1")])
    with pytest.raises(ValueError, match=r"cell \(0, 0\) is not fillable"):
        tables.write_entries(ctx, _cells(2, 2, fillable=False), [(0, 0, "1")])
    with pytest.raises(ValueError, match="twice"):
        tables.write_entries(ctx, _cells(2, 2), [(0, 0, "1"), (0, 0, "2")])
    assert not (np.asarray(ctx.canvas.convert("L")) < 200).any()  # nothing was inked


def test_write_entries_writes_after_the_printed_part_of_a_heading_cell():
    printed = (
        (
            Cell((100.0, 100.0, 200.0, 126.0), "t /", False),
            Cell((200.0, 100.0, 300.0, 126.0), "", True),
        ),
    )
    ctx = _ctx()
    drawn = tables.write_entries(ctx, printed, [(0, 0, "s")], after_printed=True)
    assert drawn.measures["cells_written"] == 1.0
    ink = _ink_box(ctx)
    assert ink[0] >= 100 + 0.5 * 100  # right of the print
    with pytest.raises(ValueError, match="not fillable"):
        tables.write_entries(_ctx(), printed, [(0, 0, "s")])


def test_the_table_painter_inks_the_blocks_cells_and_refuses_cells_outside_the_binding():
    cells = _cells(8, 3)
    region = _region((100, 100, 340, 310), "table", cells=cells)
    block = bindings.block("0625_m21_62", "1d", cells=[{"row": 1, "col": 2, "text": "0.28"}])
    assert block["region"] == "table"
    drawn = bindings.painters()["table"](_ctx(), region, block)
    assert drawn.measures["cells_written"] == 1.0
    stray = bindings.block("0625_m21_62", "1d", cells=[{"row": 2, "col": 0, "text": "0.28"}])
    with pytest.raises(ValueError, match=r"1d.*cell \(2, 0\)"):
        bindings.painters()["table"](_ctx(), region, stray)


# ------------------------------------------------------------------ the real question papers

BLANK = {"class": "blank", "blocks": []}


def _paper(stem: str, specs: dict[str, dict], seed: int = 11) -> assemble.PaperInput:
    leaves = geometry_cli.build(stem)
    full = {lf.leaf_id: {"leaf_id": lf.leaf_id, **BLANK} for lf in leaves}
    full.update(specs)
    return assemble.PaperInput(
        stem=stem,
        qp_pdf=_qp(stem),
        leaves=leaves,
        specs=full,
        persona=PERSONA,
        profile="scanner-clean",
        seed=seed,
    )


def _qp(stem: str) -> Path:
    return SOURCES / qp_name(stem)


def _leaf(stem: str, leaf_id: str) -> LeafGeometry:
    return next(lf for lf in geometry_cli.build(stem) if lf.leaf_id == leaf_id)


def _ink_in_region(scan: Path, stem: str, page: int, region: Region) -> int:
    """Pixels of ``scan``'s page that differ from a plain render of the question paper there."""
    with fitz.open(_qp(stem)) as qp, fitz.open(scan) as doc:
        plain = np.asarray(m.render_page(qp[page - 1], SCAN_DPI), dtype=int)
        (xref,) = (image[0] for image in doc[page - 1].get_images())
        jpeg = io.BytesIO(doc.extract_image(xref)["image"])
    shot = np.asarray(Image.open(jpeg).convert("RGB"), dtype=int)
    k = SCAN_DPI / 72.0
    x0, y0, x1, y1 = (round(v * k) for v in region.bbox)
    diff = np.abs(shot - plain).sum(axis=2) > 200
    return int(diff[y0:y1, x0:x1].sum())


@needs_sources
def test_every_binding_fits_the_region_the_geometry_gives_its_leaf():
    for bound in bindings.BINDINGS:
        if not (_qp(bound.stem)).exists():
            continue
        try:
            leaf = _leaf(bound.stem, bound.leaf_id)
        except Exception as exc:  # a paper whose geometry fails has no region to fit
            assert bound.stem in bindings.UNASSEMBLABLE, (bound.stem, repr(exc))
            continue
        regions = [r for r in leaf.regions if r.kind == bound.region]
        assert len(regions) > bound.index, bound
        bindings.check_fit(bound, regions[bound.index])


@needs_sources
def test_the_8a_ii_region_is_big_enough_for_the_field_lines():
    region = _leaf("0625_s25_43", "8a_ii").regions[0]
    x0, y0, x1, y1 = region.bbox
    assert region.kind == "diagram" and (x1 - x0) >= 100 and (y1 - y0) >= 100
    draw = bindings.block("0625_s25_43", "8a_ii")["draw"]
    cx, cy = draw["centre"]
    assert x0 <= cx - draw["outer_pt"] and cx + draw["outer_pt"] <= x1
    assert y0 <= cy - draw["outer_pt"] and cy + draw["outer_pt"] <= y1


_RUBRIC_8A_II = {
    "leaf_id": "8a_ii",
    "tariff": 2,
    "answer_type": "drawing",
    "points": [
        {
            "id": "p1",
            "kind": "B",
            "value": 1,
            "criteria": [{"measure": "count", "min": 4, "max": 4}],
        },
        {
            "id": "p2",
            "kind": "B",
            "value": 1,
            "criteria": [{"measure": "inward_fraction", "min": 1e-6}],
        },
    ],
}


@needs_sources
@pytest.mark.parametrize(
    ("variant", "arrows", "mark"),
    [
        ("correct", "inward", 2),
        ("correct", "outward", 1),
        ("correct", None, 1),
        ("missing", "inward", 1),
        ("missing", None, 0),
        ("uneven", "inward", 2),
    ],
)
def test_8a_ii_is_drawn_on_the_real_page_and_marked_as_the_scheme_says(
    tmp_path: Path, variant, arrows, mark
):
    stem = "0625_s25_43"
    block = bindings.block(stem, "8a_ii", variant=variant, arrows=arrows)
    draft = _paper(stem, {"8a_ii": {"leaf_id": "8a_ii", "class": "full", "blocks": [block]}})
    measures = assemble.painter_measures(draft, "8a_ii", 0, bindings.painters())
    block = {**block, "measures": measures}
    spec = {"leaf_id": "8a_ii", "class": "full", "blocks": [block]}
    assert award.evaluate(_RUBRIC_8A_II, spec).official_marks == mark
    paper = _paper(stem, {"8a_ii": spec})
    built = assemble.assemble_paper(paper, tmp_path, painters=bindings.painters())
    record = next(r for r in built.leaves if r.leaf_id == "8a_ii")
    assert record.drawn == (measures,) and record.page == 11
    assert math.isclose(measures["count"], 4.0 if variant != "missing" else 3.0)
    region = _leaf(stem, "8a_ii").regions[0]
    assert _ink_in_region(built.path, stem, record.page, region) > 400


def _each_drawn_binding():
    return [
        pytest.param(b.stem, b.leaf_id, id=f"{b.stem}-{b.leaf_id}")
        for b in bindings.BINDINGS
        if b.painter != "radial_lines"
    ]


@needs_sources
@pytest.mark.parametrize(("stem", "leaf_id"), _each_drawn_binding())
def test_each_bound_leaf_assembles_on_the_real_page_with_measures_that_match(
    tmp_path: Path, stem: str, leaf_id: str
):
    bound = bindings.binding(stem, leaf_id)
    choices = {}
    if bound.region == "table":
        text = "s" if bound.target.get("after_printed") else "1.5"
        choices["cells"] = [{"row": r, "col": c, "text": text} for r, c in bound.target["fill"]]
    block = bindings.block(stem, leaf_id, **choices)
    spec = {"leaf_id": leaf_id, "class": "full", "blocks": [block]}
    measures = assemble.painter_measures(
        _paper(stem, {leaf_id: spec}), leaf_id, 0, bindings.painters()
    )
    spec = {**spec, "blocks": [{**block, "measures": measures}]}
    built = assemble.assemble_paper(
        _paper(stem, {leaf_id: spec}), tmp_path, painters=bindings.painters()
    )
    record = next(r for r in built.leaves if r.leaf_id == leaf_id)
    assert record.drawn == (measures,)
    region = next(r for r in _leaf(stem, leaf_id).regions if r.kind == bound.region)
    assert _ink_in_region(built.path, stem, region.page, region) > 200
