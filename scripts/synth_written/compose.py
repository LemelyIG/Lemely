"""Place a response spec's text blocks on the question pages (plan sections 3.4, 3.5).

A block names a region kind and holds handwritten text. Blocks take the leaf's regions of
their kind in order. Working lines get a seeded indent and a seeded pitch; an answer sits on
its printed rule. Each line is measured on a scratch page first, so nothing is inked that
would leave its region, and the renderer's own boxes are what is reported. Graphs, tables and
diagrams are drawn by their own modules, not here.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from scripts.synth_written.hw import render

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from scripts.synth_written.geometry import LeafGeometry, Region
    from scripts.synth_written.hw.persona import WriterPersona

BBox = tuple[float, float, float, float]


class FitError(ValueError):
    """The text is too big for the space it was given, so a caller may carry it on elsewhere.

    Every other refusal (a printed word or figure in the way, a repeated unit, a bad spec) is a
    plain ``ValueError``: telling the two apart by message would misread a collision whose
    message quotes the student's own words.
    """


TEXT_REGIONS = ("working", "answer", "unit_line")
PITCH_PT = (14.0, 18.0)
MAX_INDENT_PT = 12.0
MAX_ANSWER_INDENT_PT = 6.0
_RULE_LIFT_PT = (0.5, 1.5)
_MARGIN_PT = 2.0
_UNEVEN_PT = 2.0
_RISE_SLACK_PT = 8.0  # how far tall writing may rise above a rule's nominal writing band
_CLEAR_PT = 1.5  # printed-text boxes are shrunk by this before the collision test
_PAD_PT = 10.0
_PROBE_ROWS = 12
# purposes of the random streams; each block and line draws from its own
_P_LAYOUT, _P_LINE, _P_STRIKE = range(3)


@dataclass(frozen=True)
class PlacedBlock:
    """One block as inked: its lines, their boxes and baselines (pt), and the layout drawn."""

    region: str
    page: int
    lines: tuple[str, ...]
    line_bboxes: tuple[BBox, ...]
    baselines_pt: tuple[float, ...]
    indents_pt: tuple[float, ...]
    pitch_pt: float
    rows: int
    strikes: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class Composed:
    leaf_id: str
    blocks: tuple[PlacedBlock, ...]


@dataclass(frozen=True)
class _Measured:
    box: BBox  # relative to the baseline origin
    rows: int


def _rng(seed: int, purpose: int, index: int = 0) -> np.random.Generator:
    return np.random.Generator(np.random.PCG64(np.random.SeedSequence([seed, purpose, index])))


def _derive(seed: int, leaf_id: str, block: int, line: int = 0) -> int:
    key = int(hashlib.sha256(leaf_id.encode()).hexdigest()[:8], 16)
    return int(np.random.SeedSequence([seed, key, block, line]).generate_state(1)[0])


def _lines_of(block: Mapping[str, Any]) -> tuple[str, ...]:
    message = "a block needs lines or text (not both), and every line must be non-blank"
    if ("lines" in block) == ("text" in block):
        raise ValueError(message)
    lines = list(block["lines"]) if "lines" in block else [block["text"]]
    if not lines or any(not isinstance(line, str) or not line.strip() for line in lines):
        raise ValueError(message)
    return tuple(lines)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _repeats_unit(text: str, unit: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z]){re.escape(_compact(unit))}$", _compact(text), re.I))


def _lands_on(box: BBox, other: BBox) -> bool:
    return not (
        box[2] <= other[0] + _CLEAR_PT
        or box[0] >= other[2] - _CLEAR_PT
        or box[3] <= other[1] + _CLEAR_PT
        or box[1] >= other[3] - _CLEAR_PT
    )


def _check_clear(box: BBox, printed: Sequence[BBox], figures: Sequence[BBox], text: str) -> None:
    if any(_lands_on(box, p) for p in printed):
        raise ValueError(f"{text[:30]!r} would land on printed text")
    if any(_lands_on(box, f) for f in figures):
        raise ValueError(f"{text[:30]!r} would land on a printed figure")


def _measure(
    dpi: int,
    persona: WriterPersona,
    text: str,
    width_pt: float,
    pitch_pt: float,
    seed: int,
    strikes: Sequence[render.Strike],
) -> _Measured:
    """Where ``text`` would fall, as offsets from its first baseline's left end."""
    base = (_PAD_PT, 2.0 * _PAD_PT + 18.0)
    scratch = Image.new(
        "RGB",
        (
            round((3.0 * width_pt + 400.0) * dpi / 72.0),
            round((base[1] + _PROBE_ROWS * pitch_pt + _PAD_PT) * dpi / 72.0),
        ),
        (255, 255, 255),
    )
    seen = render.render_text(
        scratch, dpi, [text], base, width_pt, persona, seed,
        pitch_pt=pitch_pt, strikes=strikes, wrap=True,
    )  # fmt: skip
    if seen.clipped:
        raise FitError(f"{text[:30]!r} does not fit: it runs to more than {_PROBE_ROWS} rows")
    box = seen.line_bboxes[0]
    return _Measured(
        (box[0] - base[0], box[1] - base[1], box[2] - base[0], box[3] - base[1]),
        len(seen.row_bboxes),
    )


