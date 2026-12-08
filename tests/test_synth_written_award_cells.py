"""A table value scores only in the cell the scheme puts it in (cert gap G7).

A ``table`` block names its filled cells (``row``, ``col``, ``text``); a point with a ``cell`` reads
that cell alone. A value in another cell, a value repeated in two cells, and a table filled in
part are each told apart, which a set of lines cannot do.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from scripts.synth_written import award, rubrics


def _b(pid: str, value: int, cell: tuple[int, int], *forms: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": pid,
        "kind": extra.pop("kind", "B"),
        "value": value,
        "evidence_any": list(forms),
        "cell": list(cell),
        **extra,
    }


def _rubric(*points: dict[str, Any], tariff: int) -> dict[str, Any]:
    return {"leaf_id": "3b_i", "tariff": tariff, "answer_type": "table", "points": list(points)}


def _table(*cells: tuple[int, int, str], **fields: Any) -> dict[str, Any]:
    block = {
        "region": "table",
        "cells": [{"row": r, "col": c, "text": t} for r, c, t in cells],
        **fields,
    }
    return {"leaf_id": "3b_i", "class": "test", "blocks": [block]}


def _marks(rubric: dict[str, Any], spec: dict[str, Any]) -> int:
    return award.evaluate(rubric, spec).official_marks


VI = _rubric(_b("p1", 1, (1, 1), "0.8", "0.80"), _b("p2", 1, (1, 2), "0.56"), tariff=2)


@pytest.mark.parametrize(
    ("cells", "awards"),
    [
        (((1, 1, "0.8"), (1, 2, "0.56")), {"p1": True, "p2": True}),
        (((1, 1, "0.80"), (1, 2, "0.56")), {"p1": True, "p2": True}),
        (((1, 1, "0.56"), (1, 2, "0.8")), {"p1": False, "p2": False}),  # swapped
        (((1, 1, "0.8"), (1, 2, "0.8")), {"p1": True, "p2": False}),
        (((1, 1, "0.8"),), {"p1": True, "p2": False}),  # filled in part
        (((1, 2, "0.56"),), {"p1": False, "p2": True}),
        (
            ((2, 1, "0.8"), (2, 2, "0.56")),
            {"p1": False, "p2": False},
        ),  # the right values, a row off
    ],
)
def test_a_value_scores_only_in_its_own_cell(cells, awards):
    result = award.evaluate(VI, _table(*cells))
    assert result.awards == awards
    assert result.official_marks == sum(awards.values())


def test_a_table_filled_in_nowhere_scores_nothing():
    assert _marks(VI, _table()) == 0  # a blank table
    assert award.evaluate(VI, _table()).blank


def test_a_cell_points_reason_names_the_cell():
    result = award.evaluate(VI, _table((1, 1, "0.56"), (1, 2, "0.8")))
    assert "(1, 1)" in result.reasons["p1"]
    assert "(1, 2)" in result.reasons["p2"]
    empty = award.evaluate(VI, _table((1, 2, "0.56")))
    assert empty.reasons["p1"] == "nothing written in cell (1, 1)"


# One unit heading repeated in two cells: the second must be written too (0625_m21_62 2b).
UNITS = _rubric(
    _b("x1", 0, (1, 0), "s", "t / s"),
    _b("x2", 0, (1, 1), "°C", "θ / °C"),
    _b("p1", 1, (1, 2), "°C", "θ / °C", kind="dep", depends_on=["x1", "x2"]),
    tariff=1,
)


@pytest.mark.parametrize(
    ("cells", "mark"),
    [
        (((1, 0, "s"), (1, 1, "°C"), (1, 2, "°C")), 1),
        (((1, 0, "s"), (1, 1, "°C")), 0),  # the second °C missing
        (((1, 0, "s"), (1, 2, "°C")), 0),
        (((1, 0, "°C"), (1, 1, "s"), (1, 2, "°C")), 0),  # units in the wrong columns
        (((1, 0, "s"), (1, 1, "s"), (1, 2, "°C")), 0),
    ],
)
def test_a_value_the_table_repeats_is_needed_in_every_cell(cells, mark):
    assert _marks(UNITS, _table(*cells)) == mark


def test_a_contradiction_counts_only_in_the_cell_of_its_point():
    rubric = _rubric(
        _b("p1", 1, (1, 1), "0.8", contradicts_any=["8"]),
        _b("p2", 1, (1, 2), "0.56"),
        tariff=2,
    )
    ok = award.evaluate(rubric, _table((1, 1, "0.8"), (1, 2, "8")))
    assert ok.awards == {"p1": True, "p2": False}
    bad = award.evaluate(rubric, _table((1, 1, "8"), (1, 2, "0.56")))
    assert bad.awards == {"p1": False, "p2": True}


def test_points_without_a_cell_still_read_the_tables_lines():
    rubric = _rubric({"id": "p1", "kind": "B", "value": 1, "evidence_any": ["0.56"]}, tariff=1)
    assert _marks(rubric, _table((3, 3, "0.56"))) == 1
    legacy = {
        "leaf_id": "3b_i",
        "class": "test",
        "blocks": [{"region": "table", "lines": ["0.8", "0.56"]}],
    }
    assert _marks(rubric, legacy) == 1


def test_a_table_given_as_lines_alone_never_satisfies_a_cell_point():
    legacy = {
        "leaf_id": "3b_i",
        "class": "test",
        "blocks": [{"region": "table", "lines": ["0.8", "0.56"]}],
    }
    assert award.evaluate(VI, legacy).awards == {"p1": False, "p2": False}


def test_a_cell_block_carries_its_cells_as_lines():
    spec = award.ResponseSpec.model_validate(_table((1, 1, "0.8"), (1, 2, "0.56")))
    assert spec.blocks[0].rows() == ["0.8", "0.56"]
    both = {
        **_table((1, 1, "0.8")),
        "blocks": [{**_table((1, 1, "0.8"))["blocks"][0], "lines": ["0.8"]}],
    }
    assert award.ResponseSpec.model_validate(both).blocks[0].rows() == ["0.8"]


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ({"region": "table", "cells": [{"row": 1, "col": 1, "text": "a"}] * 2}, "twice"),
        (
            {"region": "table", "lines": ["b"], "cells": [{"row": 1, "col": 1, "text": "a"}]},
            "lines",
        ),
        ({"region": "table", "cells": [{"row": -1, "col": 1, "text": "a"}]}, "row"),
        ({"region": "working", "cells": [{"row": 1, "col": 1, "text": "a"}]}, "cells"),
        ({"region": "answer", "text": "x", "cells": [{"row": 1, "col": 1, "text": "a"}]}, "cells"),
    ],
)
def test_a_cell_block_must_be_well_formed(block, message):
    with pytest.raises(ValidationError, match=message):
        award.ResponseSpec.model_validate({"leaf_id": "x", "class": "t", "blocks": [block]})


@pytest.mark.parametrize(
    ("point", "message"),
    [
        ({"id": "p1", "kind": "B", "value": 1, "cell": [1, 1], "target": {"value": 1}}, "cell"),
        (
            {
                "id": "p1",
                "kind": "B",
                "value": 1,
                "cell": [1, 1],
                "criteria": [{"measure": "inside", "min": 1}],
            },
            "cell",
        ),
        (
            {"id": "p1", "kind": "B", "value": 1, "cell": [1, 1], "evidence_any": ["a"], "slot": 0},
            "slot",
        ),
        ({"id": "p1", "kind": "B", "value": 1, "cell": [-1, 1], "evidence_any": ["a"]}, "cell"),
        ({"id": "p1", "kind": "B", "value": 1, "cell": [1], "evidence_any": ["a"]}, "cell"),
    ],
)
def test_a_cell_point_needs_evidence_and_no_slot(point, message):
    with pytest.raises(ValidationError, match=message):
        award.Rubric.model_validate(_rubric(point, tariff=1))


def test_cell_is_a_known_point_field_for_rubric_files(tmp_path):
    # a rubric YAML may carry ``cell``; the engine, not the loader, validates it
    assert "cell" in award.Point.model_fields
    assert {"sf_min", "sf_max", "sf_spread", "dp_spread"} <= rubrics.MEASURES
