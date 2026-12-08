"""Per-leaf painter bindings: which painter inks a leaf's drawn block, and where its targets lie.

``assemble`` draws a drawn block with the painter of its region kind (``table``, ``grid``,
``diagram``) and knows nothing of the leaf. This module makes those three painters leaf-aware. A
spec block carries a ``draw`` payload: the name of one of the painters below, the target geometry
the question paper bounds (where the charge is, which data the graph plots, which cells a leaf may
write) and the variant to draw. ``block`` builds that block from the leaf's binding; ``painters``
gives ``assemble`` the three functions that read it.

Every target is in page points and must fit the region the geometry stage gives the leaf: a
painter refuses a region that cannot hold its reach, and ``check_fit`` asks the same of a binding
before any paper is built. A leaf with no binding has no painter and cannot be assembled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from scripts.synth_written import charts, curves, diagrams, graphs, tables
from scripts.synth_written.diagrams import Ctx, Drawn

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from scripts.synth_written.assemble import Painter
    from scripts.synth_written.geometry import Region

Box = tuple[float, float, float, float]

# What each painter draws on, and so which kind of region a binding to it needs.
PAINTER_KINDS: dict[str, str] = {
    "radial_lines": "diagram",
    "graph": "grid",
    "histogram": "grid",
    "cells": "table",
}

# Papers whose geometry cannot be built, so none of their leaves can be assembled yet.
UNASSEMBLABLE: dict[str, str] = {
    "0580_w23_43": (
        "the corpus scheme merges 6b and 6c, so geometry stops at 6b: "
        "bracket tariff 3 != scheme tariff 5"
    ),
}

_CURVES: dict[str, Callable[[Mapping[str, float]], Callable[[float], float]]] = {
    "reciprocal": lambda p: lambda x: p["a"] / (p["b"] - x),
}


class BindingError(ValueError):
    """A leaf has no binding, or a binding does not fit its region."""


@dataclass(frozen=True)
class Binding:
    """One drawn block of one leaf: its painter and the target the paper bounds.

    ``index`` is which of the leaf's regions of this kind the block is drawn in.
    """

    stem: str
    leaf_id: str
    painter: str
    target: Mapping[str, Any] = field(default_factory=dict)
    index: int = 0

    @property
    def region(self) -> str:
        return PAINTER_KINDS[self.painter]


def _cells(*positions: tuple[int, int], after_printed: bool = False) -> dict[str, Any]:
    return {"fill": [list(p) for p in positions], "after_printed": after_printed}


# Targets are read off the question papers (0625 and 0580 pdfs, 595 x 842 pt pages).
BINDINGS: tuple[Binding, ...] = (
    # 0625/43 Fig. 8.1: four field lines round the negative charge (circle centre 297.2, 223.4).
    Binding(
        "0625_s25_43",
        "8a_ii",
        "radial_lines",
        {"centre": [297.15, 223.4], "n": 4, "inner_pt": 11.0, "outer_pt": 52.0},
    ),
    # 0625/61 Table 1.1 follows P = 80 / (50 - x): a curve on the blank 50 x 50 grid.
    Binding(
        "0625_s23_61",
        "1c",
        "graph",
        {
            "xs": [10.2, 23.1, 30.0, 33.8, 36.8],
            "ys": [2.0, 3.0, 4.0, 5.0, 6.0],
            "x": ["x", "cm"],
            "y": ["P", "N"],
            "shape": "curve",
            "curve": {"kind": "reciprocal", "a": 80.0, "b": 50.0},
            "label_cells": [[213.0, 408.0, 383.0, 434.0], [250.0, 82.0, 420.0, 108.0]],
        },
    ),
    # 0625/62 Table 1.1: d against 1/T, a straight line.
    Binding(
        "0625_m21_62",
        "1e",
        "graph",
        {
            "xs": [0.28, 0.44, 0.57, 0.72, 0.88],
            "ys": [20.0, 30.0, 40.0, 50.0, 60.0],
            "x": ["1/T", "1/s"],
            "y": ["d", "cm"],
            "shape": "line",
            "label_cells": [[213.0, 672.0, 383.0, 700.0], [392.0, 346.0, 530.0, 382.0]],
        },
    ),
    # 0580/41 Q3(b): the bar for 10 to 30 minutes, 35 patients, so a density of 1.75.
    Binding("0580_w24_41", "3b", "histogram", {"classes": [[10.0, 30.0, 35.0]]}),
    Binding("0625_s23_61", "2b_i", "cells", _cells((0, 0), (0, 1), after_printed=True)),
    Binding("0625_s23_61", "2b_ii", "cells", _cells(*((r, 0) for r in range(1, 8)))),
    Binding("0625_s25_63", "3b_i", "cells", _cells((1, 1), (1, 2))),
    Binding("0625_s25_63", "3b_ii", "cells", _cells((1, 3), (2, 3), (3, 3))),
    Binding("0625_m21_62", "1d", "cells", _cells((1, 2))),
    Binding("0625_m21_62", "2b", "cells", _cells((1, 0), (1, 1), (1, 2), after_printed=True)),
    Binding("0625_m21_62", "3a", "cells", _cells((1, 1), (1, 2))),
    Binding("0625_m21_62", "3b", "cells", _cells(*((r, c) for r in range(1, 4) for c in (3, 4)))),
)


def binding(stem: str, leaf_id: str, index: int = 0) -> Binding:
    """The binding of block ``index`` of a leaf, or ``BindingError``."""
    for bound in BINDINGS:
        if (bound.stem, bound.leaf_id, bound.index) == (stem, leaf_id, index):
            return bound
    reason = f" ({UNASSEMBLABLE[stem]})" if stem in UNASSEMBLABLE else ""
    raise BindingError(f"no binding for {stem} leaf {leaf_id}{reason}")


def block(
    stem: str,
    leaf_id: str,
    index: int = 0,
    *,
    cells: Sequence[Mapping[str, Any]] | None = None,
    **choices: object,
) -> dict[str, Any]:
    """A spec block that draws the leaf's binding: ``choices`` pick the variant to draw.

    A table block takes its ``cells`` (``{"row", "col", "text"}``) at the block's top level.
    Measures are not set: take them from ``assemble.painter_measures``.
    """
    bound = binding(stem, leaf_id, index)
    drawn: dict[str, Any] = {
        "painter": bound.painter,
        "leaf": leaf_id,
        **bound.target,
        **choices,
    }
    out: dict[str, Any] = {"region": bound.region, "draw": drawn}
    if cells is not None:
        out["cells"] = [dict(cell) for cell in cells]
    return out


# ------------------------------------------------------------------ what a painter reaches


def _grid_box(region: Region) -> Box:
    """The graph paper itself: the region, or the paper inside a region grown for labels."""
    grid = region.grid or {}
    return tuple(grid.get("bbox", region.bbox))  # type: ignore[return-value]


def _hull(*boxes: Box) -> Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _reach_radial(draw: Mapping[str, Any], region: Region) -> Box:
    (cx, cy), r = draw["centre"], float(draw["outer_pt"])
    return (cx - r, cy - r, cx + r, cy + r)


def _reach_graph(draw: Mapping[str, Any], region: Region) -> Box:
    return _hull(_grid_box(region), *(tuple(c) for c in draw.get("label_cells", ())))  # type: ignore[arg-type]


def _reach_histogram(draw: Mapping[str, Any], region: Region) -> Box:
    return _grid_box(region)


def _reach_cells(draw: Mapping[str, Any], region: Region) -> Box:
    return region.bbox


_REACH: dict[str, Callable[[Mapping[str, Any], Region], Box]] = {
    "radial_lines": _reach_radial,
    "graph": _reach_graph,
    "histogram": _reach_histogram,
    "cells": _reach_cells,
}


def _within(region: Region, box: Box, who: str) -> None:
    x0, y0, x1, y1 = region.bbox
    if box[0] < x0 or box[1] < y0 or box[2] > x1 or box[3] > y1:
        raise ValueError(
            f"{who} reaches outside its region: needs {[round(v, 1) for v in box]} pt, "
            f"the region is {[round(v, 1) for v in region.bbox]}"
        )


def check_fit(bound: Binding, region: Region) -> None:
    """Refuse a binding whose reach, or whose cells, the leaf's region does not hold."""
    draw = {"painter": bound.painter, "leaf": bound.leaf_id, **bound.target}
    try:
        _within(region, _REACH[bound.painter](draw, region), f"{bound.painter} for {bound.leaf_id}")
        if bound.painter == "cells":
            _check_cells(draw, region)
    except ValueError as exc:
        raise BindingError(f"{bound.stem}: {exc}") from exc


