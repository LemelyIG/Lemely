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
from scripts.synth_written.hw.persona import make_persona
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
