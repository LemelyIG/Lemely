"""The drawing slice's leaves, drawn on the real question papers and marked as the scheme says.

Each row draws a correct or a wrong answer through the binding, the painter and the assembled
page's geometry, takes the painter's own measures and awards them with the leaf's real rubric: the
official mark must be the one the Cambridge mark scheme gives that answer. The rubric YAMLs are not
tracked (they wait for the rubric migration) and the question papers live in the local cache, so a
row skips when either is missing.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import pytest

from scripts.synth_written import assemble, award, bindings, geometry_cli, rubrics
from scripts.synth_written.hw import render
from scripts.synth_written.hw.persona import make_persona
from scripts.synth_written.hw.strokes import UnsupportedCharacterError
from scripts.synth_written.sources import qp_name

SOURCES = Path.home() / ".cache" / "lemely-synth" / "sources"
PERSONA = make_persona("w01", 7)
SEED = 11


def _needs(stem: str) -> None:
    if not (rubrics.DATA_DIR / f"{stem}.yaml").exists():
        pytest.skip(f"no rubric file for {stem} (untracked until the rubric migration)")
    if not (SOURCES / qp_name(stem)).exists():
        pytest.skip(f"question paper for {stem} is not cached")


@cache
def _leaves(stem: str):
    return geometry_cli.build(stem)


@cache
def _rubric(stem: str, leaf_id: str) -> award.Rubric:
    return next(r for r in rubrics.load_rubrics(stem) if r.leaf_id == leaf_id)


def _paper(stem: str, leaf_id: str, blocks: list[dict[str, Any]]) -> assemble.PaperInput:
    leaves = _leaves(stem)
    specs = {lf.leaf_id: {"leaf_id": lf.leaf_id, "class": "blank", "blocks": []} for lf in leaves}
    specs[leaf_id] = {"leaf_id": leaf_id, "class": "full", "blocks": blocks}
    return assemble.PaperInput(
        stem, SOURCES / qp_name(stem), leaves, specs, PERSONA, "scanner-clean", SEED
    )


def mark(stem: str, leaf_id: str, *blocks: dict[str, Any]) -> int:
    """The official mark of ``blocks`` drawn on ``leaf_id``, measured by the painters first."""
    _needs(stem)
    draft = list(blocks)
    measured = []
    for index, block in enumerate(draft):
        if "draw" in block:
            got = assemble.painter_measures(
                _paper(stem, leaf_id, draft), leaf_id, index, bindings.painters()
            )
            block = {**block, "measures": got}
        measured.append(block)
    spec = {"leaf_id": leaf_id, "class": "full", "blocks": measured}
    return award.evaluate(_rubric(stem, leaf_id), spec).official_marks


def table(stem: str, leaf_id: str, cells: dict[tuple[int, int], str]) -> int:
    entries = [{"row": r, "col": c, "text": t} for (r, c), t in cells.items()]
    return mark(stem, leaf_id, bindings.block(stem, leaf_id, cells=entries))


S61, S63, M62 = "0625_s23_61", "0625_s25_63", "0625_m21_62"

TABLE_CASES: list[tuple[str, str, dict[tuple[int, int], str], int]] = [
    # 0625/61 2b(i): "s, °C" (one mark, both units, each under its own heading)
    (S61, "2b_i", {(0, 0): "s", (0, 1): "°C"}, 1),
    (S61, "2b_i", {(0, 0): "s"}, 0),
    (S61, "2b_i", {(0, 1): "°C"}, 0),
    (S61, "2b_i", {(0, 0): "°C", (0, 1): "s"}, 0),  # units under the wrong headings
    # 0625/61 2b(ii): 0, 30, 60, 90, 120, 150, 180
    (S61, "2b_ii", {(i, 0): str(30 * (i - 1)) for i in range(1, 8)}, 1),
    (S61, "2b_ii", {**{(i, 0): str(30 * (i - 1)) for i in range(1, 7)}, (7, 0): "170"}, 0),
    (
        S61,
        "2b_ii",
        {**{(i, 0): str(30 * (i - 1)) for i in range(3, 8)}, (1, 0): "30", (2, 0): "0"},
        0,
    ),
    (S61, "2b_ii", {(i, 0): str(30 * (i - 1)) for i in range(1, 7)}, 0),  # the last row missing
    # 0625/63 3b(i): V = 0.8 V, I = 0.56 A
    (S63, "3b_i", {(1, 1): "0.8", (1, 2): "0.56"}, 2),
    (S63, "3b_i", {(1, 1): "0.6", (1, 2): "0.56"}, 1),
    (S63, "3b_i", {(1, 1): "0.8"}, 1),
    (S63, "3b_i", {(1, 1): "0.56", (1, 2): "0.8"}, 0),  # V and I swapped
    # 0625/63 3b(ii): R = 1.43, 3.04, 6.21
    (S63, "3b_ii", {(1, 3): "1.43", (2, 3): "3.04", (3, 3): "6.21"}, 1),
    (S63, "3b_ii", {(1, 3): "1.43", (2, 3): "3.04", (3, 3): "3.10"}, 0),
    (S63, "3b_ii", {(1, 3): "3.04", (2, 3): "1.43", (3, 3): "6.21"}, 0),  # rows swapped
    (S63, "3b_ii", {(1, 3): "1.43", (2, 3): "3.04"}, 0),
    # 0625/62 1d: 1/T = 0.28
    (M62, "1d", {(1, 2): "0.28"}, 1),
    (M62, "1d", {(1, 2): "0.280"}, 1),
    (M62, "1d", {(1, 2): "3.57"}, 0),
    (M62, "1d", {(1, 2): "0.06"}, 0),
    # 0625/62 2b: s, °C, °C
    (M62, "2b", {(1, 0): "s", (1, 1): "°C", (1, 2): "°C"}, 1),
    (M62, "2b", {(1, 0): "s", (1, 1): "°C"}, 0),  # the second °C missing
    (M62, "2b", {(1, 0): "°C", (1, 1): "s", (1, 2): "°C"}, 0),
    # 0625/62 3a: I = 0.18 A, VR = 3.7 V
    (M62, "3a", {(1, 1): "0.18", (1, 2): "3.7"}, 2),
    (M62, "3a", {(1, 1): "0.18", (1, 2): "3.1"}, 1),
    (M62, "3a", {(1, 1): "3.7", (1, 2): "0.18"}, 0),  # swapped
]

# 0625/62 3b: RL and RR calculated correctly (1), all in consistent 2 or 3 significant figures (1)
RL_RR = [(1, 3), (1, 4), (2, 3), (2, 4), (3, 3), (3, 4)]


def _six(*texts: str) -> dict[tuple[int, int], str]:
    return dict(zip(RL_RR, texts, strict=True))


TABLE_CASES += [
    (M62, "3b", _six("11.1", "20.6", "6.67", "20.0", "4.17", "20.0"), 2),  # 3 s.f., d.p. differ
    (M62, "3b", _six("11", "21", "6.7", "20", "4.2", "20"), 2),  # 2 s.f.
    (M62, "3b", _six("11.1", "20.6", "5.67", "20.0", "4.17", "20.0"), 1),  # RL row 2 wrong
    (M62, "3b", _six("11.1", "20.6", "6.7", "20.0", "4.2", "20.0"), 1),  # d.p. alike, s.f. mixed
    (M62, "3b", _six("11.11", "20.56", "6.667", "20.00", "4.167", "20.00"), 1),  # 4 s.f.
    (M62, "3b", _six("20.6", "11.1", "20.0", "6.67", "20.0", "4.17"), 1),  # swapped: s.f. alone
    (M62, "3b", {(1, 3): "11.1", (2, 3): "6.67", (3, 3): "4.17"}, 0),  # RR left blank
]


@pytest.mark.parametrize(
    ("stem", "leaf_id", "cells", "expected"),
    [pytest.param(*row, id=f"{row[0]}-{row[1]}-{i}") for i, row in enumerate(TABLE_CASES)],
)
def test_table_leaves_give_the_mark_the_scheme_gives(stem, leaf_id, cells, expected):
    assert table(stem, leaf_id, cells) == expected


# ------------------------------------------------------------------------------------ graphs


def graph(stem: str, leaf_id: str, **choices: object) -> int:
    return mark(stem, leaf_id, bindings.block(stem, leaf_id, **choices))


# Each row is one named fault drawn on an otherwise correct graph; the scheme gives one mark for
# each of: axes labelled with quantity and unit, scales, plots, a well-judged thin line.
LABEL_FAULTS = ("reversed", "no_unit", "missing", "x_missing", "y_missing")

GRAPH_CASES: list[tuple[str, str, dict[str, object], int]] = [
    # 0625/61 1c: P against x, a curve (P = 80 / (50 - x)); the best-fit "line" is a smooth curve
    (S61, "1c", {}, 4),
    *((S61, "1c", {"labels": v}, 3) for v in LABEL_FAULTS),
    (S61, "1c", {"labels": "reversed", "plot": "offset"}, 2),
    (S61, "1c", {"scale": "awkward"}, 3),
    (S61, "1c", {"scale": "small"}, 3),
    (S61, "1c", {"plot": "offset"}, 3),  # a misplot costs the plots, not the line that ignores it
    (S61, "1c", {"line": "thick"}, 3),
    (S61, "1c", {"line": "sag"}, 3),
    (S61, "1c", {"shape": "line", "line": "correct"}, 3),  # a straight line on curved data
    (S61, "1c", {"shape": "line", "line": "through_origin"}, 3),
    (S61, "1c", {"shape": "line", "line": "broken"}, 3),
    # 0625/62 1e: d against 1/T, a straight line
    (M62, "1e", {}, 4),
    *((M62, "1e", {"labels": v}, 3) for v in LABEL_FAULTS),
    (M62, "1e", {"scale": "awkward"}, 3),
    (M62, "1e", {"scale": "small"}, 3),
    (M62, "1e", {"plot": "offset"}, 3),
    (M62, "1e", {"line": "dot_to_dot"}, 3),
    (M62, "1e", {"line": "thick"}, 3),
    (M62, "1e", {"line": "through_origin"}, 3),  # forced through the axes' crossing: 8 squares off
]


@pytest.mark.parametrize(
    ("stem", "leaf_id", "choices", "expected"),
    [pytest.param(*row, id=f"{row[0]}-{row[1]}-{i}") for i, row in enumerate(GRAPH_CASES)],
)
def test_graph_leaves_give_the_mark_the_scheme_gives(stem, leaf_id, choices, expected):
    assert graph(stem, leaf_id, **choices) == expected


# ---------------------------------------------------------------------------------- histograms

W41, W43 = "0580_w24_41", "0580_w23_43"


def hist(variant: str, *working: str) -> int:
    """0580/41 3b: the bar for 10 to 30 minutes (frequency density 1.75), and any working."""
    blocks = [bindings.block(W41, "3b", variant=variant)]
    if working:
        blocks.append({"region": "working", "lines": list(working)})
    return mark(W41, "3b", *blocks)


# The scheme: a bar to height 1.75 earns all 4 marks; B3 for 1.75 written; after 0 scored, SC1 for a
# bar of the right width with a height between 1.7 and 1.8.
HIST_CASES: list[tuple[str, tuple[str, ...], int]] = [
    ("correct", (), 4),
    ("under", (), 0),
    ("over", (), 0),
    ("wrong_width", (), 0),
    ("near_height", (), 1),  # SC1: right width, height within a small square of 1.75
    ("correct", ("1.75",), 4),
    ("under", ("1.75",), 3),  # B3 for the height written, whatever was drawn
    ("wrong_width", ("1.75",), 3),
    ("near_height", ("1.75",), 3),  # the main scheme beats the special case
]


@pytest.mark.parametrize(
    ("variant", "working", "expected"),
    [pytest.param(*row, id=f"{row[0]}-{'-'.join(row[1]) or 'bar'}") for row in HIST_CASES],
)
def test_the_histogram_leaf_gives_the_mark_the_scheme_gives(variant, working, expected):
    assert hist(variant, *working) == expected


# 0580/43 5a: 28 and 45 in the table (B1 each), the histogram (B1 for each correct bar, up to
# B3), and "if 0 scored, SC1 for two of FD 3.8, 1.9 or 0.6". The leaf's table is in a paper whose
# geometry the corpus scheme blocks, so these rows award hand-written specs.

BARS_OK = {"max_height_error_squares": 0.2, "max_edge_error_squares": 0.1, "bad_bars": 0.0}


def five_a(*, table=(), fds=(), bad_bars: float | None = None) -> int:
    _needs(W43)
    blocks: list[dict[str, Any]] = []
    if table:
        blocks.append({"region": "table", "lines": list(table)})
    if fds:
        blocks.append({"region": "working", "lines": list(fds)})
    if bad_bars is not None:
        blocks.append({"region": "grid", "measures": {**BARS_OK, "bad_bars": bad_bars}})
    spec = {"leaf_id": "5a", "class": "full", "blocks": blocks}
    return award.evaluate(_rubric(W43, "5a"), spec).official_marks


FIVE_A_CASES = [
    (dict(table=("28", "45")), 2),
    (dict(table=("28", "45"), bad_bars=0.0), 5),
    (dict(table=("28", "45"), bad_bars=1.0), 4),
    (dict(table=("28", "45"), bad_bars=2.0), 3),
    (dict(table=("28", "45"), bad_bars=3.0), 2),
    (dict(fds=("3.8", "1.9")), 1),  # nothing else scored: the special case applies
    (dict(fds=("3.8", "0.6"), bad_bars=3.0), 1),
    (dict(fds=("3.8",)), 0),  # one of the two figures it needs
    (dict(table=("28", "45"), fds=("3.8", "1.9")), 2),  # SC1 never adds to the table marks
    (dict(table=("28",), fds=("3.8", "1.9", "0.6")), 1),
    (dict(fds=("3.8", "1.9"), bad_bars=1.0), 2),  # a bar's own marks stand and SC1 is withheld
]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [pytest.param(*row, id=f"5a-{i}") for i, row in enumerate(FIVE_A_CASES)],
)
def test_5a_special_case_applies_only_after_zero_is_scored(answer, expected):
    assert five_a(**answer) == expected


# --- the hand cannot draw every character: a leaf must never be written with one it lacks

CELL_LEAVES = [(b.stem, b.leaf_id) for b in bindings.BINDINGS if b.painter == "cells"]


def _drawable(text: str) -> bool:
    from PIL import Image

    canvas = Image.new("RGB", (600, 120), (255, 255, 255))
    try:
        render.render_text(canvas, 100, [text], (10.0, 60.0), 500.0, PERSONA, SEED, wrap=False)
    except UnsupportedCharacterError:
        return False
    return True


def test_the_hand_refuses_a_character_it_has_no_glyph_for_and_never_draws_a_blank():
    # theta has neither a font glyph nor a stroke primitive: a heading "θ / °C" cannot be inked
    assert _drawable("°C")
    assert not _drawable("θ / °C")
    with pytest.raises(UnsupportedCharacterError):
        table(S61, "2b_i", {(0, 0): "s", (0, 1): "θ / °C"})


@pytest.mark.parametrize(
    ("stem", "leaf_id"), CELL_LEAVES, ids=[f"{s}-{lf}" for s, lf in CELL_LEAVES]
)
def test_every_point_of_a_cell_leaf_has_a_form_the_hand_can_draw(stem, leaf_id):
    _needs(stem)
    for point in _rubric(stem, leaf_id).points:
        if not point.evidence_any:  # a criteria point is read off measures, not written
            continue
        forms = [f for f in point.evidence_any if "{" not in f]
        assert forms, f"{stem} {leaf_id} {point.id} has no literal form to write"
        assert any(_drawable(f) for f in forms), (
            f"{stem} {leaf_id} {point.id}: no evidence form can be drawn, so none can earn it"
        )
