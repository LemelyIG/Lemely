"""Assemble a paper's image-only scan from its response specs (plan T7; sections 3.5, 5.4, 11.3).

A paper is built in one pass: every page of the real question paper is rendered at the capture
profile's resolution, each leaf's response spec is inked into that leaf's regions (text through
``compose``), every page is degraded with the M-ALL profile and the pages are wrapped in a PDF
that has no text layer and no metadata. The scan is named by the bare paper stem and nothing
else is written next to it.

A leaf whose answer is too long for its region carries on in the next region of the same kind when
the geometry named a continuation page for the leaf (``LeafGeometry.continued_to``) and that
region is plain answer space, not a labelled prompt of its own; otherwise the build stops. Only a
``compose.FitError`` ever causes this: any other geometry error stops the build as it is, whatever
words its message holds.
Nothing is ever clipped, a refused leaf leaves neither ink on the pages nor a file on disk, and a
set is built beside its destination and moved in only once every paper is done and checked.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fitz
import numpy as np
from PIL import ImageChops

from scripts.mall_smoke import make_synthetic as m
from scripts.synth_written import award, capture, compose, geometry, sources
from scripts.synth_written.diagrams import Ctx, Drawn
from scripts.synth_written.hw.render import STRIKE_KINDS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

    from PIL import Image

    from scripts.synth_written.geometry import LeafGeometry, Region
    from scripts.synth_written.hw.persona import WriterPersona

    # draws one table, grid or diagram block into its region and reports what it measured
    Painter = Callable[[Ctx, Region, Mapping[str, Any]], Drawn]

BBox = tuple[float, float, float, float]
SCHEMA = "synth-written-paper/1"
DRAWN_REGIONS = ("table", "grid", "diagram")
_SNAPSHOT_PAD_PT = 36.0
_MAX_SPLITS = 8
_P_PAINT = 0x7A
_P_STRIKE_KIND = 0x7B
_PAINT_PAD_PT = 4.0  # how far past its region a painter's ink may reach (pen width, arrow tips)
_FRAME_PAD_PT = 2.0
# A painter's measure must equal the spec's: painters do not round and a JSON round trip is exact,
# so this only forgives the last digits of a sum taken in another order, whatever the unit.
MEASURE_REL_TOL = 1e-9
MEASURE_ABS_TOL = 1e-12

# A dotted answer rule is text in the layer, not print. 0580_w24_qp_23 draws its rules as soft
# hyphens (U+00AD), the character geometry.py already counts as a leader.
_LEADER = re.compile(r"^[.…_\s\xad]+$")


# What the generated set must contain (plan section 1.3), counted over every paper's truth rows.
MINIMUMS: dict[str, int] = {
    "ecf": 30,
    "method_accuracy": 40,
    "drawing": 25,
    "graph": 12,
    "table": 15,
    "chart": 6,
    "blank": 40,
    "crossed_out": 40,
    "paraphrase": 60,
}
_LABELS = {
    "ecf": "follow-through (ECF) leaves",
    "method_accuracy": "M and A point leaves",
    "drawing": "drawing on a diagram",
    "graph": "plot or line on a grid",
    "table": "table filling",
    "chart": "statistical charts",
    "blank": "left empty",
    "crossed_out": "struck out then redone",
    "paraphrase": "own wording, not the scheme's",
}


class AssemblyError(ValueError):
    """The paper cannot be built as asked; nothing is written."""


class CoverageError(AssemblyError):
    """The generated set falls short of a plan minimum."""


@dataclass(frozen=True)
class PaperInput:
    """Everything one paper's build needs, and nothing it must not see (no truth)."""

    stem: str
    qp_pdf: Path
    leaves: Sequence[LeafGeometry]
    specs: Mapping[str, Mapping[str, Any]]
    persona: WriterPersona
    profile: str
    seed: int


@dataclass(frozen=True)
class LeafRecord:
    """Where one leaf's answer was inked.

    ``continued_to`` is the latest page after the leaf's own that carries any of its ink, or
    ``None``, which a leaf with answer space on two pages has by design; ``spilled`` says that an
    answer was too long for its space and was carried on, which is a different thing.
    ``placed`` holds the text blocks as inked (a block that spilled is two entries).
    """

    leaf_id: str
    page: int
    pages: tuple[int, ...]
    continued_to: int | None
    blocks: int
    placed: tuple[compose.PlacedBlock, ...] = ()
    drawn: tuple[dict[str, float], ...] = ()
    spilled: bool = False


@dataclass(frozen=True)
class Assembled:
    stem: str
    path: Path
    pages: int
    sha256: str
    page_records: tuple[dict[str, Any], ...]
    leaves: tuple[LeafRecord, ...]


def printed_boxes(qp_pdf: Path) -> dict[int, list[BBox]]:
    """Boxes of each page's printed words (1-based pages), without dotted answer rules."""
    boxes: dict[int, list[BBox]] = {}
    with fitz.open(qp_pdf) as doc:
        for number in range(1, doc.page_count + 1):
            page = doc[number - 1]
            boxes[number] = [
                (float(w[0]), float(w[1]), float(w[2]), float(w[3]))
                for w in page.get_text("words")
                if not _LEADER.match(str(w[4]))
            ]
    return boxes


def _box(rect: Sequence[float]) -> BBox:
    return (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))


