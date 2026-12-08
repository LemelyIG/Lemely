"""Tables a candidate fills in: headings, column precision, centred handwriting (plan section 6).

``format_column`` and ``heading`` decide the text, correct or with one named error. ``write_cell``
and ``write_table`` ink it into detected cells and measure the placement from the boxes the
renderer reports, never from pixels.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from PIL import Image

from scripts.synth_written import diagrams
from scripts.synth_written.diagrams import Ctx, Drawn
from scripts.synth_written.hw import render

if TYPE_CHECKING:
    from collections.abc import Sequence

    from scripts.synth_written.lattice import Cell

Box = tuple[float, float, float, float]
ColumnVariant = Literal["correct", "inconsistent"]
HeadingStyle = Literal["slash", "brackets", "bare", "no_unit", "reversed"]

CENTRE_JITTER = (0.15, 0.1)  # largest centre offset, as a share of the cell's width and height
_MARGIN_PT = 1.0
_PROBE_ORIGIN_PT = 10.0


@dataclass(frozen=True)
class Column:
    """Formatted entries, their decimal places, and the index of the one off entry (if any)."""

    texts: tuple[str, ...]
    decimal_places: tuple[int, ...]
    bad_index: int | None


def format_column(
    values: Sequence[float], decimal_places: int, *, variant: ColumnVariant, seed: int
) -> Column:
    """Every value to ``decimal_places`` (``correct``), or one entry to one place more or fewer."""
    if variant not in ("correct", "inconsistent"):
        raise ValueError(f"variant must be 'correct' or 'inconsistent', got {variant!r}")
    places = [decimal_places] * len(values)
    bad = None
    if variant == "inconsistent":
        if len(values) < 3:
            raise ValueError("an inconsistent column needs at least three entries")
        rng = diagrams._rng(seed, 9)
        bad = int(rng.integers(len(values)))
        places[bad] = (
            decimal_places + 1 if decimal_places == 0 else decimal_places + int(rng.choice([-1, 1]))
        )
    texts = tuple(f"{v:.{dp}f}" for v, dp in zip(values, places, strict=True))
    return Column(texts, tuple(places), bad)


def heading(quantity: str, unit: str, style: HeadingStyle) -> str:
    """A column or axis heading: ``t / s`` (slash), ``t (s)``, ``t s``, ``t``, or ``s / t``."""
    if style == "slash":
        return f"{quantity} / {unit}"
    if style == "brackets":
        return f"{quantity} ({unit})"
    if style == "bare":
        return f"{quantity} {unit}"
    if style == "no_unit":
        return quantity
    if style == "reversed":
        return f"{unit} / {quantity}"
    raise ValueError(f"style must be a HeadingStyle, got {style!r}")


def write_cell(ctx: Ctx, bbox: Box, text: str, *, index: int = 0) -> Drawn:
    """Ink ``text`` centred in ``bbox`` with a seeded offset; refuse text that does not fit.

    Measures, from the box drawn: ``inside`` (1 if wholly within the cell) and the centre
    offsets ``centre_offset_x`` and ``centre_offset_y`` as shares of the cell's width and height.
    """
    x0, y0, x1, y1 = bbox
    width, height = x1 - x0, y1 - y0
    seed = diagrams._derive(ctx.seed, 600, index)
    rng = diagrams._rng(seed, 10)
    probe = Image.new(
        "RGB",
        (
            round((3 * width + 2 * _PROBE_ORIGIN_PT + 400) * ctx.dpi / 72.0),
            round(3 * height * ctx.dpi / 72.0),
        ),
        (255, 255, 255),
    )
    base = (_PROBE_ORIGIN_PT, 1.6 * height)
    seen = render.render_text(
        probe, ctx.dpi, [text], base, 3 * width + 400, ctx.persona, seed, wrap=False
    ).line_bboxes[0]
    seen_w, seen_h = seen[2] - seen[0], seen[3] - seen[1]
    free_x, free_y = width - seen_w - 2 * _MARGIN_PT, height - seen_h - 2 * _MARGIN_PT
    if free_x < 0 or free_y < 0:
        raise ValueError(f"{text!r} does not fit a {width:.0f} x {height:.0f} pt cell")
    jx = min(CENTRE_JITTER[0] * width, free_x / 2)
    jy = min(CENTRE_JITTER[1] * height, free_y / 2)
    centre = (
        (x0 + x1) / 2 + float(rng.uniform(-jx, jx)),
        (y0 + y1) / 2 + float(rng.uniform(-jy, jy)),
    )
    origin = (
        base[0] + centre[0] - (seen[0] + seen[2]) / 2,
        base[1] + centre[1] - (seen[1] + seen[3]) / 2,
    )
    drawn = render.render_text(
        ctx.canvas, ctx.dpi, [text], origin, width + 400, ctx.persona, seed, wrap=False
    ).line_bboxes[0]
    inside = x0 <= drawn[0] and drawn[2] <= x1 and y0 <= drawn[1] and drawn[3] <= y1
    return Drawn(
        (),
        {
            "inside": 1.0 if inside else 0.0,
            "centre_offset_x": abs((drawn[0] + drawn[2]) / 2 - (x0 + x1) / 2) / width,
            "centre_offset_y": abs((drawn[1] + drawn[3]) / 2 - (y0 + y1) / 2) / height,
        },
    )


_AFTER_PRINT = 0.55  # a heading's unit goes right of this share of the cell, after the print
# A number a candidate writes in a cell, with a unit after it at most: "4.17", "-1.5", "0.8 V".
_NUMERIC = re.compile(
    r"^\s*[+\-\u2212\u2013]?(\d+\.?\d*|\.\d+)(?:\s*[A-Za-z\u03a9\u2126\u00b0\u00b5%].*)?$"
)


def _digits(text: str) -> tuple[str, str] | None:
    """The whole and fractional digit strings of a written number, or ``None`` if it is not one."""
    found = _NUMERIC.match(text)
    if found is None:
        return None
    whole, _, fraction = found.group(1).partition(".")
    return whole, fraction


def significant_figures(text: str) -> int | None:
    """Significant figures of a written number (its digits after the leading zeros), else ``None``.

    The zeros of a whole number count (``20`` is two figures, ``100`` three) and so do those after
    a decimal point (``20.0`` is three): the way a table entry is read for "consistent 2 or 3 s.f.".
    A value of zero has one.
    """
    parts = _digits(text)
    if parts is None:
        return None
    return len((parts[0] + parts[1]).lstrip("0")) or 1


def decimal_places(text: str) -> int | None:
    """Digits after the decimal point of a written number, else ``None``."""
    parts = _digits(text)
    return None if parts is None else len(parts[1])


def _spread(values: Sequence[int]) -> float:
    return float(max(values) - min(values)) if values else 0.0


def write_entries(
    ctx: Ctx,
    cells: Sequence[Sequence[Cell]],
    entries: Sequence[tuple[int, int, str]],
    *,
    after_printed: bool = False,
) -> Drawn:
    """Ink each ``(row, col, text)`` of ``entries`` into its cell; every other cell stays blank.

    A table may be filled in part: only the cells named are written. A heading that is printed
    and waits for its unit (``t /``) is not fillable; with ``after_printed`` its text goes in the
    right of the cell, after the print. Nothing is inked unless every entry can be written.
    """
    n_columns = len(cells[0]) if cells else 0
    seen: set[tuple[int, int]] = set()
    boxes: list[Box] = []
    for r, c, _text in entries:
        if not (0 <= r < len(cells) and 0 <= c < len(cells[r])):
            raise ValueError(f"no cell ({r}, {c})")
        if (r, c) in seen:
            raise ValueError(f"cell ({r}, {c}) is written twice")
        seen.add((r, c))
        cell = cells[r][c]
        x0, y0, x1, y1 = cell.bbox
        if cell.fillable:
            boxes.append(cell.bbox)
        elif after_printed and cell.text:
            boxes.append((x0 + _AFTER_PRINT * (x1 - x0), y0, x1, y1))
        else:
            raise ValueError(f"cell ({r}, {c}) is not fillable")
    results = [
        write_cell(ctx, box, text, index=r * n_columns + c)
        for box, (r, c, text) in zip(boxes, entries, strict=True)
    ]
    sf = [n for _, _, text in entries if (n := significant_figures(text)) is not None]
    dp = [n for _, _, text in entries if (n := decimal_places(text)) is not None]
    return Drawn(
        (),
        {
            "cells_written": float(len(results)),
            "max_centre_offset_x": max(
                (d.measures["centre_offset_x"] for d in results), default=0.0
            ),
            "max_centre_offset_y": max(
                (d.measures["centre_offset_y"] for d in results), default=0.0
            ),
            "sf_min": float(min(sf)) if sf else 0.0,
            "sf_max": float(max(sf)) if sf else 0.0,
            "sf_spread": _spread(sf),
            "dp_spread": _spread(dp),
        },
    )


def write_table(
    ctx: Ctx,
    cells: Sequence[Sequence[Cell]],
    headings: Sequence[str] | None,
    columns: Sequence[Column | Sequence[str]],
) -> Drawn:
    """Write ``headings`` (the first row, if any) then each of ``columns`` down the cells.

    A column is a ``Column`` from ``format_column`` or plain strings. ``inconsistent_entries``
    counts the columns whose ``bad_index`` is set (plain strings never are).

    Every cell written must be ``fillable``; nothing is inked if the shape does not match.
    """
    n_columns = len(cells[0])
    texts = [c.texts if isinstance(c, Column) else tuple(c) for c in columns]
    inconsistent = sum(1 for c in columns if isinstance(c, Column) and c.bad_index is not None)
    if len(texts) != n_columns or (headings is not None and len(headings) != n_columns):
        raise ValueError(f"expected {n_columns} columns")
    first = 0 if headings is None else 1
    if any(len(column) != len(cells) - first for column in texts):
        raise ValueError(f"expected {len(cells) - first} rows below the headings")
    entries = [
        (r, c, text)
        for c in range(n_columns)
        for r, text in (
            ([(0, headings[c])] if headings is not None else [])
            + [(first + i, t) for i, t in enumerate(texts[c])]
        )
    ]
    if not all(cells[r][c].fillable for r, c, _ in entries):
        raise ValueError("every cell written must be fillable")
    results = [
        write_cell(ctx, cells[r][c].bbox, text, index=r * n_columns + c) for r, c, text in entries
    ]
    return Drawn(
        (),
        {
            "cells_written": float(len(results)),
            "inconsistent_entries": float(inconsistent),
            "max_centre_offset_x": max(d.measures["centre_offset_x"] for d in results),
            "max_centre_offset_y": max(d.measures["centre_offset_y"] for d in results),
        },
    )
