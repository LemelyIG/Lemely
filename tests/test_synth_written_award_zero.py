"""A special case "if 0 scored" is withheld once any other point of the leaf earns a mark (G8).

Cambridge writes "If 0 scored, SC1 for ..." for a leaf as a whole: a candidate who earned the table
marks cannot add the special case on top of them. ``after_zero`` marks such a point.
"""

from __future__ import annotations

from typing import Any

import pytest

from scripts.synth_written import award

BARS = [{"measure": "bad_bars", "max": 2}]


def _b(pid: str, value: int, *forms: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": pid,
        "kind": extra.pop("kind", "B"),
        "value": value,
        "evidence_any": list(forms),
        **extra,
    }


def _rubric(**extra: Any) -> dict[str, Any]:
    """A leaf of 3 marks shaped like 0580/43 5a: two table values, bars, and an if-0 case."""
    points = [
        _b("p1", 1, "28"),
        _b("x1", 1, "45"),
        {"id": "p2", "kind": "B", "value": 1, "criteria": BARS},
        _b("f1", 0, "3.8"),
        _b("f2", 0, "1.9"),
        _b("d1", 1, kind="dep", depends_on=["f1", "f2"], **extra),
    ]
    groups = [{"id": "g1", "kind": "either_or", "members": ["p2", "d1"]}]
    return {"leaf_id": "5a", "tariff": 3, "points": points, "groups": groups}


def _spec(*lines: str, bars: dict[str, float] | None = None) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [{"region": "table", "lines": list(lines)}] if lines else []
    if bars is not None:
        blocks.append({"region": "grid", "measures": bars})
    return {"leaf_id": "5a", "class": "test", "blocks": blocks}


def _marks(rubric: dict[str, Any], spec: dict[str, Any]) -> int:
    return award.evaluate(rubric, spec).official_marks


FDS = ("3.8", "1.9")
WITHOUT = _rubric()  # d1 not guarded: the old, additive reading
GUARDED = _rubric(after_zero=True)


def test_without_the_guard_the_special_case_adds_to_the_table_marks():
    assert _marks(WITHOUT, _spec("28", "45", *FDS)) == 3  # the over-mark the guard removes


@pytest.mark.parametrize(
    ("lines", "bars", "marks"),
    [
        (("28", "45", *FDS), None, 2),  # the table marks stand, the case is withheld
        (("28", *FDS), None, 1),
        (FDS, None, 1),  # nothing else scored: the case applies
        (("3.8",), None, 0),  # one of the two needed
        ((*FDS,), {"bad_bars": 0.0}, 1),  # the bar mark stands and the case is withheld
        (("28", "45"), {"bad_bars": 0.0}, 3),
        (("45", *FDS), {"bad_bars": 3.0}, 1),
    ],
)
def test_after_zero_is_withheld_whenever_the_rest_of_the_leaf_earned_a_mark(lines, bars, marks):
    assert _marks(GUARDED, _spec(*lines, bars=bars)) == marks


def test_a_withheld_point_says_so():
    result = award.evaluate(GUARDED, _spec("28", "45", *FDS))
    assert result.awards["d1"] is False
    assert "withheld" in result.reasons["d1"] and "earned 2" in result.reasons["d1"]


def test_zero_value_gates_do_not_stop_the_case():
    result = award.evaluate(GUARDED, _spec(*FDS))
    assert result.awards["f1"] and result.awards["f2"] and result.awards["d1"]


def test_after_zero_is_refused_on_points_that_cannot_use_it():
    a_point = {"id": "a1", "kind": "A", "value": 1, "target": {"value": 1}, "standalone": True}
    bad = {"leaf_id": "x", "tariff": 1, "points": [{**a_point, "after_zero": True}]}
    with pytest.raises(ValueError, match="after_zero"):
        award.Rubric.model_validate(bad)
    sc = {"id": "s1", "kind": "SC", "value": 1, "evidence_any": ["s"], "after_zero": True}
    with pytest.raises(ValueError, match="after_zero"):
        award.Rubric.model_validate({"leaf_id": "x", "tariff": 1, "points": [sc]})
    builds = _rubric(after_zero=True)
    builds["points"].append(_b("z", 0, "z", kind="dep", depends_on=["d1"]))
    with pytest.raises(ValueError, match="after_zero"):
        award.Rubric.model_validate(builds)