def _is_answer_rule(drawing: Mapping[str, Any], rules: set[tuple[float, float, float]]) -> bool:
    """Whether every part of ``drawing`` is a stroke the geometry stage found as an answer rule.

    A part is judged on its own, by the geometry stage's own test (``_flat_stroke``): a sloping
    line, a tall bar, or a stroke too short to be a rule makes the whole drawing a figure, however
    thin and long its outer box is (two in-line dashes with a gap between them).
    """
    parts = [geometry._flat_stroke(item) for item in drawing["items"]]
    return bool(parts) and all(part in rules for part in parts)


def figure_boxes(qp_pdf: Path) -> dict[int, list[BBox]]:
    """Boxes of each page's printed vector art and images (1-based pages), answer rules aside.

    A drawing is left out when it is an answer rule: ``_is_answer_rule``, with the rules taken
    from the geometry stage's own ``_vector_lines`` at its own length for the page (40% of the
    text width), so a stroke is a rule here exactly when it is one there. A thin stroke that is
    shorter than a rule (an arrow shaft, a dimension line, a short axis) is part of a figure.
    """
    boxes: dict[int, list[BBox]] = {}
    with fitz.open(qp_pdf) as doc:
        for number in range(1, doc.page_count + 1):
            page = doc[number - 1]
            lines = geometry._vector_lines(page, geometry._rule_length(geometry._words(page)))
            rules = {(line.x0, line.x1, line.y) for line in lines}
            found = [
                _box(drawing["rect"])
                for drawing in page.get_drawings()
                if not _is_answer_rule(drawing, rules)
            ]
            found += [_box(info["bbox"]) for info in page.get_image_info()]
            boxes[number] = found
    return boxes


def _is_obstacle(box: BBox, page: int, leaf: LeafGeometry) -> bool:
    """Whether handwriting for ``leaf`` must keep clear of a printed figure part at ``box``."""
    for region in leaf.regions:
        if region.page != page:
            continue
        x0, y0, x1, y1 = region.bbox
        pad = _FRAME_PAD_PT
        if region.kind in DRAWN_REGIONS and (
            box[0] >= x0 - pad and box[1] >= y0 - pad and box[2] <= x1 + pad and box[3] <= y1 + pad
        ):
            return False  # a gridline, table border or part of a diagram the leaf draws into
        if box[0] <= x0 + pad and box[1] <= y0 + pad and box[2] >= x1 - pad and box[3] >= y1 - pad:
            return False  # a frame round the answer space
    return True


def leaf_figures(
    leaf: LeafGeometry, figures: Mapping[int, Sequence[BBox]]
) -> dict[int, list[BBox]]:
    """The printed figure parts ``leaf``'s handwriting must keep clear of, by page.

    Left out: the leaf's own gridlines and table borders, and a frame round its answer space.
    (``figure_boxes`` has already left out the answer rules.)
    """
    return {
        page: [box for box in boxes if _is_obstacle(box, page, leaf)]
        for page, boxes in figures.items()
    }


def _check_leaves(paper: PaperInput) -> None:
    ids = [leaf.leaf_id for leaf in paper.leaves]
    if len(set(ids)) != len(ids):
        raise AssemblyError(f"{paper.stem}: duplicate leaf ids in the geometry")
    for leaf_id in ids:
        if leaf_id not in paper.specs:
            raise AssemblyError(f"{paper.stem}: no response spec for leaf {leaf_id!r}")
    for leaf_id in paper.specs:
        if leaf_id not in ids:
            raise AssemblyError(f"{paper.stem}: no leaf {leaf_id!r} in the geometry")


class _Snapshot:
    """The pixels around a leaf's regions, so a refused attempt can be undone."""

    def __init__(self, canvases: Mapping[int, Image.Image], dpi: int, leaf: LeafGeometry) -> None:
        k = dpi / 72.0
        union: dict[int, list[float]] = {}
        for region in leaf.regions:
            box = union.setdefault(region.page, list(region.bbox))
            box[:] = [
                min(box[0], region.bbox[0]),
                min(box[1], region.bbox[1]),
                max(box[2], region.bbox[2]),
                max(box[3], region.bbox[3]),
            ]
        self._saved: list[tuple[Image.Image, tuple[int, int, int, int], Image.Image]] = []
        for page, box in union.items():
            canvas = canvases.get(page)
            if canvas is None:
                continue
            px = (
                max(int((box[0] - _SNAPSHOT_PAD_PT) * k), 0),
                max(int((box[1] - _SNAPSHOT_PAD_PT) * k), 0),
                min(int((box[2] + _SNAPSHOT_PAD_PT) * k) + 1, canvas.width),
                min(int((box[3] + _SNAPSHOT_PAD_PT) * k) + 1, canvas.height),
            )
            self._saved.append((canvas, px, canvas.crop(px)))

    def restore(self) -> None:
        for canvas, px, crop in self._saved:
            canvas.paste(crop, px[:2])


def _derive(seed: int, leaf_id: str, block: int, purpose: int = _P_PAINT) -> int:
    key = int(hashlib.sha256(leaf_id.encode()).hexdigest()[:8], 16)
    return int(np.random.SeedSequence([seed, key, block, purpose]).generate_state(1)[0])


def _pieces(block: Mapping[str, Any]) -> list[Any] | None:
    """What a block can be cut between: its lines, or the words of its text."""
    if "lines" in block:
        return list(block["lines"])
    if isinstance(block.get("text"), str):
        return list(re.finditer(r"\S+", block["text"]))
    return None