def _check_cells(draw: Mapping[str, Any], region: Region) -> None:
    grid = region.cells
    if not grid:
        raise ValueError(f"leaf {draw['leaf']} has no table cells to write in")
    for row, col in draw["fill"]:
        if not (0 <= row < len(grid) and 0 <= col < len(grid[row])):
            raise ValueError(f"leaf {draw['leaf']} has no cell ({row}, {col})")
        cell = grid[row][col]
        if not (cell.fillable or (draw.get("after_printed") and cell.text)):
            raise ValueError(f"leaf {draw['leaf']} cell ({row}, {col}) cannot be written in")


# ------------------------------------------------------------------ the painters


def _radial_lines(
    ctx: Ctx, region: Region, draw: Mapping[str, Any], block: Mapping[str, Any]
) -> Drawn:
    _within(region, _reach_radial(draw, region), "radial_lines")
    return diagrams.draw_radial_lines(
        ctx,
        tuple(draw["centre"]),
        int(draw["n"]),
        inner_pt=float(draw["inner_pt"]),
        outer_pt=float(draw["outer_pt"]),
        variant=draw.get("variant", "correct"),
        arrows=draw.get("arrows"),
    )


def _grid_map(
    region: Region, xs: Sequence[float], ys: Sequence[float], scale: str
) -> graphs.GridMap:
    grid = region.grid
    if grid is None:
        raise ValueError("a graph needs graph paper, and the region has none")
    if grid.get("x_axis") and grid.get("y_axis"):
        return graphs.from_axes(_grid_box(region), grid)
    return graphs.choose_scale(_grid_box(region), grid, xs, ys, variant=scale)


