"""L10 Part B: the synth-written engine scores through production's ``ScoringRule``.

Groups are authoring shorthand compiled into a ``ScoringRule`` that
``lemely.core.scoring_rules.evaluate_scoring_rule`` scores; the engine holds no cap arithmetic of
its own.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from lemely.core.loose_schemas import AnswerPoint
from lemely.core.scoring_rules import ScoringRule
from scripts.synth_written import award, rubrics, schemes

# ------------------------------------------------------------------------------------ builders


def _p(pid: str, value: int = 1, kind: str = "B", **fields: Any) -> dict[str, Any]:
    """A point whose evidence is the line equal to its id."""
    return {"id": pid, "kind": kind, "value": value, "evidence_any": [pid], **fields}


def _rubric(*points: dict[str, Any], tariff: int = 1, **fields: Any) -> dict[str, Any]:
    return {"leaf_id": "1a", "tariff": tariff, "points": list(points), **fields}


def _spec(*lines: str) -> dict[str, Any]:
    return {
        "leaf_id": "1a",
        "class": "test",
        "blocks": [{"region": "answer", "text": "\n".join(lines)}],
    }


def _pt(pid: str) -> dict[str, Any]:
    return {"kind": "point", "point_id": pid}


def _sum(*children: dict[str, Any], cap: int | None = None) -> dict[str, Any]:
    return {"kind": "sum", "children": list(children), "cap": cap}


def _best(*children: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "best", "children": list(children)}


def _cover(*children: dict[str, Any], each: int = 1, extra: int) -> dict[str, Any]:
    return {"kind": "cover", "children": list(children), "each": each, "extra": extra}


def _rule(root: dict[str, Any]) -> dict[str, Any]:
    return {"version": 1, "root": root}


def _tree(root: dict[str, Any]) -> ScoringRule:
    return ScoringRule.model_validate(_rule(root))


def _compiled(*points: dict[str, Any], **fields: Any) -> ScoringRule:
    return award.compile_rule(award.Rubric.model_validate(_rubric(*points, **fields)))


def _marks(rubric: dict[str, Any], *lines: str) -> int:
    return award.evaluate(rubric, _spec(*lines)).official_marks


# --------------------------------------------------------------------------------- B2 compile


def test_ungrouped_points_compile_to_a_capless_sum_under_the_leaf_cap():
    rule = _compiled(_p("a"), _p("b", 2), tariff=3)
    assert rule == _tree(_sum(_sum(_pt("a"), _pt("b")), cap=3))


def test_the_root_caps_at_the_leaf_s_marks_not_at_what_the_points_sum_to():
    rule = _compiled(_p("a", 2), _p("b", 2), tariff=3, cap=3)
    assert rule == _tree(_sum(_sum(_pt("a"), _pt("b")), cap=3))


def test_either_or_compiles_to_best_and_an_any_n_to_a_sum_capped_at_n_times_the_mark():
    groups = [
        {"id": "g1", "kind": "either_or", "members": ["a", "b"]},
        {"id": "g2", "kind": "any_n", "members": ["c", "d", "e"], "select_count": 2},
    ]
    rule = _compiled(
        _p("z"), _p("a", 2), _p("b", 3), _p("c"), _p("d"), _p("e"), tariff=6, groups=groups
    )
    expected = _sum(
        _sum(
            _pt("z"),
            _best(_pt("a"), _pt("b")),
            _sum(_pt("c"), _pt("d"), _pt("e"), cap=2),
        ),
        cap=6,
    )
    assert rule == _tree(expected)


def test_first_n_compiles_to_the_same_capped_sum_as_any_n():
    group = {"id": "g", "kind": "first_n", "members": ["a", "b", "c"], "select_count": 2}
    rule = _compiled(_p("a"), _p("b"), _p("c"), tariff=2, groups=[group])
    assert rule == _tree(_sum(_sum(_sum(_pt("a"), _pt("b"), _pt("c"), cap=2)), cap=2))


def test_special_case_points_compile_to_a_best_of_the_main_scheme_and_the_special_case():
    rule = _compiled(_p("a"), _p("b"), _p("s", 2, "SC"), tariff=2)
    assert rule == _tree(_sum(_best(_sum(_pt("a"), _pt("b")), _sum(_pt("s"))), cap=2))


def test_zero_mark_points_stay_out_of_the_tree_and_a_best_left_with_one_child_is_replaced():
    group = {"id": "g", "kind": "either_or", "members": ["a", "z"]}
    rule = _compiled(_p("a"), _p("z", 0), _p("b"), tariff=2, groups=[group])
    assert rule == _tree(_sum(_sum(_pt("b"), _pt("a")), cap=2))


def test_a_cap_equal_to_the_attainable_total_is_kept():
    group = {"id": "g", "kind": "any_n", "members": ["a", "b"], "select_count": 2}
    rule = _compiled(_p("a"), _p("b"), tariff=2, groups=[group])
    assert rule == _tree(_sum(_sum(_sum(_pt("a"), _pt("b"), cap=2)), cap=2))


@pytest.mark.parametrize("kind", ["any_n", "first_n"])
def test_a_counted_group_needs_one_mark_for_every_member(kind):
    group = {"id": "g", "kind": kind, "members": ["a", "b", "c"], "select_count": 2}
    rubric = _rubric(_p("a"), _p("b", 2), _p("c"), tariff=3, groups=[group])
    with pytest.raises(ValueError, match="every member must carry the same mark"):
        award.Rubric.model_validate(rubric)


def test_an_either_or_group_may_mix_marks():
    group = {"id": "g", "kind": "either_or", "members": ["a", "b"]}
    award.Rubric.model_validate(_rubric(_p("a"), _p("b", 2), tariff=2, groups=[group]))


# ------------------------------------------------------------------------- B3 one cap path


def test_the_official_marks_come_from_production_s_evaluator(monkeypatch):
    calls: list[int] = []
    real = award.evaluate_scoring_rule

    def spy(*args: Any, **kwargs: Any) -> int:
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(award, "evaluate_scoring_rule", spy)
    assert _marks(_rubric(_p("a"), tariff=1), "a") == 1
    assert calls


def test_the_engine_holds_no_cap_arithmetic_of_its_own():
    source = Path(award.__file__).read_text(encoding="utf-8")
    for retired in ("def _subtotal", "list_rule", "_wrong_extras"):
        assert retired not in source


def test_the_special_case_replaces_the_main_scheme_only_when_it_earns_more():
    rubric = _rubric(_p("a"), _p("b"), _p("s", 2, "SC"), tariff=2)
    assert _marks(rubric, "a", "s") == 2
    assert _marks(rubric, "a", "b", "s") == 2
    assert _marks(rubric, "a", "b") == 2
    assert _marks(rubric, "a") == 1


# ------------------------------------------------------------------ B4 authored scoring_rule

_SECTIONS = _rule(
    _cover(
        _sum(_pt("a1"), _pt("a2")),
        _sum(_pt("b1"), _pt("b2")),
        _sum(_pt("c1"), _pt("c2")),
        extra=2,
    )
)
_SECTION_POINTS = [_p(pid) for pid in ("a1", "a2", "b1", "b2", "c1", "c2")]


def _sections(**fields: Any) -> dict[str, Any]:
    return _rubric(*_SECTION_POINTS, tariff=5, scoring_rule=_SECTIONS, **fields)


@pytest.mark.parametrize(
    ("lines", "marks"),
    [
        (("a1", "a2"), 2),  # one from the section, one of the extras
        (("a1", "a2", "b1"), 3),
        (("a1", "a2", "b1", "b2"), 4),  # a section with nothing earned lends nothing
        (("a1", "b1", "c1"), 3),
        (("a1", "a2", "b1", "b2", "c1", "c2"), 5),
        ((), 0),
    ],
)
def test_one_mark_from_each_section_and_any_other_two_is_scored_by_a_cover(lines, marks):
    assert _marks(_sections(), *lines or ("zzz",)) == marks


def test_best_of_route_sums_and_a_maximum_of_two_sub_cap_are_authored_rules():
    routes = _rubric(
        *(_p(pid) for pid in ("x1", "x2", "x3", "y1", "y2")),
        tariff=3,
        scoring_rule=_rule(
            _best(_sum(_pt("x1"), _pt("x2"), _pt("x3")), _sum(_pt("y1"), _pt("y2")))
        ),
    )
    assert _marks(routes, "x1", "x2", "y1") == 2
    assert _marks(routes, "x1", "y1", "y2") == 2
    assert _marks(routes, "x1", "x2", "x3") == 3
    sub_cap = _rubric(
        *(_p(pid) for pid in ("a", "b", "c", "d")),
        tariff=3,
        scoring_rule=_rule(_sum(_sum(_pt("a"), _pt("b"), _pt("c"), cap=2), _pt("d"))),
    )
    assert _marks(sub_cap, "a", "b", "c") == 2
    assert _marks(sub_cap, "a", "b", "c", "d") == 3


def test_a_special_case_still_replaces_an_authored_main_scheme_that_earns_less():
    rubric = _rubric(
        _p("a"),
        _p("b"),
        _p("s", 2, "SC"),
        tariff=2,
        scoring_rule=_rule(_sum(_pt("a"), _pt("b"))),
    )
    result = award.evaluate(rubric, _spec("a", "s"))
    assert result.official_marks == 2
    assert result.awards == {"a": False, "b": False, "s": True}


@pytest.mark.parametrize("kind", ["either_or", "any_n"])
def test_an_authored_rule_refuses_groups_that_only_shorthand_it(kind):
    group = {"id": "g", "kind": kind, "members": ["a", "b"], "select_count": 1}
    rubric = _rubric(
        _p("a"), _p("b"), tariff=1, groups=[group], scoring_rule=_rule(_best(_pt("a"), _pt("b")))
    )
    with pytest.raises(ValueError, match="scoring_rule replaces"):
        award.Rubric.model_validate(rubric)


def _first_n(rule_root: dict[str, Any], **group: Any) -> dict[str, Any]:
    first = {"id": "g", "kind": "first_n", "members": ["a", "b", "c"], "select_count": 2, **group}
    return _rubric(
        _p("a"), _p("b"), _p("c"), _p("d"), tariff=3, groups=[first], scoring_rule=_rule(rule_root)
    )


def test_a_first_n_group_needs_a_sum_node_that_caps_exactly_its_members_at_n_times_the_mark():
    ok = _sum(_sum(_pt("a"), _pt("b"), _pt("c"), cap=2), _pt("d"))
    award.Rubric.model_validate(_first_n(ok))
    wrong_cap = _sum(_sum(_pt("a"), _pt("b"), _pt("c"), cap=3), _pt("d"))
    with pytest.raises(ValueError, match="first_n group 'g' needs"):
        award.Rubric.model_validate(_first_n(wrong_cap))
    other_members = _sum(_sum(_pt("a"), _pt("b"), _pt("d"), cap=2), _pt("c"))
    with pytest.raises(ValueError, match="first_n group 'g' needs"):
        award.Rubric.model_validate(_first_n(other_members))
    uncapped = _sum(_pt("a"), _pt("b"), _pt("c"), _pt("d"))
    with pytest.raises(ValueError, match="first_n group 'g' needs"):
        award.Rubric.model_validate(_first_n(uncapped))


def test_an_authored_rule_cannot_name_a_special_case_point():
    rubric = _rubric(
        _p("a"),
        _p("s", 1, "SC"),
        tariff=1,
        scoring_rule=_rule(_sum(_pt("a"), _pt("s"))),
    )
    with pytest.raises(ValueError, match="special case point 's'"):
        award.Rubric.model_validate(rubric)


def test_an_authored_rule_names_every_positive_point_once():
    base = {"points": [_p("a"), _p("b")], "tariff": 1}
    missing = _rubric(*base["points"], tariff=1, scoring_rule=_rule(_sum(_pt("a"))))
    with pytest.raises(ValueError, match="missing point"):
        award.Rubric.model_validate(missing)
    repeated = _rubric(
        *base["points"], tariff=1, scoring_rule=_rule(_sum(_pt("a"), _pt("a"), _pt("b")))
    )
    with pytest.raises(ValueError, match="repeats point"):
        award.Rubric.model_validate(repeated)
    unknown = _rubric(
        *base["points"], tariff=1, scoring_rule=_rule(_sum(_pt("a"), _pt("b"), _pt("q")))
    )
    with pytest.raises(ValueError, match="unknown point"):
        award.Rubric.model_validate(unknown)


def test_an_authored_rule_that_cannot_reach_the_tariff_is_refused():
    rubric = _rubric(
        _p("a"), _p("b"), tariff=2, scoring_rule=_rule(_sum(_sum(_pt("a"), _pt("b"), cap=1)))
    )
    with pytest.raises(ValueError, match="unreachable"):
        award.Rubric.model_validate(rubric)


# ------------------------------------------------------------------ B5 the parsed scheme side


def _parsed_points(count: int, marks: int = 1) -> list[AnswerPoint]:
    return [AnswerPoint(id=f"p{i}", point=f"p{i}", marks=marks) for i in range(1, count + 1)]


def test_a_parsed_scheme_with_a_rule_is_scored_by_the_rule_alone_as_production_does():
    # The flag path would read p1 and p2 as either/or (1 mark); the rule says they add.
    points = [
        AnswerPoint(id="p1", point="p1", marks=1, is_alternative=True),
        AnswerPoint(id="p2", point="p2", marks=1, is_alternative=True),
        AnswerPoint(id="p3", point="p3", marks=1),
    ]
    rule = _rule(_sum(_pt("p1"), _pt("p2"), _pt("p3")))
    rubric = _rubric(
        _p("p1", evidence_any=["a"]),
        _p("p2", evidence_any=["b"]),
        _p("p3", evidence_any=["c"]),
        tariff=2,
        cap=2,
        parsed_scheme={"marks": 2, "answer_points": points, "scoring_rule": rule},
    )
    with_rule = award.evaluate(rubric, _spec("a", "b"))
    assert (with_rule.official_marks, with_rule.scheme_marks) == (2, 2)
    del rubric["parsed_scheme"]["scoring_rule"]
    flags = award.evaluate(rubric, _spec("a", "b"))
    assert (flags.official_marks, flags.scheme_marks) == (2, 1)


def test_a_parsed_scheme_without_a_rule_keeps_the_flag_path():
    rubric = _rubric(
        _p("p1", evidence_any=["a"]),
        _p("p2", evidence_any=["b"]),
        tariff=2,
        parsed_scheme={"marks": 2, "answer_points": _parsed_points(2)},
        scheme_fidelity="clean",
    )
    result = award.evaluate(rubric, _spec("a", "b"))
    assert (result.official_marks, result.scheme_marks) == (2, 2)


def test_a_parsed_leaf_carries_the_corpus_scoring_rule_into_the_rubric_block():
    rule = _rule(_sum(_pt("1.1"), _pt("1.2")))
    question = {
        "id": "1a",
        "marks": 2,
        "answer_points": [
            {"id": "1.1", "point": "x", "marks": 1},
            {"id": "1.2", "point": "y", "marks": 1},
        ],
        "scoring_rule": rule,
    }
    (leaf,) = schemes._leaves([question])
    assert leaf.scoring_rule == rule
    assert rubrics._parsed_block(leaf)["scoring_rule"] == rule
    (flat,) = schemes._leaves([{k: v for k, v in question.items() if k != "scoring_rule"}])
    assert flat.scoring_rule is None
    assert rubrics._parsed_block(flat).get("scoring_rule") is None


# ------------------------------------------------------------------------------- rule_signature

_MARKS = {"a": 1, "b": 1, "c": 2}


def test_the_structure_signature_ignores_ids_and_child_order():
    one = _tree(_sum(_pt("a"), _best(_pt("b"), _pt("c"))))
    two = _tree(_sum(_best(_pt("y"), _pt("x")), _pt("z")))
    assert award.rule_signature(one, with_ids=False) == award.rule_signature(two, with_ids=False)
    assert award.rule_signature(one, with_ids=True, marks=_MARKS) != award.rule_signature(
        two, with_ids=True, marks=_MARKS | {"x": 1, "y": 1, "z": 1}
    )


def test_the_id_signature_sees_ids_and_marks_but_not_child_order():
    one = _tree(_sum(_pt("a"), _pt("b")))
    swapped = _tree(_sum(_pt("b"), _pt("a")))
    sig = award.rule_signature
    assert sig(one, with_ids=True, marks=_MARKS) == sig(swapped, with_ids=True, marks=_MARKS)
    assert sig(one, with_ids=True, marks=_MARKS) != sig(one, with_ids=True, marks=_MARKS | {"a": 2})
    renamed = _tree(_sum(_pt("a"), _pt("c")))
    assert sig(one, with_ids=True, marks=_MARKS) != sig(renamed, with_ids=True, marks=_MARKS)


def test_the_signature_flattens_a_capless_sum_in_a_sum_and_unwraps_a_capless_single_child():
    flat = _tree(_sum(_pt("a"), _pt("b"), _pt("c")))
    nested = _tree(_sum(_sum(_pt("a"), _sum(_pt("b"))), _pt("c")))
    assert award.rule_signature(flat, with_ids=False) == award.rule_signature(
        nested, with_ids=False
    )


def test_the_signature_keeps_a_capped_sum_and_the_cap_apart():
    capped = _tree(_sum(_sum(_pt("a"), _pt("b"), cap=1), _pt("c")))
    uncapped = _tree(_sum(_pt("a"), _pt("b"), _pt("c")))
    other_cap = _tree(_sum(_sum(_pt("a"), _pt("b"), cap=2), _pt("c")))
    sig = award.rule_signature
    assert sig(capped, with_ids=False) != sig(uncapped, with_ids=False)
    assert sig(capped, with_ids=False) != sig(other_cap, with_ids=False)


# ----------------------------------------------------------- B8 structural proof of "clean"

_BIG = 17


def _big_rubric(parsed_rule: dict[str, Any] | None, **fields: Any) -> dict[str, Any]:
    """17 one-mark points, the last three an any-two group: past the enumeration limit."""
    ids = [f"p{i}" for i in range(1, _BIG + 1)]
    group = {"id": "g", "kind": "any_n", "members": ids[-3:], "select_count": 2}
    parsed: dict[str, Any] = {"marks": _BIG - 1, "answer_points": _parsed_points(_BIG)}
    if parsed_rule is not None:
        parsed["scoring_rule"] = parsed_rule
    return _rubric(
        *(_p(pid) for pid in ids),
        tariff=_BIG - 1,
        groups=[group],
        parsed_scheme=parsed,
        scheme_fidelity="clean",
        **fields,
    )


def _big_rule(*, cap: int = 2, root_cap: int | None = None, reverse: bool = False) -> dict:
    ids = [f"p{i}" for i in range(1, _BIG + 1)]
    points = [_pt(pid) for pid in ids[:-3]]
    group = _sum(*(_pt(pid) for pid in ids[-3:]), cap=cap)
    children = [*points, group]
    return _rule(_sum(*(children[::-1] if reverse else children), cap=root_cap))


def test_a_leaf_over_the_enumeration_limit_is_clean_when_the_rule_has_the_same_structure():
    award.Rubric.model_validate(_big_rubric(_big_rule()))


def test_the_structural_proof_ignores_child_order_and_a_root_cap_equal_to_the_marks():
    award.Rubric.model_validate(_big_rubric(_big_rule(reverse=True)))
    award.Rubric.model_validate(_big_rubric(_big_rule(root_cap=_BIG - 1)))


@pytest.mark.parametrize(
    "rule",
    [
        _big_rule(cap=3),  # a different cap
        _big_rule(root_cap=5),  # a root cap that clamps the total
    ],
)
def test_a_different_structure_over_the_limit_cannot_be_verified(rule):
    with pytest.raises(ValueError, match="cannot be verified"):
        award.Rubric.model_validate(_big_rubric(rule))


def test_a_flat_parsed_scheme_over_the_limit_still_cannot_be_verified():
    with pytest.raises(ValueError, match="cannot be verified"):
        award.Rubric.model_validate(_big_rubric(None))


def test_a_different_mark_on_a_point_is_not_the_same_structure():
    rubric = _big_rubric(_big_rule())
    rubric["parsed_scheme"]["answer_points"][0] = AnswerPoint(id="p1", point="p1", marks=2)
    with pytest.raises(ValueError, match=re.compile("cannot be verified|is false")):
        award.Rubric.model_validate(rubric)


def test_a_special_case_leaf_never_takes_the_structural_shortcut():
    rubric = _big_rubric(_big_rule())
    rubric["points"].append(_p("s", 2, "SC"))
    rubric["parsed_scheme"]["answer_points"].append(AnswerPoint(id="s", point="s", marks=2))
    with pytest.raises(ValueError, match="cannot be verified"):
        award.Rubric.model_validate(rubric)


def test_within_the_limit_a_wrong_parsed_rule_is_still_caught_by_enumeration():
    ids = ["p1", "p2", "p3"]
    rubric = _rubric(
        *(_p(pid) for pid in ids),
        tariff=3,
        parsed_scheme={
            "marks": 3,
            "answer_points": _parsed_points(3),
            "scoring_rule": _rule(_sum(_sum(*(_pt(pid) for pid in ids), cap=2))),
        },
        scheme_fidelity="clean",
    )
    with pytest.raises(ValueError, match="is false"):
        award.Rubric.model_validate(rubric)