def _cut_block(
    block: Mapping[str, Any], pieces: Sequence[Any], m: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``block`` as its first ``m`` pieces and the rest, each a block of its own."""
    if "lines" in block:
        return {**block, "lines": list(pieces[:m])}, {**block, "lines": list(pieces[m:])}
    text = block["text"]
    return (
        {**block, "text": text[: pieces[m - 1].end()]},
        {**block, "text": text[pieces[m].start() :]},
    )


class _Layout:
    """Ink one leaf's text blocks, moving what does not fit on to the leaf's later pages."""

    def __init__(
        self,
        canvases: dict[int, Image.Image],
        dpi: int,
        paper: PaperInput,
        leaf: LeafGeometry,
        printed: Mapping[int, Sequence[BBox]],
        figures: Mapping[int, Sequence[BBox]],
    ) -> None:
        self.canvases, self.dpi, self.paper, self.leaf = canvases, dpi, paper, leaf
        self.printed, self.figures = printed, figures
        self.snapshot = _Snapshot(canvases, dpi, leaf)
        self.spec = paper.specs[leaf.leaf_id]
        self.spilled = False

    def _compose(
        self, blocks: list[dict[str, Any]], strikes: list[dict[str, Any]]
    ) -> compose.Composed:
        spec = {**self.spec, "blocks": blocks, "strikes": strikes}
        return compose.compose_leaf(
            self.canvases,
            self.dpi,
            self.paper.persona,
            self.paper.seed,
            self.leaf,
            spec,
            printed=self.printed,
            figures=self.figures,
        )

    def _fits(self, blocks: list[dict[str, Any]], strikes: list[dict[str, Any]]) -> bool:
        """Whether ``blocks`` can be inked; the pages are left as they were found.

        Any refusal but a ``compose.FitError`` is a geometry error and is raised, not answered.
        """
        try:
            self._compose(blocks, strikes)
        except compose.FitError:
            return False
        finally:
            self.snapshot.restore()
        return True

    def _first_failing(self, blocks: list[dict[str, Any]], strikes: list[dict[str, Any]]) -> int:
        """Index of the first block whose arrival makes the blocks before it unplaceable."""
        lo, hi = 1, len(blocks)  # the whole list is known to fail, so a prefix of it fails
        while lo < hi:
            mid = (lo + hi) // 2
            if self._fits(blocks[:mid], [s for s in strikes if s["block"] < mid]):
                lo = mid + 1
            else:
                hi = mid
        return lo - 1

    def _spill(
        self, blocks: list[dict[str, Any]], strikes: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
        """Cut the first block that does not fit where it does, carrying the rest on.

        The rest becomes the next block of the same kind, so it takes that kind's next region;
        that region must be a continuation the geometry named for the leaf. A block of ``lines``
        (working) is cut between lines, and a strike goes with its line. A block of ``text``
        (answer, unit line: the only shape the award engine accepts there) is cut between words,
        so both halves hold exactly the words of the whole in order; its one line is struck, or
        not, as a whole, so a strike is carried onto both halves.
        """
        f = self._first_failing(blocks, strikes)
        block = blocks[f]
        kind = block["region"]
        regions = [r for r in self.leaf.regions if r.kind == kind]
        taken = sum(1 for b in blocks[:f] if b["region"] == kind)
        if taken + 1 >= len(regions) or not self._continues(regions[taken], regions[taken + 1]):
            return None
        pieces = _pieces(block)
        if pieces is None or len(pieces) < 2:
            return None

        def cut(m: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            head, tail = _cut_block(block, pieces, m)
            moved: list[dict[str, Any]] = []
            for strike in strikes:
                b, line = strike["block"], strike["line"]
                if b == f and "lines" in block:
                    if line < m:
                        moved.append(dict(strike))
                    else:
                        moved.append({**strike, "block": f + 1, "line": line - m})
                elif b == f:  # one line of text: the strike runs on over the tail, in one style
                    kind = (
                        strike.get("kind")
                        or STRIKE_KINDS[
                            _derive(self.paper.seed, self.leaf.leaf_id, f, _P_STRIKE_KIND)
                            % len(STRIKE_KINDS)
                        ]
                    )
                    moved.extend(
                        ({**strike, "kind": kind}, {**strike, "block": f + 1, "kind": kind})
                    )
                elif b > f:
                    moved.append({**strike, "block": b + 1})
                else:
                    moved.append(dict(strike))
            return [*blocks[:f], head, tail, *blocks[f + 1 :]], moved

        def head_fits(m: int) -> bool:
            cut_blocks, cut_strikes = cut(m)
            return self._fits(cut_blocks[: f + 1], [s for s in cut_strikes if s["block"] <= f])

        if not head_fits(1):
            return None
        lo, hi = 1, len(pieces) - 1  # the largest head that fits, lo always does
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if head_fits(mid):
                lo = mid
            else:
                hi = mid - 1
        return cut(lo)

    def _continues(self, region: Region, later: Region) -> bool:
        """Whether ``later`` is plain answer space the geometry gave this leaf after ``region``.

        A region that carries its own printed prefix or unit is a prompt of the leaf (``b =``),
        and the end of one answer must never be written on it. Nor may an answer run on from a
        region with a printed unit: its end belongs next to that unit, not a page away from it.
        """
        last = self.leaf.continued_to
        return (
            last is not None
            and region.page < later.page <= last
            and region.printed_unit is None
            and later.prefix is None
            and later.printed_unit is None
        )

    def text(self, blocks: list[dict[str, Any]], strikes: list[dict[str, Any]]) -> compose.Composed:
        for _ in range(_MAX_SPLITS + 1):
            try:
                return self._compose(blocks, strikes)
            except ValueError as err:
                self.snapshot.restore()
                if not isinstance(err, compose.FitError):
                    raise
                spilled = self._spill(blocks, strikes)
                if spilled is None:
                    raise
                blocks, strikes = spilled
                self.spilled = True
        raise AssemblyError(f"leaf {self.leaf.leaf_id}: more than {_MAX_SPLITS} spills")


def _plan_drawn(
    paper: PaperInput, leaf: LeafGeometry, blocks: Sequence[Mapping[str, Any]],
    painters: Mapping[str, Painter],
) -> list[tuple[int, Region, Painter]]:  # fmt: skip
    """Each drawn block of ``leaf`` (by its index in ``blocks``) with its region and painter.

    Blocks of one kind take that kind's regions in order, as text blocks do.
    """
    stem, leaf_id = paper.stem, leaf.leaf_id
    plan: list[tuple[int, Region, Painter]] = []
    taken: dict[str, int] = {}
    for i, block in enumerate(blocks):
        kind = block["region"]
        if kind not in DRAWN_REGIONS:
            continue
        if kind not in painters:
            raise AssemblyError(f"{stem}: no painter for a {kind!r} block of leaf {leaf_id}")
        matching = [r for r in leaf.regions if r.kind == kind]
        used = taken.get(kind, 0)
        if used >= len(matching):
            raise AssemblyError(f"{stem} leaf {leaf_id}: no {kind!r} region left for block {i}")
        taken[kind] = used + 1
        plan.append((i, matching[used], painters[kind]))
    return plan


def _painter_ctx(
    paper: PaperInput, dpi: int, canvas: Image.Image, leaf_id: str, block_index: int
) -> Ctx:
    """The context a painter draws block ``block_index`` of ``leaf_id`` in: the build's own seed."""
    return Ctx(canvas, dpi, paper.persona, _derive(paper.seed, leaf_id, block_index))


def painter_measures(
    paper: PaperInput, leaf_id: str, block_index: int, painters: Mapping[str, Painter]
) -> dict[str, float]:
    """What the painter measures for block ``block_index`` of ``leaf_id``, as the build will.

    A drawn block's spec must carry every measure its painter reports, to the digit (see
    ``_require_measures``); take them from here. The painter runs on a render of the page with the
    seed, persona, region and block the build gives it, so what this returns passes that check by
    construction, and a spec built with another paper seed does not. The block is the one already in
    ``paper.specs`` (its own ``measures``, if any, are ignored by the painters).
    """
    leaf = next((lf for lf in paper.leaves if lf.leaf_id == leaf_id), None)
    if leaf is None or leaf_id not in paper.specs:
        raise AssemblyError(f"{paper.stem}: no leaf {leaf_id!r} in the geometry")
    blocks = [dict(block) for block in paper.specs[leaf_id].get("blocks", ())]
    if not 0 <= block_index < len(blocks):
        raise AssemblyError(f"{paper.stem} leaf {leaf_id}: no block {block_index}")
    plan = _plan_drawn(paper, leaf, blocks, painters)
    drawn = {i: (region, painter) for i, region, painter in plan}
    if block_index not in drawn:
        raise AssemblyError(
            f"{paper.stem} leaf {leaf_id}: block {block_index} is a "
            f"{blocks[block_index]['region']!r} block, which is not drawn by a painter"
        )
    region, painter = drawn[block_index]
    dpi = capture.render_dpi(paper.profile)
    with fitz.open(paper.qp_pdf) as doc:
        if not 1 <= region.page <= doc.page_count:
            raise AssemblyError(f"{paper.stem} leaf {leaf_id}: no page {region.page} to draw on")
        canvas = m.render_page(doc[region.page - 1], dpi)
    ctx = _painter_ctx(paper, dpi, canvas, leaf_id, block_index)
    return dict(painter(ctx, region, blocks[block_index]).measures)


def _lay_out(
    canvases: dict[int, Image.Image],
    dpi: int,
    paper: PaperInput,
    leaf: LeafGeometry,
    printed: Mapping[int, Sequence[BBox]],
    figures: Mapping[int, Sequence[BBox]],
    painters: Mapping[str, Painter],
) -> LeafRecord:
    stem, leaf_id = paper.stem, leaf.leaf_id
    spec = paper.specs[leaf_id]
    blocks = [dict(block) for block in spec.get("blocks", ())]
    drawn_at = [i for i, b in enumerate(blocks) if b["region"] in DRAWN_REGIONS]
    text_at = [i for i in range(len(blocks)) if i not in drawn_at]
    renumber = {old: new for new, old in enumerate(text_at)}
    strikes = []
    for strike in spec.get("strikes", ()):
        if not 0 <= strike["block"] < len(blocks):
            raise AssemblyError(
                f"{stem} leaf {leaf_id}: a strike names block {strike['block']}, "
                f"which does not exist"
            )
        if strike["block"] in drawn_at:
            kind = blocks[strike["block"]]["region"]
            raise AssemblyError(f"{stem} leaf {leaf_id}: a strike names a {kind!r} block")
        strikes.append({**strike, "block": renumber.get(strike["block"], strike["block"])})
    plan = _plan_drawn(paper, leaf, blocks, painters)
    for _, region, _ in plan:
        if region.page not in canvases:
            raise AssemblyError(f"{stem} leaf {leaf_id}: no canvas for page {region.page}")
    layout = _Layout(canvases, dpi, paper, leaf, printed, figures)
    try:
        placed = layout.text([blocks[i] for i in text_at], strikes)
        measures: list[dict[str, float]] = []
        for i, region, painter in plan:
            canvas = canvases[region.page]
            ctx = _painter_ctx(paper, dpi, canvas, leaf_id, i)
            before = canvas.copy()
            measured = dict(painter(ctx, region, blocks[i]).measures)
            _require_measures(blocks[i], measured)
            measures.append(measured)
            _require_ink_inside(before, canvas, region, dpi)
    except ValueError as err:
        raise AssemblyError(f"{stem} leaf {leaf_id}: {err}") from err
    pages = sorted({b.page for b in placed.blocks} | {region.page for _, region, _ in plan})
    later = [p for p in pages if p > leaf.page]
    return LeafRecord(
        leaf_id,
        leaf.page,
        tuple(pages),
        max(later) if later else None,
        len(placed.blocks) + len(plan),
        placed.blocks,
        tuple(measures),
        layout.spilled,
    )


def _require_measures(block: Mapping[str, Any], measured: Mapping[str, float]) -> None:
    """Refuse a drawing that does not show the measures its truth was scored on.

    The award engine scores a drawn criterion on the spec block's ``measures``; the painter
    chooses the geometry with a seed of its own, so the two can differ and the scan would then
    contradict its truth row. The painter and the spec must name the same measures and agree on
    each to ``MEASURE_REL_TOL``: the award engine reads a measure a block lacks as "not drawn", so
    a measure only the painter reports would earn a point on the scan that the truth withholds.

    A spec's measures must therefore come from ``painter_measures``, which runs the painter with
    the seed and region this build uses; a spec written from the rubric's keys alone, or taken
    under another paper seed, is refused here.
    """
    scored = block.get("measures") or {}
    for key, want in scored.items():
        if key not in measured:
            raise ValueError(
                f"the {block['region']} painter did not report {key!r}, which the spec has"
            )
        got = measured[key]
        if not math.isclose(got, want, rel_tol=MEASURE_REL_TOL, abs_tol=MEASURE_ABS_TOL):
            raise ValueError(
                f"the {block['region']} painter measured {key} = {got!r}, but the truth was "
                f"scored on {want!r}"
            )
    if extra := sorted(set(measured) - set(scored)):
        raise ValueError(
            f"the {block['region']} painter reported {extra}, which the spec leaves out, so the "
            f"truth was scored without {'it' if len(extra) == 1 else 'them'}"
        )


def _require_ink_inside(before: Image.Image, after: Image.Image, region: Region, dpi: int) -> None:
    """Refuse a painter whose ink reaches beyond its region (plus a small pen allowance)."""
    box = ImageChops.difference(before, after).getbbox()
    if box is None:
        return
    k = 72.0 / dpi
    inked = (box[0] * k, box[1] * k, box[2] * k, box[3] * k)
    x0, y0, x1, y1 = region.bbox
    pad = _PAINT_PAD_PT
    if inked[0] < x0 - pad or inked[1] < y0 - pad or inked[2] > x1 + pad or inked[3] > y1 + pad:
        raise ValueError(
            f"the {region.kind} painter inked outside its region: ink spans "
            f"{[round(v, 1) for v in inked]} pt, the region is {[round(v, 1) for v in region.bbox]}"
        )


def assemble_paper(
    paper: PaperInput, scans_dir: Path, *, painters: Mapping[str, Painter] | None = None
) -> Assembled:
    """Ink ``paper``'s specs on its question paper, degrade, and write ``<stem>.pdf``.

    ``painters`` maps a drawn block's region kind (``table``, ``grid``, ``diagram``) to the
    function that draws it; a spec with such a block and no painter for it is refused.
    """
    target = capture.scan_path(scans_dir, paper.stem)  # also refuses a non-neutral stem
    dpi = capture.render_dpi(paper.profile)  # also refuses an unknown profile
    _check_leaves(paper)
    printed = printed_boxes(paper.qp_pdf)
    figures = figure_boxes(paper.qp_pdf)
    canvases: dict[int, Image.Image] = {}
    sizes: list[tuple[float, float]] = []
    with fitz.open(paper.qp_pdf) as doc:
        for number in range(1, doc.page_count + 1):
            page = doc[number - 1]
            if page.rotation:
                raise AssemblyError(f"{paper.stem}: page {number} is rotated; geometry is not")
            canvases[number] = m.render_page(page, dpi)
            sizes.append((float(page.rect.width), float(page.rect.height)))
    records = [
        _lay_out(canvases, dpi, paper, leaf, printed, leaf_figures(leaf, figures), painters or {})
        for leaf in paper.leaves
    ]
    captured = [
        capture.capture_page(canvases[number], paper.profile, paper.seed, number)
        for number in sorted(canvases)
    ]
    scans_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scans_dir, prefix=".build-") as staging:
        staged = Path(staging) / target.name
        capture.write_scan(captured, sizes, staged)
        verify_scan(staged)  # a scan that fails is never seen at its final name
        digest = sha256_of(staged)
        os.replace(staged, target)
    return Assembled(
        paper.stem,
        target,
        len(captured),
        digest,
        tuple(c.record for c in captured),
        tuple(records),
    )