def _ink(
    canvas: Image.Image,
    dpi: int,
    persona: WriterPersona,
    text: str,
    origin: tuple[float, float],
    width_pt: float,
    pitch_pt: float,
    seed: int,
    strikes: Sequence[render.Strike],
) -> BBox:
    result = render.render_text(
        canvas, dpi, [text], origin, width_pt, persona, seed,
        pitch_pt=pitch_pt, strikes=strikes, wrap=True,
    )  # fmt: skip
    return result.line_bboxes[0]


def _strike_for(
    strikes: Mapping[int, str | None], line: int, seed: int
) -> tuple[list[render.Strike], tuple[tuple[int, str], ...]]:
    if line not in strikes:
        return [], ()
    kind = strikes[line]
    if kind is None:
        kind = render.STRIKE_KINDS[
            int(_rng(seed, _P_STRIKE, line).integers(len(render.STRIKE_KINDS)))
        ]
    return [render.Strike(0, kind)], ((line, kind),)  # type: ignore[arg-type]


def _place_working(
    canvas: Image.Image,
    dpi: int,
    persona: WriterPersona,
    seed_of: Sequence[int],
    region: Region,
    lines: tuple[str, ...],
    strikes: Mapping[int, str | None],
    printed: Sequence[BBox],
    figures: Sequence[BBox],
) -> PlacedBlock:
    layout = _rng(seed_of[0], _P_LAYOUT)
    pitch = float(layout.uniform(*PITCH_PT))
    indents = tuple(float(layout.uniform(0.0, MAX_INDENT_PT)) for _ in lines)
    x0, y0, x1, y1 = region.bbox
    boxes: list[BBox] = []
    baselines: list[float] = []
    applied: list[tuple[int, str]] = []
    rows = rows_prev = 0
    baseline = 0.0
    for i, text in enumerate(lines):
        seed = seed_of[i]
        origin_x = x0 + _MARGIN_PT + indents[i]
        width = x1 - _MARGIN_PT - origin_x
        marks, record = _strike_for(strikes, i, seed)
        seen = _measure(dpi, persona, text, width, pitch, seed, marks)
        baseline = y0 + _MARGIN_PT - seen.box[1] if i == 0 else baseline + pitch * rows_prev
        top, bottom = baseline + seen.box[1], baseline + seen.box[3]
        if bottom > y1 or seen.box[2] > width + 1e-6:
            raise FitError(
                f"{text[:30]!r} does not fit the {x1 - x0:.0f} x {y1 - y0:.0f} pt working band"
            )
        _check_clear(
            (origin_x + seen.box[0], top, origin_x + seen.box[2], bottom), printed, figures, text
        )
        boxes.append(
            _ink(canvas, dpi, persona, text, (origin_x, baseline), width, pitch, seed, marks)
        )
        baselines.append(baseline)
        applied.extend(record)
        rows += seen.rows
        rows_prev = seen.rows
    return PlacedBlock(
        "working", region.page, lines, tuple(boxes), tuple(baselines), indents, pitch, rows,
        tuple(applied),
    )  # fmt: skip


