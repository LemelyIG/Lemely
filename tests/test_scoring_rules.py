"""The ScoringRule structure: shape, validation, arithmetic and depth bound.

Pure functions, no database. ``lemely/core/scoring_rules.py`` is a frozen
contract: the shared AI-parse post-step, the marker and the AI read of
structure-refused schemes all build on it, so the JSON shape is pinned below and
a change must be deliberate.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from lemely.core.scoring_rules import (
    MAX_RULE_DEPTH,
    ScoringRule,
    evaluate_scoring_rule,
    validate_scoring_rule,
)


def point(point_id):
    return {"kind": "point", "point_id": point_id}


def subtotal(*children, cap=None):
    return {"kind": "sum", "children": list(children), "cap": cap}


def best(*children):
    return {"kind": "best", "children": list(children)}


def cover(*children, each=1, extra):
    return {"kind": "cover", "children": list(children), "each": each, "extra": extra}


def penalty(base, extras, *, allowed, per=1):
    return {
        "kind": "penalty",
        "base": base,
        "extras": [point(pid) for pid in extras],
        "allowed": allowed,
        "per": per,
    }


def rule(root):
    return ScoringRule.model_validate({"version": 1, "root": root})


def marks(*ids, tariff=1):
    return {pid: tariff for pid in ids}


def score(root, point_marks, earned, maximum):
    parsed = rule(root)
    validate_scoring_rule(parsed, point_marks, maximum_marks=maximum)
    return evaluate_scoring_rule(parsed, point_marks, set(earned), maximum_marks=maximum)


def test_the_json_shape_is_frozen():
    schema = ScoringRule.model_json_schema()
    assert schema["required"] == ["version", "root"]
    assert schema["properties"]["version"] == {"const": 1, "title": "Version", "type": "integer"}
    assert schema["additionalProperties"] is False
    defs = schema["$defs"]
    assert set(defs) == {
        "ScoringPoint",
        "ScoringSum",
        "ScoringBest",
        "ScoringCover",
        "ScoringPenalty",
    }
    assert defs["ScoringPoint"]["properties"]["kind"]["const"] == "point"
    assert defs["ScoringSum"]["properties"]["kind"]["const"] == "sum"
    assert defs["ScoringBest"]["properties"]["kind"]["const"] == "best"
    assert set(defs["ScoringSum"]["properties"]) == {"kind", "children", "cap"}
    assert set(defs["ScoringBest"]["properties"]) == {"kind", "children"}
    assert defs["ScoringCover"]["properties"]["kind"]["const"] == "cover"
    assert set(defs["ScoringCover"]["properties"]) == {"kind", "children", "each", "extra"}
    assert defs["ScoringCover"]["required"] == ["kind", "children", "extra"]
    assert defs["ScoringPenalty"]["properties"]["kind"]["const"] == "penalty"
    assert set(defs["ScoringPenalty"]["properties"]) == {"kind", "base", "extras", "allowed", "per"}
    assert defs["ScoringPenalty"]["required"] == ["kind", "base", "extras", "allowed"]
    assert set(defs["ScoringPoint"]["properties"]) == {"kind", "point_id"}


def test_a_rule_round_trips_through_json():
    original = rule(subtotal(best(point("a"), point("b")), point("c"), cap=2))
    restored = ScoringRule.model_validate_json(original.model_dump_json())
    assert restored == original
    assert json.loads(restored.model_dump_json())["root"]["kind"] == "sum"


@pytest.mark.parametrize(
    "bad",
    [
        {"version": 2, "root": point("a")},
        {"version": 1, "root": point("a"), "note": "extra"},
        {"version": 1, "root": {"kind": "point", "point_id": "a", "marks": 3}},
        {"version": 1, "root": {"kind": "point", "point_id": ""}},
        {"version": 1, "root": {"kind": "mystery", "children": []}},
        {"version": 1, "root": subtotal(point("a"), cap=1.5)},
        {"version": 1, "root": subtotal(point("a"), cap="2")},
        {"version": 1, "root": subtotal(point("a"), cap=0)},
        {"version": 1, "root": subtotal(point("a"), cap=-1)},
        {"version": 1, "root": subtotal()},
        {"version": 1, "root": best(point("a"))},
        {"version": 1, "root": cover(point("a"), extra=1)},
        {"version": 1, "root": cover(point("a"), point("b"), each=0, extra=1)},
        {"version": 1, "root": cover(point("a"), point("b"), each="1", extra=1)},
        {"version": 1, "root": cover(point("a"), point("b"), extra=-1)},
        {"version": 1, "root": cover(point("a"), point("b"), extra=1.5)},
        {"version": 1, "root": {"kind": "cover", "children": [point("a"), point("b")]}},
        {"version": 1, "root": penalty(point("a"), [], allowed=1)},
        {"version": 1, "root": penalty(point("a"), ["x"], allowed=0)},
        {"version": 1, "root": penalty(point("a"), ["x"], allowed=1, per=0)},
        {"version": 1, "root": penalty(point("a"), ["x"], allowed="1")},
        {"version": 1, "root": penalty(point("a"), ["x"], allowed=1, per=1.5)},
        {"version": 1, "root": {"kind": "penalty", "extras": [point("x")], "allowed": 1}},
        {"version": 1, "root": {"kind": "penalty", "base": point("a"), "allowed": 1}},
        {"version": 1, "root": {"kind": "penalty", "base": point("a"), "extras": [point("x")]}},
        {
            "version": 1,
            "root": {
                "kind": "penalty",
                "base": point("a"),
                "extras": [subtotal(point("x"))],
                "allowed": 1,
            },
        },
    ],
)
def test_malformed_rules_are_refused(bad):
    with pytest.raises(ValidationError):
        ScoringRule.model_validate(bad)


@pytest.mark.parametrize(
    ("root", "error"),
    [
        (subtotal(point("a"), point("ghost")), "unknown"),
        (subtotal(point("a"), best(point("b"), point("a"))), "repeats"),
        (point("a"), "missing"),
        (best(point("a"), point("b")), "attainable"),
        (subtotal(point("a"), point("b"), cap=3), "cap exceeds"),
    ],
)
def test_a_rule_that_does_not_fit_its_points_is_refused(root, error):
    with pytest.raises(ValueError, match=error):
        validate_scoring_rule(rule(root), marks("a", "b"), maximum_marks=2)


def test_a_zero_mark_point_cannot_sit_in_the_tree():
    point_marks = {"a": 1, "b": 1, "note": 0}
    with pytest.raises(ValueError, match="zero-mark point 'note'"):
        validate_scoring_rule(
            rule(subtotal(point("a"), point("b"), point("note"))), point_marks, maximum_marks=2
        )
    # Zero-mark points stay outside the tree, and the rule is then valid.
    validate_scoring_rule(rule(subtotal(point("a"), point("b"))), point_marks, maximum_marks=2)


def test_the_attainable_maximum_may_not_fall_below_the_question_marks():
    with pytest.raises(ValueError, match="below question marks"):
        validate_scoring_rule(
            rule(subtotal(point("a"), point("b"))), marks("a", "b"), maximum_marks=3
        )


def test_capped_siblings_cannot_replace_each_others_missing_marks():
    root = subtotal(
        subtotal(point("s1"), point("s2"), point("s3"), cap=2),
        subtotal(point("d1"), point("d2"), point("d3"), cap=2),
    )
    point_marks = marks("s1", "s2", "s3", "d1", "d2", "d3")
    assert score(root, point_marks, ["s1", "s2", "s3", "d1"], 4) == 3
    assert score(root, point_marks, ["s1", "s2", "s3", "d1", "d2"], 4) == 4


def test_the_root_cap_binds_after_a_sub_cap():
    root = subtotal(
        subtotal(point("i1"), point("i2"), point("i3"), cap=2), point("d1"), point("d2"), cap=3
    )
    point_marks = marks("i1", "i2", "i3", "d1", "d2")
    assert score(root, point_marks, ["i1", "i2", "i3"], 3) == 2
    assert score(root, point_marks, ["i1", "i2", "i3", "d1", "d2"], 3) == 3


def test_exclusive_routes_score_their_best_whole_branch():
    root = subtotal(
        best(subtotal(point("b1"), point("b2")), subtotal(point("i1"), point("i2"))),
        point("independent"),
    )
    point_marks = marks("b1", "b2", "i1", "i2", "independent")
    # b1 + i1 are one mark on each route: they do not add up across routes.
    assert score(root, point_marks, ["b1", "i1", "independent"], 3) == 2
    assert score(root, point_marks, ["b1", "i1", "i2", "independent"], 3) == 3


def test_the_question_maximum_bounds_the_score():
    root = subtotal(point("a"), point("b"), point("c"))
    parsed = rule(root)
    assert (
        evaluate_scoring_rule(parsed, marks("a", "b", "c"), {"a", "b", "c"}, maximum_marks=2) == 2
    )


def test_points_with_a_multi_mark_tariff_count_their_marks():
    root = subtotal(point("a"), point("b"), cap=3)
    point_marks = {"a": 2, "b": 2}
    assert score(root, point_marks, ["a", "b"], 3) == 3
    assert score(root, point_marks, ["a"], 3) == 2


def _nested(depth):
    node = subtotal(point("a"), point("b"))
    for _ in range(depth - 2):
        node = subtotal(node)
    return node


def test_rule_depth_is_bounded_with_a_validation_error():
    rule(_nested(MAX_RULE_DEPTH))
    with pytest.raises(ValidationError, match="deeper than"):
        rule(_nested(MAX_RULE_DEPTH + 1))
    with pytest.raises(ValidationError, match="deeper than"):
        rule(_nested(5000))


SECTIONS = (
    point("m1"),
    subtotal(point("m2"), point("m3"), point("m4"), point("m5")),
    subtotal(point("m6"), point("m7")),
    point("m8"),
)
EACH_SECTION = cover(*SECTIONS, extra=2)


def _each_section_score(earned):
    return score(EACH_SECTION, marks(*(f"m{n}" for n in range(1, 9))), earned, 6)


def test_cover_counts_one_mark_per_section_then_any_other_marks():
    # 5070_s24_ms_41 Q4. Sections score 1, 3, 2, 0: 1 + 1 + 1 + 0, then min(2, 0 + 2 + 1 + 0).
    assert _each_section_score({"m1", "m2", "m3", "m4", "m6", "m7"}) == 5


def test_cover_scores_full_marks_for_one_from_each_section_plus_two():
    assert _each_section_score({"m1", "m2", "m3", "m6", "m8"}) == 5
    assert _each_section_score({"m1", "m2", "m3", "m4", "m6", "m8"}) == 6
    assert _each_section_score({f"m{n}" for n in range(1, 9)}) == 6


def test_cover_does_not_let_extra_marks_replace_a_missing_section():
    # Nothing from apparatus and calculation: 0 + 1 + 1 + 0, then 2 extra from the 4 spare.
    assert _each_section_score({"m2", "m3", "m4", "m5", "m6", "m7"}) == 4
    assert _each_section_score({"m2", "m3", "m4", "m5"}) == 3
    assert _each_section_score(set()) == 0


def test_cover_requires_each_mark_from_every_section_by_its_own_tariff():
    root = cover(point("a"), subtotal(point("b"), point("c")), each=2, extra=0)
    point_marks = {"a": 2, "b": 1, "c": 1}
    assert score(root, point_marks, {"a", "b", "c"}, 4) == 4
    assert score(root, point_marks, {"b", "c"}, 4) == 2
    assert score(root, point_marks, {"a", "b"}, 4) == 3


def test_a_cover_section_that_cannot_reach_its_required_marks_is_refused():
    with pytest.raises(ValueError, match="cover section cannot reach its required marks"):
        validate_scoring_rule(
            rule(cover(point("a"), point("b"), each=2, extra=0)), marks("a", "b"), maximum_marks=2
        )


def test_a_cover_still_needs_its_attainable_maximum():
    with pytest.raises(ValueError, match="below question marks"):
        validate_scoring_rule(
            rule(cover(point("a"), point("b"), extra=0)), marks("a", "b"), maximum_marks=3
        )


def test_a_cover_round_trips_through_json():
    original = rule(EACH_SECTION)
    restored = ScoringRule.model_validate_json(original.model_dump_json())
    assert restored == original
    assert json.loads(restored.model_dump_json())["root"]["kind"] == "cover"


def test_the_depth_bound_walks_a_cover_level():
    deep = point("a")
    for _ in range(MAX_RULE_DEPTH):
        deep = cover(deep, point("b"), extra=0)
    with pytest.raises(ValidationError, match="nested deeper"):
        ScoringRule.model_validate({"version": 1, "root": deep})


# 4MA1_1f_202111 Q1a: "B1 B1 (B2 for 2 correct, B1 for 1; -1 per extra tick beyond 2)".
# Two correct ticks (p1, p2) and three wrong ones (x1, x2, x3, worth no marks).
TICKS = penalty(subtotal(point("p1"), point("p2")), ["x1", "x2", "x3"], allowed=2)
TICK_MARKS = {"p1": 1, "p2": 1, "x1": 0, "x2": 0, "x3": 0}


def _ticks(*earned):
    return score(TICKS, TICK_MARKS, earned, 2)


def test_penalty_takes_a_mark_off_for_each_tick_beyond_the_two_asked_for():
    assert _ticks("p1", "p2") == 2
    assert _ticks("p1", "p2", "x1") == 1
    assert _ticks("p1", "p2", "x1", "x2") == 0


def test_penalty_counts_every_answer_given_not_only_the_wrong_ones():
    # One right and one wrong tick are two ticks: nothing beyond the two asked for.
    assert _ticks("p1", "x1") == 1
    # One right and two wrong are three ticks, one beyond: 1 mark less one.
    assert _ticks("p1", "x1", "x2") == 0
    assert _ticks("p2") == 1


def test_penalty_never_scores_below_zero():
    assert _ticks("p1", "p2", "x1", "x2", "x3") == 0
    assert _ticks("x1", "x2", "x3") == 0
    assert _ticks("x1") == 0
    assert _ticks() == 0


def test_penalty_per_extra_may_be_more_than_one_mark():
    root = penalty(subtotal(point("p1"), point("p2")), ["x1"], allowed=2, per=2)
    assert score(root, {"p1": 1, "p2": 1, "x1": 0}, {"p1", "p2", "x1"}, 2) == 0
    assert score(root, {"p1": 1, "p2": 1, "x1": 0}, {"p1", "p2"}, 2) == 2


def test_penalty_sits_inside_other_nodes_and_leaves_its_siblings_alone():
    root = subtotal(TICKS, point("t"))
    point_marks = {**TICK_MARKS, "t": 1}
    assert score(root, point_marks, {"p1", "p2", "x1", "t"}, 3) == 2
    assert score(root, point_marks, {"p1", "p2", "t"}, 3) == 3


def test_penalty_counts_the_answers_of_the_route_that_scored():
    # Two routes of two points each. A candidate on one route is not charged for the other.
    routes = best(subtotal(point("a1"), point("a2")), subtotal(point("b1"), point("b2")))
    root = penalty(routes, ["x"], allowed=2)
    point_marks = {"a1": 1, "a2": 1, "b1": 1, "b2": 1, "x": 0}
    assert score(root, point_marks, {"a1", "a2"}, 2) == 2
    assert score(root, point_marks, {"a1", "a2", "b1"}, 2) == 2
    assert score(root, point_marks, {"a1", "a2", "x"}, 2) == 1


def test_a_penalty_extra_must_be_a_known_zero_mark_point_used_once():
    with pytest.raises(ValueError, match="unknown"):
        validate_scoring_rule(
            rule(penalty(point("a"), ["ghost"], allowed=1)), {"a": 1}, maximum_marks=1
        )
    with pytest.raises(ValueError, match="zero-mark"):
        validate_scoring_rule(
            rule(penalty(point("a"), ["b"], allowed=1)), marks("a", "b"), maximum_marks=1
        )
    with pytest.raises(ValueError, match="repeats"):
        validate_scoring_rule(
            rule(penalty(point("a"), ["x", "x"], allowed=1)), {"a": 1, "x": 0}, maximum_marks=1
        )
    with pytest.raises(ValueError, match="repeats"):
        validate_scoring_rule(
            rule(penalty(subtotal(point("a"), point("x")), ["x"], allowed=2)),
            {"a": 1, "x": 1},
            maximum_marks=2,
        )


def test_a_penalty_does_not_replace_a_missing_base_point():
    with pytest.raises(ValueError, match="missing"):
        validate_scoring_rule(
            rule(penalty(point("a"), ["x"], allowed=1)),
            {"a": 1, "b": 1, "x": 0},
            maximum_marks=1,
        )


def test_a_penalty_that_cuts_full_marks_is_refused():
    # Two correct ticks needed but only one allowed: a perfect answer would lose a mark.
    with pytest.raises(ValueError, match="below question marks"):
        validate_scoring_rule(
            rule(penalty(subtotal(point("p1"), point("p2")), ["x"], allowed=1)),
            {"p1": 1, "p2": 1, "x": 0},
            maximum_marks=2,
        )


def test_a_penalty_round_trips_through_json():
    original = rule(TICKS)
    restored = ScoringRule.model_validate_json(original.model_dump_json())
    assert restored == original
    assert json.loads(restored.model_dump_json())["root"]["per"] == 1


def test_the_depth_bound_walks_a_penalty_base():
    deep = point("a")
    for _ in range(MAX_RULE_DEPTH):
        deep = penalty(deep, ["x"], allowed=1)
    with pytest.raises(ValidationError, match="nested deeper"):
        ScoringRule.model_validate({"version": 1, "root": deep})
    with pytest.raises(ValidationError, match="nested deeper"):
        ScoringRule.model_validate({"version": 1, "root": _penalty_depth(5000)})


def _penalty_depth(levels):
    node = point("a")
    for _ in range(levels):
        node = penalty(node, ["x"], allowed=1)
    return node