def verify_scan(path: Path) -> None:
    """Refuse a scan with extractable text or any document metadata."""
    try:
        capture.require_image_only(path)
    except ValueError as err:
        raise AssemblyError(str(err)) from err
    with fitz.open(path) as doc:
        meta = {
            key: value
            for key, value in (doc.metadata or {}).items()
            if key not in ("format", "encryption") and value
        }
        if meta or doc.xref_xml_metadata():
            raise AssemblyError(f"{path.name} carries metadata: {sorted(meta) or 'xmp'}")


# ------------------------------------------------------------------------------ coverage

# Shares of the generated set (plan sections 1, 3.3 and 11, item 2): of all the leaves, at most
# 25% are written by an LLM and at most 3% are of the overflow class (the section 3.3 table says
# "<=3%"). Leaves whose answer is carried on to a later page are "under 3% of leaves" (section
# 1.3), which is stricter: see ``SPILL_SHARE_MAX``.
SHARE_LIMITS: dict[str, float] = {"llm": 0.25, "overflow": 0.03}
SPILL_SHARE_MAX = 0.03  # leaves whose answer had to be carried on to a later page: under this
_SHARE_LABELS = {"llm": "LLM-written answers", "overflow": "the overflow class"}
_SOURCES = ("scripted", "llm")