def _place_answer(
    canvas: Image.Image,
    dpi: int,
    persona: WriterPersona,
    seed_of: Sequence[int],
    region: Region,
    lines: tuple[str, ...],
    strikes: Mapping[int, str | None],
    printed: Sequence[BBox],
    figures: Sequence[BBox],
) -> PlacedBlock:
    layout = _rng(seed_of[0], _P_LAYOUT)
    indent = float(layout.uniform(0.0, MAX_ANSWER_INDENT_PT))
    lift = float(layout.uniform(*_RULE_LIFT_PT))
    rules = region.lines
    if not rules:
        raise ValueError(f"the {region.kind} region has no rule to write on")
    gaps = np.diff([rule[1] for rule in rules])
    pitch = float(gaps[0]) if len(gaps) else 18.0
    origin_x = rules[0][0] + _MARGIN_PT + indent
    width = min(rule[2] for rule in rules) - origin_x
    boxes: list[BBox] = []
    baselines: list[float] = []
    applied: list[tuple[int, str]] = []
    row = 0
    for i, text in enumerate(lines):
        seed = seed_of[i]
        marks, record = _strike_for(strikes, i, seed)
        seen = _measure(dpi, persona, text, width, pitch, seed, marks)
        if row + seen.rows > len(rules):
            raise FitError(
                f"{text[:30]!r} does not fit: {len(rules)} rule(s), {row + seen.rows} needed"
            )
        spanned = np.diff([rule[1] for rule in rules[row : row + seen.rows]])
        if len(spanned) and float(np.abs(spanned - pitch).max()) > _UNEVEN_PT:
            raise ValueError(f"{text[:30]!r} wraps over rules that are unevenly spaced")
        baseline = rules[row][1] - lift
        top = baseline + seen.box[1]
        if top < region.bbox[1] - _RISE_SLACK_PT or seen.box[2] > width + 1e-6:
            raise FitError(f"{text[:30]!r} does not fit the {width:.0f} pt rule")
        _check_clear(
            (origin_x + seen.box[0], top, origin_x + seen.box[2], baseline + seen.box[3]),
            printed,
            figures,
            text,
        )
        boxes.append(
            _ink(canvas, dpi, persona, text, (origin_x, baseline), width, pitch, seed, marks)
        )
        baselines.append(baseline)
        applied.extend(record)
        row += seen.rows
    return PlacedBlock(
        region.kind, region.page, lines, tuple(boxes), tuple(baselines), (indent,) * len(lines),
        pitch, row, tuple(applied),
    )  # fmt: skip


def _strikes_by_block(
    spec: Mapping[str, Any], block_lines: Sequence[tuple[str, ...]]
) -> list[dict[int, str | None]]:
    by_block: list[dict[int, str | None]] = [{} for _ in block_lines]
    for strike in spec.get("strikes", ()):
        block, line = strike["block"], strike["line"]
        if not 0 <= block < len(block_lines) or not 0 <= line < len(block_lines[block]):
            raise ValueError(f"strike names block {block} line {line}, which does not exist")
        if line in by_block[block]:
            raise ValueError(f"strike names block {block} line {line} twice")
        by_block[block][line] = strike.get("kind")
    return by_block


def compose_leaf(
    canvases: Mapping[int, Image.Image],
    dpi: int,
    persona: WriterPersona,
    seed: int,
    leaf: LeafGeometry,
    spec: Mapping[str, Any],
    *,
    printed: Mapping[int, Sequence[BBox]] | None = None,
    figures: Mapping[int, Sequence[BBox]] | None = None,
) -> Composed:
    """Ink every block of ``spec`` into ``leaf``'s regions, on the canvases in place.

    ``printed`` maps a page to the boxes of its printed text and ``figures`` to those of the
    printed figure parts the leaf must keep clear of; a line that would land on either is
    refused, each with a message of its own. A line too big for its space is a ``FitError``.
    Deterministic in the arguments, and the randomness is keyed by the leaf, so composing one leaf
    never changes how another is drawn. Block errors that do not need the page (regions, units,
    strikes) are raised before anything is inked.
    """
    if spec["leaf_id"] != leaf.leaf_id:
        raise ValueError(f"spec is for leaf {spec['leaf_id']!r}, not {leaf.leaf_id!r}")
    if "pen" in spec and spec["pen"] != persona.pen:
        raise ValueError(f"spec asks for the {spec['pen']} pen but the writer holds {persona.pen}")
    blocks = list(spec["blocks"])
    block_lines = [_lines_of(block) for block in blocks]
    strikes = _strikes_by_block(spec, block_lines)
    taken: dict[str, int] = {}
    chosen: list[Region] = []
    for n, block in enumerate(blocks):
        kind = block["region"]
        if kind not in TEXT_REGIONS:
            raise ValueError(f"{kind!r} is not a text region; use one of {TEXT_REGIONS}")
        matching = [r for r in leaf.regions if r.kind == kind]
        used = taken.get(kind, 0)
        if used >= len(matching):
            raise ValueError(
                f"no region of kind {kind!r} left for block {n} of leaf {leaf.leaf_id}"
            )
        taken[kind] = used + 1
        region = matching[used]
        if region.page not in canvases:
            raise ValueError(f"no canvas for page {region.page}")
        if kind == "unit_line" and region.printed_unit:
            for text in block_lines[n]:
                if _repeats_unit(text, region.printed_unit):
                    raise ValueError(f"{text!r} repeats the printed unit {region.printed_unit!r}")
        chosen.append(region)
    placed = []
    for n, region in enumerate(chosen):
        seed_of = [_derive(seed, leaf.leaf_id, n, i) for i in range(len(block_lines[n]))]
        place = _place_working if region.kind == "working" else _place_answer
        placed.append(
            place(
                canvases[region.page], dpi, persona, seed_of, region, block_lines[n], strikes[n],
                (printed or {}).get(region.page, ()), (figures or {}).get(region.page, ()),
            )
        )  # fmt: skip
    return Composed(leaf.leaf_id, tuple(placed))