def _merge(parts: Sequence[Drawn]) -> Drawn:
    measures: dict[str, float] = {}
    series: dict[str, tuple[float, ...]] = {}
    for part in parts:
        clash = sorted(set(measures) & set(part.measures))
        if clash:
            raise ValueError(f"two parts of one drawing measure {clash}")
        measures.update(part.measures)
        series.update(part.series)
    return Drawn(tuple(s for part in parts for s in part.shapes), measures, series)


def _graph(ctx: Ctx, region: Region, draw: Mapping[str, Any], block: Mapping[str, Any]) -> Drawn:
    _within(region, _reach_graph(draw, region), "graph")
    xs, ys = list(draw["xs"]), list(draw["ys"])
    gm = _grid_map(region, xs, ys, draw.get("scale", "correct"))
    plots = graphs.plot_crosses(ctx, gm, xs, ys, variant=draw.get("plot", "correct"))
    parts = [Drawn((), graphs.scale_measures(gm, xs, ys)), plots]
    # A point plotted two squares off is an anomaly the line rightly passes by: the line is judged
    # on the crosses that are plots of the data, and the misplot costs its own mark (the plots).
    anomalies = {int(i) for i in plots.series["bad_index"]}
    own = [
        shape
        for i in range(len(xs))
        if i not in anomalies
        for shape in plots.shapes[2 * i : 2 * i + 2]
    ]
    if draw.get("shape", "line") == "curve":
        spec = draw["curve"]
        f = _CURVES[spec["kind"]](spec)
        parts.append(
            curves.draw_curve(
                ctx,
                gm,
                f,
                min(xs),
                max(xs),
                variant=draw.get("line", "smooth"),
                crosses=own,
            )
        )
    else:
        parts.append(
            graphs.draw_fit_line(ctx, gm, xs, ys, variant=draw.get("line", "correct"), crosses=own)
        )
    cells = [None if c is None else tuple(c) for c in draw.get("label_cells", (None, None))]
    parts.append(
        graphs.draw_axis_labels(
            ctx,
            gm,
            tuple(draw["x"]),
            tuple(draw["y"]),
            variant=draw.get("labels", "correct"),
            cells=tuple(cells),  # type: ignore[arg-type]
        )
    )
    return _merge(parts)


def _histogram(
    ctx: Ctx, region: Region, draw: Mapping[str, Any], block: Mapping[str, Any]
) -> Drawn:
    gm = graphs.from_axes(_grid_box(region), region.grid or {})
    classes = [(float(lo), float(hi), float(f)) for lo, hi, f in draw["classes"]]
    return charts.draw_histogram(ctx, gm, classes, variant=draw.get("variant", "correct"))


def _write_cells(
    ctx: Ctx, region: Region, draw: Mapping[str, Any], block: Mapping[str, Any]
) -> Drawn:
    allowed = {tuple(p) for p in draw["fill"]}
    entries = []
    for cell in block.get("cells", ()):
        where = (int(cell["row"]), int(cell["col"]))
        if where not in allowed:
            raise ValueError(
                f"leaf {draw['leaf']}: cell {where} is not one of its cells {sorted(allowed)}"
            )
        entries.append((*where, str(cell["text"])))
    if not region.cells:
        raise ValueError(f"leaf {draw['leaf']}: the region has no table cells")
    return tables.write_entries(
        ctx, region.cells, entries, after_printed=bool(draw.get("after_printed"))
    )


_PAINTERS: dict[str, Callable[[Ctx, Region, Mapping[str, Any], Mapping[str, Any]], Drawn]] = {
    "radial_lines": _radial_lines,
    "graph": _graph,
    "histogram": _histogram,
    "cells": _write_cells,
}


def _painter_for(kind: str) -> Painter:
    def paint(ctx: Ctx, region: Region, block: Mapping[str, Any]) -> Drawn:
        draw = block.get("draw")
        if not draw or "painter" not in draw:
            raise ValueError(f"a {kind} block names no painter (its draw.painter)")
        name = draw["painter"]
        if name not in PAINTER_KINDS:
            raise ValueError(f"no painter named {name!r}")
        if PAINTER_KINDS[name] != kind:
            raise ValueError(f"{name!r} draws a {PAINTER_KINDS[name]!r}, not a {kind!r} block")
        return _PAINTERS[name](ctx, region, draw, block)

    return paint


def painters() -> dict[str, Painter]:
    """The ``painters`` map ``assemble`` takes: one dispatcher per drawn region kind."""
    return {kind: _painter_for(kind) for kind in ("diagram", "grid", "table")}