@dataclass(frozen=True)
class Coverage:
    """How many leaves of each kind the truth rows hold, against what the plan asks.

    ``counts`` holds the rows that count toward a floor. ``ambiguous`` holds, per category, the
    rows that would have counted but were marked ``ambiguous`` (plan section 7: kept in the data,
    out of the headline); they never make up a shortfall.
    """

    counts: Mapping[str, int]
    minimums: Mapping[str, int]
    total: int = 0
    shares: Mapping[str, int] = field(default_factory=dict)
    enforce_shares: bool = True
    ambiguous: Mapping[str, int] = field(default_factory=dict)

    @property
    def shortfalls(self) -> dict[str, tuple[int, int]]:
        """``{category: (have, need)}`` for every minimum not reached."""
        return {
            key: (self.counts[key], floor)
            for key, floor in self.minimums.items()
            if self.counts[key] < floor
        }

    @property
    def share_breaches(self) -> dict[str, tuple[float, float]]:
        """``{share: (have, limit)}`` as fractions of the leaves, for every limit exceeded."""
        if not self.enforce_shares or not self.total:
            return {}
        return {
            key: (self.shares.get(key, 0) / self.total, limit)
            for key, limit in SHARE_LIMITS.items()
            if self.shares.get(key, 0) / self.total > limit
        }

    def table(self) -> str:
        lines = ["leaf coverage against the plan minimums"]
        for key, floor in self.minimums.items():
            state = "SHORT" if self.counts[key] < floor else "ok"
            note = f"  (plan {MINIMUMS[key]})" if floor != MINIMUMS[key] else ""
            held = self.ambiguous.get(key, 0)
            lines.append(
                f"{key:<16} {_LABELS[key]:<32} {self.counts[key]:>4} / {floor:<4} "
                f"{state:<5} {held:>3} ambiguous{note}"
            )
        for key, limit in SHARE_LIMITS.items():
            have = self.shares.get(key, 0) / self.total if self.total else 0.0
            state = "OVER" if key in self.share_breaches else "ok"
            label = f"{key + ' share':<16} {_SHARE_LABELS[key]:<32}"
            note = "" if self.enforce_shares else "  (not enforced)"
            lines.append(f"{label} {have:>5.1%} / max {limit:.0%} {state}{note}")
        return "\n".join(lines)


def _categories(row: Mapping[str, Any]) -> list[str]:
    """The coverage categories one truth row belongs to (a blank leaf only to ``blank``)."""
    if row.get("blank"):
        return ["blank"]
    found = []
    kinds = {point.get("kind") for point in row.get("points", ())}
    if row.get("ft_from"):
        found.append("ecf")
    if {"M", "A"} <= kinds:
        found.append("method_accuracy")
    if row.get("answer_type") in ("drawing", "graph", "table", "chart"):
        found.append(row["answer_type"])
    if row.get("crossed_out"):
        found.append("crossed_out")
    if row.get("class") == "full_paraphrase" or row.get("source") == "llm":
        found.append("paraphrase")
    return found


def check_coverage(
    rows: Iterable[Mapping[str, Any]],
    minimums: Mapping[str, int] | None = None,
    *,
    allow_below_plan: bool = False,
) -> Coverage:
    """Count the leaves of each kind in ``rows`` (truth rows, plan section 7).

    * ``ecf``: the award engine followed an earlier part (``ft_from`` is set);
    * ``method_accuracy``: the rubric has both an M and an A point;
    * ``drawing``, ``graph``, ``table``, ``chart``: the rubric's ``answer_type``;
    * ``blank``: nothing was written, and such a leaf counts as nothing else;
    * ``crossed_out``: something was struck out on an answered leaf;
    * ``paraphrase``: an answered leaf in the student's own words, which is the
      ``full_paraphrase`` class and every LLM-written answer.

    A row marked ``ambiguous`` stays out of every floor (plan section 7: in the data, out of the
    headline) and is counted in ``Coverage.ambiguous`` instead, which the table shows in a column
    of its own. It is still a scan in the set, so ``total`` and the shares count it.

    Every row must say whether its answer was ``scripted`` or ``llm``: a row that does not would
    count as scripted and hide from the LLM share, so it is refused with a ``CoverageError``.

    ``minimums`` overrides single floors and the rest stay at the plan's. A floor below the plan's
    is refused unless ``allow_below_plan`` is set, which only a test of a small fixture does; it
    also waives the shares of the set (LLM-written, overflow), which mean nothing on a few leaves.
    """
    overrides = dict(minimums or {})
    unknown = sorted(set(overrides) - set(MINIMUMS))
    if unknown:
        raise ValueError(f"unknown coverage categories {unknown}; known: {sorted(MINIMUMS)}")
    below = {key: floor for key, floor in overrides.items() if floor < MINIMUMS[key]}
    if below and not allow_below_plan:
        listed = ", ".join(
            f"{key} {floor} < {MINIMUMS[key]}" for key, floor in sorted(below.items())
        )
        raise ValueError(
            f"coverage floors below the plan's: {listed} (allow_below_plan=True waives this)"
        )
    floors = {**MINIMUMS, **overrides}
    counts = dict.fromkeys(MINIMUMS, 0)
    held = dict.fromkeys(MINIMUMS, 0)
    total = llm = overflow = 0
    for row in rows:
        total += 1
        if row.get("source") not in _SOURCES:
            raise CoverageError(
                f"{row.get('paper_id')} leaf {row.get('leaf_id')!r}: the truth row's source is "
                f"{row.get('source')!r}; it must be one of {list(_SOURCES)}, or the LLM share "
                f"cannot be told"
            )
        llm += row.get("source") == "llm"
        overflow += row.get("class") == "overflow"
        tally = held if row.get("ambiguous") else counts
        for category in _categories(row):
            tally[category] += 1
    return Coverage(
        counts,
        floors,
        total,
        {"llm": llm, "overflow": overflow},
        enforce_shares=not allow_below_plan,
        ambiguous=held,
    )


def require_coverage(
    rows: Iterable[Mapping[str, Any]],
    minimums: Mapping[str, int] | None = None,
    *,
    allow_below_plan: bool = False,
) -> Coverage:
    """:func:`check_coverage`, and a ``CoverageError`` naming every shortfall and breached share."""
    report = check_coverage(rows, minimums, allow_below_plan=allow_below_plan)
    problems = [f"{k} {have} < {need}" for k, (have, need) in report.shortfalls.items()]
    problems += [
        f"{k} share {have:.1%} > {limit:.0%}" for k, (have, limit) in report.share_breaches.items()
    ]
    if problems:
        raise CoverageError(f"coverage short of the plan: {'; '.join(problems)}\n{report.table()}")
    return report


def check_spill_share(spilled: int, leaves: int) -> None:
    """Refuse a set in which the plan's share of leaves, or more, carry on to a later page."""
    if leaves and spilled / leaves >= SPILL_SHARE_MAX:
        raise CoverageError(
            f"{spilled} of {leaves} leaves spilled onto a later page "
            f"({spilled / leaves:.1%} >= {SPILL_SHARE_MAX:.0%}; the plan says under that)"
        )


# ------------------------------------------------------------------------------ the set


def render_info(persona: WriterPersona, profile: str, seed: int) -> dict[str, Any]:
    """The ``render`` object of a truth row (plan section 7)."""
    return {
        "writer": persona.name,
        "fonts": [persona.primary_font, persona.secondary_font],
        "pen": persona.pen,
        "profile": profile,
        "seed": seed,
    }


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_scans_dir(scans_dir: Path, stems: Sequence[str]) -> None:
    """The reader's folder holds exactly ``<stem>.pdf`` per paper, each image-only and bare."""
    if not scans_dir.is_dir():
        raise AssemblyError(f"scans dir {scans_dir} does not exist")
    expected = {capture.scan_path(scans_dir, stem).name for stem in stems}
    found = {entry.name for entry in scans_dir.iterdir()}
    if extra := sorted(found - expected):
        raise AssemblyError(f"scans dir holds files that are not neutral scans: {extra}")
    if absent := sorted(expected - found):
        raise AssemblyError(f"scans dir is missing {absent}")
    for name in sorted(expected):
        if not (scans_dir / name).is_file():
            raise AssemblyError(f"scans dir entry {name} is not a file")
        verify_scan(scans_dir / name)


def spec_sha256(spec: Mapping[str, Any]) -> str:
    """The ``spec_sha256`` of a truth row scored on ``spec``: the award engine's own hash.

    A strike's ``kind`` is how the renderer draws it. The award engine refuses the key, so the
    truth was scored on a spec without it, and it is left out here.
    """
    plain = {
        **spec,
        "strikes": [
            {key: value for key, value in dict(strike).items() if key != "kind"}
            for strike in spec.get("strikes", ())
        ],
    }
    model = award.ResponseSpec.model_validate(plain)
    return award._sha256(model.model_dump(mode="json", by_alias=True))


def paper_record(
    done: Assembled, paper: PaperInput, rows: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """One ``papers.json`` entry: the M-ALL manifest fields, the writer, class and mark totals.

    ``continued`` lists the leaves whose answer was carried on to a later page, not the ones with
    answer space on two pages by design.
    """
    return {
        "schema": SCHEMA,
        "paper_id": paper.stem,
        "source_pdf": sources.qp_name(paper.stem),
        "pdf": done.path.name,
        "pages": done.pages,
        "profile": paper.profile,
        "pen": paper.persona.pen,
        "writer": paper.persona.name,
        "fonts": [paper.persona.primary_font, paper.persona.secondary_font],
        "seed": paper.seed,
        "sha256": done.sha256,
        "leaves": len(done.leaves),
        "classes": dict(sorted(Counter(str(row["class"]) for row in rows).items())),
        "marks": {
            "tariff": sum(int(row["tariff"]) for row in rows),
            "official": sum(int(row["official_marks"]) for row in rows),
        },
        "continued": [
            {"leaf_id": r.leaf_id, "page": r.page, "continued_to": r.continued_to}
            for r in done.leaves
            if r.spilled
        ],
        "page_records": list(done.page_records),
    }


def _reject_duplicates(rows: Sequence[Mapping[str, Any]]) -> None:
    """One truth row per leaf: a repeated row would count twice in coverage and in the totals."""
    seen: set[tuple[str, str]] = set()
    for row in rows:
        key = (str(row["paper_id"]), str(row["leaf_id"]))
        if key in seen:
            raise AssemblyError(f"{key[0]}: truth rows name leaf {key[1]!r} twice")
        seen.add(key)


def _check_spec_hash(paper: PaperInput, row: Mapping[str, Any]) -> None:
    """The row must have been scored on the very spec that is inked, or the scan lies about it."""
    leaf_id = str(row["leaf_id"])
    where = f"{paper.stem} leaf {leaf_id!r}"
    spec = paper.specs.get(leaf_id)
    if spec is None:
        raise AssemblyError(f"{where}: no response spec")
    if row.get("spec_sha256") is None:
        raise AssemblyError(f"{where}: the truth row has no spec_sha256")
    try:
        have = spec_sha256(spec)
    except ValueError as err:
        raise AssemblyError(f"{where}: the spec is not a valid response spec: {err}") from err
    if row["spec_sha256"] != have:
        raise AssemblyError(
            f"{where}: the truth row's spec_sha256 is not the spec's, so it was scored on a "
            f"different response than the one inked"
        )


def _match_rows(
    papers: Sequence[PaperInput], rows: Sequence[Mapping[str, Any]]
) -> dict[str, list[Mapping[str, Any]]]:
    by_paper: dict[str, list[Mapping[str, Any]]] = {paper.stem: [] for paper in papers}
    for row in rows:
        if row["paper_id"] not in by_paper:
            raise AssemblyError(f"truth rows for {row['paper_id']!r}, which is not being built")
        by_paper[row["paper_id"]].append(row)
    for paper in papers:
        have = {str(row["leaf_id"]) for row in by_paper[paper.stem]}
        want = {leaf.leaf_id for leaf in paper.leaves}
        for leaf_id in sorted(want - have):
            raise AssemblyError(f"{paper.stem}: no truth row for leaf {leaf_id!r}")
        for leaf_id in sorted(have - want):
            raise AssemblyError(f"{paper.stem}: truth row for leaf {leaf_id!r} has no leaf")
        for row in by_paper[paper.stem]:
            _check_spec_hash(paper, row)
    return by_paper


def _require_clean_target(scans: Path, stems: Sequence[str]) -> None:
    """Refuse an existing ``scans`` that holds anything but these papers' own earlier scans.

    This is the check the finished set would fail anyway, made before anything is rendered or
    moved, so that a refusal leaves the destination exactly as it was.
    """
    if not scans.exists():
        return
    if not scans.is_dir():
        raise AssemblyError(f"scans dir {scans} is not a directory")
    expected = {capture.scan_path(scans, stem).name for stem in stems}
    if extra := sorted(entry.name for entry in scans.iterdir() if entry.name not in expected):
        raise AssemblyError(f"scans dir holds files that are not neutral scans: {extra}")


def build_set(
    out_dir: Path,
    papers: Sequence[PaperInput],
    truth_rows: Iterable[Mapping[str, Any]],
    *,
    painters: Mapping[str, Painter] | None = None,
    minimums: Mapping[str, int] | None = None,
    allow_below_plan: bool = False,
    echo: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """Build every paper's scan under ``out_dir/scans`` and ``out_dir/papers.json``.

    The truth rows are checked first (one per leaf, each scored on the spec that is inked) and
    so is coverage; if the set falls short of a plan figure nothing is rendered or written.
    ``minimums`` may raise single floors; lowering one needs ``allow_below_plan`` (tests only).
    The set is built in a scratch folder inside ``out_dir`` and moved into place when every paper
    is done and checked, so a failure part-way leaves nothing. An existing ``scans`` that holds
    anything but these papers' own earlier scans is refused before any of that, and ``papers.json``
    is the last thing to move. It sits beside the scans, never inside them, because it carries
    class counts and mark totals the reader must not see.
    """
    stems = [paper.stem for paper in papers]
    if repeated := sorted(stem for stem, n in Counter(stems).items() if n > 1):
        raise AssemblyError(f"duplicate paper stems {repeated}: a scan is named by its stem")
    rows = list(truth_rows)
    _reject_duplicates(rows)
    report = check_coverage(rows, minimums, allow_below_plan=allow_below_plan)
    if echo is not None:
        echo(report.table())
    require_coverage(rows, minimums, allow_below_plan=allow_below_plan)
    by_paper = _match_rows(papers, rows)
    scans = out_dir / "scans"
    _require_clean_target(scans, stems)
    out_dir.mkdir(parents=True, exist_ok=True)
    records = []
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".build-") as scratch:
        built = Path(scratch) / "scans"
        done_all = []
        for paper in papers:
            done = assemble_paper(paper, built, painters=painters)
            done_all.append(done)
            records.append(paper_record(done, paper, by_paper[paper.stem]))
        check_scans_dir(built, stems)
        if not allow_below_plan:
            check_spill_share(
                sum(leaf.spilled for done in done_all for leaf in done.leaves),
                sum(len(done.leaves) for done in done_all),
            )
        listing = Path(scratch) / "papers.json"
        listing.write_text(json.dumps(records, indent=1, sort_keys=True) + "\n")
        scans.mkdir(exist_ok=True)
        for stem in stems:
            name = capture.scan_path(built, stem).name
            os.replace(built / name, scans / name)
        os.replace(listing, out_dir / "papers.json")
    check_scans_dir(scans, stems)
    return records
