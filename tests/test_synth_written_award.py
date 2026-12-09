"""Offline rubric truth derived from the same content the renderer sees."""
# ruff: noqa: RUF001 - answers use the multiplication and minus signs students write

from __future__ import annotations

import importlib.util
import random
from typing import Any

import pytest

from lemely.core.loose_schemas import AnswerPoint, Question, QuestionType
from lemely.io.correction_ai import _group_capped_total


def _engine() -> Any:
    assert importlib.util.find_spec("scripts.synth_written.award") is not None, (
        "award engine missing"
    )
    from scripts.synth_written import award

    return award


def _point(id: str, kind: str, value: int = 1, **fields: Any) -> dict[str, Any]:
    return {"id": id, "kind": kind, "value": value, **fields}


def _rubric(*points: dict[str, Any], tariff: int = 1, **fields: Any) -> dict[str, Any]:
    return {"leaf_id": "1a", "tariff": tariff, "points": list(points), **fields}


def _spec(
    *, answers: tuple[str, ...] = (), work: tuple[str, ...] = (), **fields: Any
) -> dict[str, Any]:
    blocks = [{"region": "working", "lines": list(work)}] if work else []
    blocks.extend({"region": "answer", "text": answer} for answer in answers)
    return {"leaf_id": "1a", "class": "test", "blocks": blocks, **fields}


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (("  more   energy  ",), True),
        (("higher energy",), True),
        (("no more energy",), False),
        (("more energy", "less energy"), False),
        (("more energy", "the ramp is steep"), True),
    ],
)
def test_b_uses_authored_accept_forms_and_contradictions(answers, expected):
    p1 = _point(
        "p1", "B", evidence_any=["more energy", "higher energy"], contradicts_any=["less energy"]
    )
    assert _engine().award(_rubric(p1), _spec(answers=answers)) == {"p1": expected}


@pytest.mark.parametrize(
    ("work", "answer", "expected"),
    [
        ((), "24", (False, False)),
        (("F = ma",), "28", (True, False)),
        (("F = ma",), "24", (True, True)),
        (("F = ma + 1",), "24", (False, False)),
    ],
)
def test_m_can_score_without_a_but_dependent_a_cannot_score_without_m(work, answer, expected):
    m = _point("m", "M", evidence_any=["F = ma"])
    a = _point("a", "A", target={"value": 24}, depends_on=["m"])
    assert _engine().award(_rubric(m, a, tariff=2), _spec(answers=(answer,), work=work)) == dict(
        zip(("m", "a"), expected, strict=True)
    )


def test_a_can_imply_m_only_when_explicitly_standalone():
    a = _point("a", "A", target={"value": 24}, standalone=True, implies=["m"])
    m = _point("m", "M", evidence_any=["method"])
    assert _engine().award(_rubric(m, a, tariff=2), _spec(answers=("24",))) == {
        "m": True,
        "a": True,
    }


@pytest.mark.parametrize(
    ("answers", "work", "expected", "marks"),
    [
        (("24 N",), (), {"a": True, "c": True}, 2),
        (("28 N",), ("F = ma",), {"a": False, "c": True}, 1),
        (("24 N", "28 N"), (), {"a": False, "c": False}, 0),
    ],
)
def test_physics_a2_implies_c1_but_the_leaf_cap_prevents_three_marks(
    answers, work, expected, marks
):
    a = _point(
        "a",
        "A",
        2,
        target={"quantity": "force", "value": 24, "unit": "N", "unit_required": True},
        implies=["c"],
    )
    c = _point("c", "C", evidence_any=["F = ma"])
    result = _engine().evaluate(_rubric(c, a, tariff=2, cap=2), _spec(answers=answers, work=work))
    assert result.awards == expected
    assert result.official_marks == marks
    if len(answers) > 1:
        assert result.reasons["a"].startswith("contradiction")


def test_two_answers_inside_tolerance_are_not_a_contradiction():
    p1 = _point("p1", "A", standalone=True, target={"value": 24, "tol_abs": 0.5})
    result = _engine().evaluate(_rubric(p1), _spec(answers=("24", "24.2")))
    assert result.awards == {"p1": True}


@pytest.mark.parametrize(
    ("text", "printed_unit", "expected"),
    [
        ("2.4 × 10¹ m/s", None, True),
        ("23.5 m s⁻¹", None, True),
        ("24.5", "m/s", True),
        ("24.501 m/s", None, False),
        ("24", None, False),
        ("24 s", "m/s", False),
        # 0625/42 w24 MS, Units: "Accept units with incorrect use of upper-case and lower-case
        # symbols, e.g. pA for Pa."
        ("24 M/S", None, True),
        ("24 M S⁻¹", None, True),
        ("24.5", "M/S", True),
        ("24 M", None, False),  # only the case is forgiven, never another unit
    ],
)
def test_numeric_tolerance_units_and_printed_units(text, printed_unit, expected):
    p1 = _point(
        "p1",
        "A",
        standalone=True,
        target={
            "value": 24,
            "tol_abs": 0.5,
            "unit": "m/s",
            "unit_required": True,
            "unit_aliases": ["m s⁻¹"],
        },
    )
    spec = _spec()
    spec["blocks"].append({"region": "unit_line", "text": text, "printed_unit": printed_unit})
    assert _engine().award(_rubric(p1), spec) == {"p1": expected}


@pytest.mark.parametrize(("answer", "expected"), [("24", True), ("48/2", False), ("24.1", False)])
def test_cao_requires_exact_value_even_inside_normal_tolerance(answer, expected):
    p1 = _point("p1", "A", target={"value": 24, "tol_abs": 0.5})
    assert _engine().award(_rubric(p1, flags={"cao": True}), _spec(answers=(answer,))) == {
        "p1": expected
    }


@pytest.mark.parametrize(("answer", "expected"), [("24", True), ("25", False)])
def test_b_can_be_an_independent_value_mark(answer, expected):
    p1 = _point("p1", "B", target={"value": 24})
    assert _engine().award(_rubric(p1), _spec(answers=(answer,))) == {"p1": expected}


def test_compute_supports_sqrt_and_checks_the_typed_rounding():
    p1 = _point("p1", "A", standalone=True, target={"value": 1.41, "tol_abs": 0.01})
    rubric = _rubric(p1, inputs={"x": 2}, compute="sqrt(x)")
    assert _engine().award(rubric, _spec(answers=("1.42",))) == {"p1": True}
    assert _engine().award(rubric, _spec(answers=("1.43",))) == {"p1": False}
    with pytest.raises(ValueError, match="does not match computed"):
        _engine().award(rubric | {"compute": "sqrt(x) + 1"}, _spec(answers=("1.42",)))


@pytest.mark.parametrize(("answer", "expected"), [("-1", True), ("0.25", True), ("2", False)])
def test_listed_range_is_inclusive(answer, expected):
    p1 = _point("p1", "A", standalone=True, target={"range": [-1, 1]})
    assert _engine().award(_rubric(p1), _spec(answers=(answer,))) == {"p1": expected}


def _ecf_rubric() -> dict[str, Any]:
    m = _point("m", "M", evidence_any=["2 × {v}"])
    a = _point("a", "A", target={"value": 6}, depends_on=["m"])
    return _rubric(
        a,
        m,
        tariff=2,
        inputs={"v": 3},
        compute="2*v",
        ft_from={"leaf": "1b", "symbol": "v"},
        ft_guard="v != 0",
    )


@pytest.mark.parametrize(
    ("earlier", "answer", "work", "expected", "ft_value"),
    [
        (("4",), "8", "2 × 4", {"a": True, "m": True}, 4),
        (("4",), "6", "2 × 3", {"a": True, "m": True}, None),
        (("4",), "6", "2 × 4", {"a": False, "m": True}, 4),
        (("4",), "8", "2 × 3", {"a": False, "m": True}, None),
        (("0",), "0", "2 × 0", {"a": False, "m": False}, None),
        (("4", "5"), "8", "2 × 4", {"a": False, "m": False}, None),
        (("4",), "7", "2 × 5", {"a": False, "m": False}, None),
    ],
)
def test_ecf_uses_wrong_earlier_value_only_for_the_matching_guarded_method(
    earlier, answer, work, expected, ft_value
):
    engine = _engine()
    prior_rubric = _rubric(_point("p1", "A", standalone=True, target={"value": 3}))
    previous = engine.evaluate(
        dict(prior_rubric, leaf_id="1b"), _spec(answers=earlier, leaf_id="1b")
    )
    assert previous.official_marks == 0
    result = engine.evaluate(
        _ecf_rubric(), _spec(answers=(answer,), work=(work,)), {"1b": previous}
    )
    assert result.awards == expected
    assert result.ft_value == ft_value


def test_a_correct_earlier_value_never_opens_the_follow_through_branch():
    engine = _engine()
    previous = engine.evaluate(
        _rubric(_point("p1", "A", standalone=True, target={"value": 2}), leaf_id="1b"),
        _spec(answers=("2",), leaf_id="1b"),
    )
    assert previous.official_marks == 1
    rubric = _rubric(
        _point("a", "A", standalone=True, target={"value": 1.41, "tol_abs": 0.01}),
        inputs={"v": 2},
        compute="sqrt(v)",
        ft_from={"leaf": "1b", "symbol": "v"},
        ft_guard="v > 0",
    )
    # 1.421 is inside sqrt(2) ± 0.01 but outside the scheme's 1.41 ± 0.01: with a correct
    # earlier value only the scheme's own answer counts.
    result = engine.evaluate(rubric, _spec(answers=("1.421",)), {"1b": previous})
    assert result.awards == {"a": False}
    assert result.ft_value is None


def test_cao_never_uses_follow_through():
    engine = _engine()
    previous = engine.evaluate(
        _rubric(_point("p1", "A", standalone=True, target={"value": 3}), leaf_id="1b"),
        _spec(answers=("4",), leaf_id="1b"),
    )
    assert engine.award(
        dict(_ecf_rubric(), flags={"cao": True}),
        _spec(answers=("8",), work=("2 × 4",)),
        {"1b": previous},
    ) == {
        "a": False,
        "m": True,
    }


@pytest.mark.parametrize("seen_dependency", [False, True])
def test_dep_and_special_case_points_require_authored_evidence(seen_dependency):
    p1 = _point("p1", "M", evidence_any=["method"])
    p2 = _point("p2", "dep", depends_on=["p1"], evidence_any=["step"])
    p3 = _point("p3", "SC", evidence_any=["special case"])
    work = ("step", "special case") + (("method",) if seen_dependency else ())
    result = _engine().evaluate(_rubric(p1, p2, p3, tariff=2), _spec(work=work))
    assert result.awards == {
        "p1": seen_dependency,
        "p2": seen_dependency,
        "p3": not seen_dependency,  # the special case counts only when it beats the main scheme
    }
    assert result.official_marks == (2 if seen_dependency else 1)


@pytest.mark.parametrize(
    ("work", "isw", "expected"),
    [
        ((), False, True),
        (("wrong formula", "= 24"), True, False),
        (("= 24", "wrong formula"), True, True),
        (("= 24", "wrong formula"), False, False),
    ],
)
def test_nfww_only_isw_ignores_wrong_work_after_a_correct_value(work, isw, expected):
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    rubric = _rubric(p1, flags={"isw": isw, "nfww": True}, wrong_work_any=["wrong formula"])
    assert _engine().award(rubric, _spec(answers=("24",), work=work)) == {"p1": expected}


@pytest.mark.parametrize(
    ("answers", "expected", "canonical"),
    [
        (("24",), True, "24"),
        (("24", "28"), False, "28"),
        (("28", "24"), True, "24"),
        (("24", "?"), True, "24"),
        (("24", ""), True, "24"),
    ],
)
def test_struck_answer_only_ignored_when_replaced(answers, expected, canonical):
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    result = _engine().evaluate(
        _rubric(p1), _spec(answers=answers, strikes=[{"block": 0, "line": 0}])
    )
    assert result.awards == {"p1": expected}
    assert result.canonical_answer == canonical


def test_working_replacement_explicitly_identifies_which_line_to_ignore():
    p1 = _point("p1", "M", evidence_any=["method"])
    spec = _spec(work=("method", "unrelated working"), strikes=[{"block": 0, "line": 0}])
    assert _engine().award(_rubric(p1), spec) == {"p1": True}
    spec["strikes"][0]["replaced_by"] = {"block": 0, "line": 1}
    assert _engine().award(_rubric(p1), spec) == {"p1": False}


@pytest.mark.parametrize("answer", ["", "?", "—"])
def test_blank_even_if_metadata_claims_a_full_award(answer):
    p1 = _point("p1", "dep", depends_on=["p2"])
    p2 = _point("p2", "B", evidence_any=["point"])
    result = _engine().evaluate(
        _rubric(p1, p2, tariff=2), _spec(answers=(answer,), awards={"p1": True, "p2": True})
    )
    assert result.blank
    assert result.official_marks == 0
    assert result.awards == {"p1": False, "p2": False}


@pytest.mark.parametrize(
    ("kind", "values", "select_count", "awarded", "expected"),
    [
        ("either_or", (1, 2, 4), 1, ("one", "two"), 2),  # the better alternative, not the sum
        ("any_n", (2, 2, 2), 2, ("one", "two", "three"), 4),  # three earned, the group pays two
        ("any_n", (2, 2, 2), 2, ("one", "two"), 4),  # as many as n earned: all of them count
        ("any_n", (2, 2, 2), 2, ("two",), 2),  # fewer than n earned: just those
    ],
)
def test_official_groups_take_the_best_earned_members(
    kind, values, select_count, awarded, expected
):
    # A counted (any_n / first_n) group needs one mark value for every member; only either_or
    # groups may mix marks, so "best n by value" needs no group arithmetic of its own.
    points = [
        _point(id, "B", marks, evidence_any=[id])
        for id, marks in zip(("one", "two", "three"), values, strict=True)
    ]
    group = {
        "id": "g",
        "kind": kind,
        "members": ["one", "two", "three"],
        "select_count": select_count,
    }
    tariff = 4
    assert (
        _engine()
        .evaluate(_rubric(*points, tariff=tariff, groups=[group]), _spec(work=awarded))
        .official_marks
        == expected
    )


def test_parsed_engine_cap_matches_production_on_200_seeded_verdict_sets():
    engine = _engine()
    rng = random.Random(20261204)
    for index in range(200):
        points = [
            _point(f"p{i}", "B", rng.randrange(1, 5), evidence_any=[f"line {i}"]) for i in range(8)
        ]
        layout = [rng.choice(["independent", "alternative", "optional"]) for _ in points]
        parsed = [
            AnswerPoint(
                id=p["id"],
                point=p["id"],
                marks=p["value"],
                is_alternative=kind == "alternative",
                is_optional=kind == "optional",
            )
            for p, kind in zip(points, layout, strict=True)
        ]
        if rng.random() < 0.2:  # a repeated parsed id: production keeps the first
            parsed.append(parsed[rng.randrange(len(parsed))].model_copy(update={"marks": 9}))
        select_count = rng.choice([None, 1, 2])
        tariff = rng.randrange(1, 24)
        question = Question.model_construct(
            id="1a",
            type=QuestionType.RECALL,
            marks=tariff,
            answer_points=parsed,
            select_count=select_count,
        )
        earned = [(p["id"], p["evidence_any"][0]) for p in points if rng.getrandbits(1)]
        official_tariff = sum(p["value"] for p in points)
        rubric = _rubric(
            *points,
            tariff=official_tariff,
            parsed_scheme={"marks": tariff, "select_count": select_count, "answer_points": parsed},
            scheme_fidelity="mismatch",
            fidelity_note="fixture deliberately varies parsed caps",
        )
        engine_result = engine.evaluate(rubric, _spec(work=tuple(text for _, text in earned)))
        capped, _ = _group_capped_total(question, {id for id, _ in earned})
        assert engine_result.scheme_marks == capped, index


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"points": [_point("p1", "B", evidence_any=["yes"])] * 2}, "duplicate"),
        ({"points": [_point("p1", "dep", depends_on=["missing"])]}, "unknown point"),
        (
            {
                "points": [
                    _point("p1", "dep", depends_on=["p2"]),
                    _point("p2", "dep", depends_on=["p1"]),
                ]
            },
            "cycle",
        ),
        ({"points": [_point("p1", "A", target={"value": 24})]}, "standalone"),
        ({"points": [_point("p1", "B", evidence_any=["yes"])], "cap": 2}, "cap"),
        ({"ft_from": {"leaf": "1b", "symbol": "v"}}, "ft_guard"),
        ({"compute": "__import__('os').getcwd()"}, "unsupported expression"),
        ({"compute": "7"}, "does not match computed"),
        ({"compute": "2**99999"}, "unsupported expression"),
        (
            {
                "points": [
                    _point("p1", "A", standalone=True, target={"value": 24}),
                    _point("p2", "M", evidence_any=["{u}"]),
                ],
                "tariff": 2,
            },
            "placeholder",
        ),
        ({"scheme_fidelity": "clean"}, "parsed scheme"),
        ({"scheme_fidelity": "mismatch"}, "fidelity_note"),
    ],
)
def test_malformed_rubric_fails_closed(overrides, message):
    rubric = _rubric(_point("p1", "A", standalone=True, target={"value": 24})) | overrides
    with pytest.raises(ValueError, match=message):
        _engine().award(rubric, _spec(answers=("24",)))


def test_malformed_strike_or_mismatched_leaf_fails_closed():
    rubric = _rubric(_point("p1", "B", evidence_any=["yes"]))
    with pytest.raises(ValueError, match="strike"):
        _engine().award(rubric, _spec(answers=("yes",), strikes=[{"block": 0, "line": 5}]))
    with pytest.raises(ValueError, match="leaf"):
        _engine().award(rubric, _spec(answers=("yes",), leaf_id="unrelated"))


def test_truth_row_fixes_marks_reasons_and_independent_content_hashes():
    engine = _engine()
    a = _point("p1", "A", 2, standalone=True, target={"value": 24})
    rubric = _rubric(
        a,
        tariff=2,
        scheme_fidelity="mismatch",
        fidelity_note="A2 was stored as one mark",
        parsed_scheme={"marks": 2, "answer_points": [AnswerPoint(id="p1", point="24 A2", marks=1)]},
    )
    spec = _spec(answers=("24",), ambiguous=True, source="scripted")
    manifest = {"writer": "w01", "seed": 4101}
    row = engine.truth_row(rubric, spec, paper_id="paper", page=4, render=manifest)
    assert row["schema"] == "synth-written-truth/1"
    assert row["leaf_id"] == "1a"
    assert row["official_marks"] == row["tariff"] == 2
    assert row["scheme_marks"] == 1
    assert row["scheme_fidelity"] == "mismatch"
    assert row["canonical_answer"] == "24"
    assert row["class"] == "test"
    assert row["ambiguous"] is True
    assert row["render"] == manifest
    assert [(p["point_id"], p["kind"], p["awarded"]) for p in row["points"]] == [("p1", "A", True)]
    assert row["points"][0]["why"]
    reordered = engine.truth_row(
        dict(reversed(list(rubric.items()))), spec, paper_id="paper", page=4, render=manifest
    )
    changed = engine.truth_row(
        rubric, _spec(answers=("25",)), paper_id="paper", page=4, render=manifest
    )
    assert reordered == row
    assert changed["official_marks"] == 0
    assert changed["rubric_sha256"] == row["rubric_sha256"]
    assert changed["spec_sha256"] != row["spec_sha256"]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("1 200", True), ("12 000", False), ("1200", True), ("1 20", False), ("1 2000", False)],
)
def test_space_grouped_thousands_parse_as_one_number(answer, expected):
    p1 = _point("p1", "A", standalone=True, target={"value": 1200})
    assert _engine().award(_rubric(p1), _spec(answers=(answer,))) == {"p1": expected}


@pytest.mark.parametrize(
    ("answer", "expected"),
    [("3/4", True), ("6/8", False), ("0.75", True), ("1.5/2", False), ("3/4 ", True)],
)
def test_cao_refuses_an_unsimplified_fraction(answer, expected):
    p1 = _point("p1", "A", target={"value": "3/4"})
    assert _engine().award(_rubric(p1, flags={"cao": True}), _spec(answers=(answer,))) == {
        "p1": expected
    }


def test_without_cao_an_unsimplified_fraction_still_earns():
    p1 = _point("p1", "A", standalone=True, target={"value": "3/4"})
    assert _engine().award(_rubric(p1), _spec(answers=("6/8",))) == {"p1": True}


@pytest.mark.parametrize(
    ("isw", "later", "expected"),
    [
        (False, None, True),
        (False, "= 12", False),
        (True, "= 12", True),
        (False, "= 24", True),
        (False, "so it doubles", True),
    ],
)
def test_isw_decides_whether_later_wrong_working_spoils_the_answer(isw, later, expected):
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    spec = _spec(answers=("24",), work=("F = 0.16 × 18 / 0.12",))
    if later is not None:
        spec["blocks"].append({"region": "working", "lines": [later]})
    result = _engine().evaluate(_rubric(p1, flags={"isw": isw}), spec)
    assert result.awards == {"p1": expected}
    if not expected:
        assert "isw" in result.reasons["p1"]


def test_wrong_value_in_working_before_the_answer_is_not_spoiling():
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    spec = _spec(answers=("24",), work=("= 12", "= 24"))
    assert _engine().award(_rubric(p1), spec) == {"p1": True}


@pytest.mark.parametrize(
    ("work", "expected_marks", "expected_awards"),
    [
        (("method", "24"), 2, {"m": True, "a": True, "sc": False}),
        (("method",), 1, {"m": True, "a": False, "sc": False}),
        (("special case",), 1, {"m": False, "a": False, "sc": True}),
        (("method", "special case"), 1, {"m": True, "a": False, "sc": False}),
        (("special case 2",), 2, {"m": False, "a": False, "sc": False, "sc2": True}),
    ],
)
def test_special_case_replaces_the_main_scheme_and_never_adds_to_it(
    work, expected_marks, expected_awards
):
    m = _point("m", "M", evidence_any=["method"])
    a = _point("a", "B", evidence_any=["24"])
    sc = _point("sc", "SC", evidence_any=["special case"])
    points = [m, a, sc]
    if "sc2" in expected_awards:
        points.append(_point("sc2", "SC", 2, evidence_any=["special case 2"]))
    result = _engine().evaluate(_rubric(*points, tariff=2), _spec(work=work))
    assert result.official_marks == expected_marks
    assert result.awards == expected_awards
    if work == ("method", "special case"):
        assert "special case" in result.reasons["sc"]


def test_special_case_marks_cannot_make_an_unreachable_tariff_reachable():
    m = _point("m", "M", evidence_any=["method"])
    sc = _point("sc", "SC", evidence_any=["special case"])
    with pytest.raises(ValueError, match="unreachable"):
        _engine().award(_rubric(m, sc, tariff=2), _spec(work=("method",)))


def test_reachable_award_sets_include_a_point_implied_without_its_own_dependencies():
    m1 = _point("m1", "M", evidence_any=["m1"])
    m2 = _point("m2", "M", evidence_any=["m2"], depends_on=["m1"])
    a = _point("a", "A", target={"value": 24}, standalone=True, implies=["m2"])
    rubric = _engine().Rubric.model_validate(_rubric(m1, m2, a, tariff=3))
    sets = [frozenset(chosen) for chosen in _engine()._reachable_award_sets(rubric)]
    result = _engine().evaluate(rubric, _spec(answers=("24",)))
    assert result.awards == {"m1": False, "m2": True, "a": True}  # m2 implied, m1 never seen
    assert frozenset({"a", "m2"}) in sets
    assert frozenset({"a"}) not in sets  # a correct answer always carries what it implies
    assert frozenset({"m2"}) not in sets  # m2 on its own still needs m1


def test_special_case_points_cannot_join_a_group():
    points = [
        _point("b", "B", evidence_any=["b"]),
        _point("s", "SC", evidence_any=["s"]),
    ]
    group = {"id": "g", "kind": "either_or", "members": ["b", "s"]}
    with pytest.raises(ValueError, match="special case"):
        _engine().award(_rubric(*points, groups=[group]), _spec(work=("b",)))


def _either_or_rubric(parsed_alternative: bool) -> dict[str, Any]:
    points = [_point(pid, "B", evidence_any=[pid]) for pid in ("p1", "p2", "p3")]
    parsed = [
        AnswerPoint(id="p1", point="p1", marks=1),
        AnswerPoint(id="p2", point="p2", marks=1),
        AnswerPoint(id="p3", point="p3", marks=1, is_alternative=parsed_alternative),
    ]
    return _rubric(
        *points,
        tariff=2,
        groups=[{"id": "g", "kind": "either_or", "members": ["p2", "p3"]}],
        parsed_scheme={"marks": 2, "answer_points": parsed},
        scheme_fidelity="clean",
    )


def test_clean_fidelity_is_checked_on_every_reachable_award_set_not_just_this_response():
    engine = _engine()
    # Only p1 is written, where parsed and official agree (1 == 1); but p2 + p3 together
    # earn 1 officially and 2 from a parsed scheme that lost the either/or flag.
    with pytest.raises(ValueError, match="clean"):
        engine.evaluate(_either_or_rubric(parsed_alternative=False), _spec(work=("p1",)))
    result = engine.evaluate(_either_or_rubric(parsed_alternative=True), _spec(work=("p2", "p3")))
    assert result.official_marks == result.scheme_marks == 1


def _parity_case(rng: random.Random) -> tuple[dict[str, Any], Question, list[str]]:
    """A well-formed rubric whose groups production's flags can express exactly."""
    points: list[dict[str, Any]] = []
    parsed: list[AnswerPoint] = []
    groups: list[dict[str, Any]] = []
    tariff = 0

    def add(pid: str, value: int, *, is_alternative: bool = False, is_optional: bool = False):
        points.append(_point(pid, "B", value, evidence_any=[f"line {pid}"]))
        parsed.append(
            AnswerPoint(
                id=pid,
                point=pid,
                marks=value,
                is_alternative=is_alternative,
                is_optional=is_optional,
            )
        )

    for i in range(rng.randrange(0, 4)):
        value = rng.randrange(1, 4)
        add(f"i{i}", value)
        tariff += value
    for g in range(rng.randrange(0, 3)):  # either/or groups before pools: flags chain backwards
        value = rng.randrange(1, 4)
        members = [f"e{g}_{m}" for m in range(rng.randrange(2, 4))]
        for index, pid in enumerate(members):
            add(pid, value, is_alternative=index > 0)
        groups.append({"id": f"e{g}", "kind": "either_or", "members": members})
        tariff += value
    select_count = None
    if rng.random() < 0.6:  # one pool: production has one select_count per question
        value = rng.randrange(1, 3)
        members = [f"o{m}" for m in range(rng.randrange(2, 6))]
        select_count = rng.randrange(1, len(members) + 1)
        for pid in members:
            add(pid, value, is_optional=True)
        groups.append(
            {"id": "pool", "kind": "any_n", "members": members, "select_count": select_count}
        )
        tariff += value * select_count
    if not points:
        add("i0", 1)
        tariff = 1
    question = Question.model_construct(
        id="1a",
        type=QuestionType.RECALL,
        marks=tariff,
        answer_points=parsed,
        select_count=select_count,
    )
    earned = [p["id"] for p in points if rng.getrandbits(1)]
    return _rubric(*points, tariff=tariff, groups=groups), question, earned


def test_official_group_cap_matches_group_capped_total_on_200_seeded_rubrics():
    engine = _engine()
    rng = random.Random(20261205)
    for index in range(200):
        rubric, question, earned = _parity_case(rng)
        work = tuple(f"line {pid}" for pid in earned)
        official = engine.evaluate(rubric, _spec(work=work)).official_marks
        capped, _ = _group_capped_total(question, set(earned))
        assert official == capped, (index, rubric, earned)


@pytest.mark.parametrize(
    ("fixed", "values", "kind", "select_count", "tariff", "earned", "official", "production"),
    [
        # either/or worth its best member: two low alternatives do not add up to the high one
        ((), (2, 1, 1), "either_or", None, 2, ("p1", "p2"), 1, 2),
        # "any 2 from unequal tariffs" cannot be authored (a counted group has one mark value), so
        # this is the equal-mark case where the pool's room matters: one fixed B2 leaves the
        # pool 2 marks of 4, though the unearned fixed mark does not take them away
        ((2,), (2, 2, 2), "any_n", 2, 4, ("p0", "p1"), 4, 2),
        # "B1 B1 + any 2 from three, max 3": two pool points earn 2, though the fixed B marks
        # leave the pool 1 mark of "room" in production
        ((1, 1), (1, 1, 1), "any_n", 2, 3, ("p0", "p1"), 2, 1),
    ],
)
def test_suspected_production_group_cap_bugs_keep_the_cambridge_official_mark(
    fixed, values, kind, select_count, tariff, earned, official, production
):
    """Official marks follow Cambridge; ``scheme_marks`` follows production; both are reported."""
    ids = [f"p{i}" for i in range(len(values))]
    fixed_ids = [f"f{i}" for i in range(len(fixed))]
    points = [
        _point(pid, "B", v, evidence_any=[pid])
        for pid, v in zip([*fixed_ids, *ids], [*fixed, *values], strict=True)
    ]
    group = {"id": "g", "kind": kind, "members": ids, "select_count": select_count}
    parsed = [
        AnswerPoint(id=pid, point=pid, marks=v) for pid, v in zip(fixed_ids, fixed, strict=True)
    ]
    parsed += [
        AnswerPoint(
            id=pid,
            point=pid,
            marks=v,
            is_alternative=kind == "either_or" and i > 0,
            is_optional=kind == "any_n",
        )
        for i, (pid, v) in enumerate(zip(ids, values, strict=True))
    ]
    rubric = _rubric(
        *points,
        tariff=tariff,
        groups=[group],
        parsed_scheme={"marks": tariff, "select_count": select_count, "answer_points": parsed},
        scheme_fidelity="mismatch",
        fidelity_note="production's group cap differs from the MS rule on this structure",
    )
    question = Question.model_construct(
        id="1a",
        type=QuestionType.RECALL,
        marks=tariff,
        answer_points=parsed,
        select_count=select_count,
    )
    result = _engine().evaluate(rubric, _spec(work=earned))
    assert result.official_marks == official
    assert result.scheme_marks == production == _group_capped_total(question, set(earned))[0]


def _normal_rubric() -> dict[str, Any]:
    normal = _point(
        "normal",
        "B",
        criteria=[
            {"measure": "angle_to_surface_deg", "min": 88, "max": 92},
            {"measure": "start_offset_mm", "max": 1.5},
        ],
    )
    label = _point("label", "B", evidence_any=["normal"])
    return _rubric(normal, label, tariff=2)


def _drawing(**measures: float) -> dict[str, Any]:
    return {"region": "diagram", "measures": measures}


@pytest.mark.parametrize(
    ("measures", "expected"),
    [
        ({"angle_to_surface_deg": 90.4, "start_offset_mm": 0.3}, True),
        ({"angle_to_surface_deg": 88.0, "start_offset_mm": 1.5}, True),
        ({"angle_to_surface_deg": 75.0, "start_offset_mm": 0.3}, False),
        ({"angle_to_surface_deg": 90.0, "start_offset_mm": 4.0}, False),
        ({"angle_to_surface_deg": 90.0}, False),
    ],
)
def test_drawing_criteria_are_withheld_when_the_drawn_geometry_breaks_them(measures, expected):
    spec = _spec()
    spec["blocks"].append(_drawing(**measures))
    result = _engine().evaluate(_normal_rubric(), spec)
    assert result.awards == {"normal": expected, "label": False}
    assert not result.blank
    if not expected:
        assert (
            "angle_to_surface_deg" in result.reasons["normal"]
            or "start_offset_mm" in (result.reasons["normal"])
        )


def test_two_drawings_must_both_meet_a_criterion_and_labels_select_one():
    spec = _spec()
    good = {"angle_to_surface_deg": 90.0, "start_offset_mm": 0.1}
    spec["blocks"] += [_drawing(**good), _drawing(**(good | {"angle_to_surface_deg": 70.0}))]
    assert _engine().award(_normal_rubric(), spec)["normal"] is False
    labelled = _normal_rubric()
    for criterion in labelled["points"][0]["criteria"]:
        criterion["label"] = "at P"
    spec["blocks"][0]["label"] = "at P"
    assert _engine().award(labelled, spec)["normal"] is True


def test_struck_drawing_counts_unless_replaced():
    spec = _spec()
    bad = {"angle_to_surface_deg": 70.0, "start_offset_mm": 0.1}
    good = {"angle_to_surface_deg": 90.0, "start_offset_mm": 0.1}
    spec["blocks"] += [_drawing(**bad), _drawing(**good)]
    strike: dict[str, Any] = {"block": 0, "line": 0}
    spec["strikes"] = [strike]
    assert _engine().award(_normal_rubric(), spec)["normal"] is False
    strike["replaced_by"] = {"block": 1, "line": 0}
    assert _engine().award(_normal_rubric(), spec)["normal"] is True


def test_table_cells_are_evidence_and_never_final_answers():
    heading = _point("heading", "B", evidence_any=["t / s"], contradicts_any=["t s"])
    dp = _point("dp", "B", criteria=[{"measure": "cells_written", "min": 3}])
    value = _point("v", "A", standalone=True, target={"value": 12.5})
    rubric = _rubric(heading, dp, value, tariff=3)
    spec = _spec(answers=("12.5",))
    spec["blocks"].append(  # after the answer: a table value never spoils it (no isw here)
        {"region": "table", "lines": ["t / s", "12.5", "= 9"], "measures": {"cells_written": 3.0}}
    )
    assert _engine().award(rubric, spec) == {"heading": True, "dp": True, "v": True}
    spec["blocks"][-1]["measures"] = {"cells_written": 2.0}
    spec["blocks"][-1]["lines"][0] = "t s"
    assert _engine().award(rubric, spec) == {"heading": False, "dp": False, "v": True}
    table_only = _spec()
    table_only["blocks"].append({"region": "table", "lines": ["12.5"]})
    assert _engine().award(rubric, table_only)["v"] is False


def test_text_written_on_a_drawing_is_evidence_and_can_be_struck_separately():
    labels = _point("labels", "B", evidence_any=["t / s"], contradicts_any=["s / t"])
    line = _point("line", "B", criteria=[{"measure": "labels_drawn", "min": 2}])
    rubric = _rubric(labels, line, tariff=2)
    spec = _spec()
    spec["blocks"].append(
        {"region": "grid", "lines": ["s / t", "t / s"], "measures": {"labels_drawn": 2.0}}
    )
    assert _engine().award(rubric, spec) == {"labels": False, "line": True}
    spec["strikes"] = [{"block": 0, "line": 1, "replaced_by": {"block": 0, "line": 2}}]
    result = _engine().evaluate(rubric, spec)
    assert result.awards == {"labels": True, "line": True}
    assert result.canonical_answer == ""
    assert result.final_value is None


@pytest.mark.parametrize(
    ("compute", "typed", "answer", "expected"),
    [
        ("12 * sin_deg(40)", 7.71, "7.71", True),
        ("12 * cos_deg(40)", 9.19, "9.19", True),
        ("atan_deg(3 / 4)", 36.9, "36.9", True),
        ("acos_deg((49 + 64 - 25) / (2 * 7 * 8))", 38.2, "38.2", True),
        ("log10(1000)", 3, "3", True),
        ("ln(exp(2))", 2, "2", True),
        ("12 * sin_deg(40)", 7.71, "7.8", False),
    ],
)
def test_compute_supports_degree_trigonometry_and_logs(compute, typed, answer, expected):
    p1 = _point("p1", "A", standalone=True, target={"value": typed, "tol_abs": 0.05})
    rubric = _rubric(p1, compute=compute)
    assert _engine().award(rubric, _spec(answers=(answer,))) == {"p1": expected}


def test_trigonometric_compute_still_checks_the_typed_rounding():
    p1 = _point("p1", "A", standalone=True, target={"value": 7.8})
    with pytest.raises(ValueError, match="does not match computed"):
        _engine().award(_rubric(p1, compute="12 * sin_deg(40)"), _spec(answers=("7.8",)))


@pytest.mark.parametrize(
    ("point", "message"),
    [
        (
            _point("p", "B", evidence_any=["x"], criteria=[{"measure": "m", "max": 1}]),
            "exactly one",
        ),
        (
            _point(
                "p",
                "A",
                standalone=True,
                target={"value": 1},
                criteria=[{"measure": "m", "max": 1}],
            ),
            "criteria",
        ),
        (
            _point("p", "M", evidence_any=["x"], criteria=[{"measure": "m", "max": 1}]),
            "exactly one",
        ),
        (_point("p", "B", criteria=[{"measure": "m"}]), "bound"),
        (_point("p", "B", criteria=[{"measure": "m", "min": 2, "max": 1}]), "low to high"),
    ],
)
def test_malformed_criteria_fail_closed(point, message):
    with pytest.raises(ValueError, match=message):
        _engine().award(_rubric(point), _spec(work=("x",)))


def test_missing_parsed_scheme_does_not_invent_scheme_mark_or_fidelity():
    rubric = _rubric(_point("p1", "B", evidence_any=["yes"]))
    row = _engine().truth_row(rubric, _spec(answers=("yes",)), paper_id="paper", page=1, render={})
    assert row["official_marks"] == 1
    assert row["scheme_marks"] is None
    assert row["scheme_fidelity"] == "unverified"


@pytest.mark.parametrize("answer", ["2/x - 1", "2x + 1", "2 - x", "3 × 4"])
def test_an_expression_answer_is_never_read_as_its_leading_number(answer):
    p1 = _point("p1", "A", standalone=True, target={"value": 2})
    result = _engine().evaluate(_rubric(p1), _spec(answers=(answer,)))
    assert result.awards == {"p1": False}
    assert "no numeric final answer" in result.reasons["p1"]
    assert result.final_value is None


def test_a_non_numeric_line_beside_the_answer_is_not_a_second_value():
    p1 = _point("p1", "A", standalone=True, target={"value": 5})
    result = _engine().evaluate(_rubric(p1), _spec(answers=("5", "2x + 1")))
    assert result.awards == {"p1": True}
    assert result.final_value == 5


_BIG = {"value": 204000000}


@pytest.mark.parametrize(
    ("answer", "target", "expected"),
    [
        ("2.04e+8", _BIG, True),
        ("2.04E+08", _BIG, True),
        ("2.04e8", _BIG, True),
        ("2.04e-3", {"value": "0.00204"}, True),
        ("2.04 \N{MULTIPLICATION SIGN} 10^+8", _BIG, True),
        ("2.04e+8 m", _BIG | {"unit": "m", "unit_required": True}, True),
        ("3 m s^+1", {"value": 3, "unit": "m s^+1", "unit_required": True}, True),
        ("3 m^+2", {"value": 3, "unit": "m^+2", "unit_required": True}, True),
        ("2.04e+9", _BIG, False),
        ("2.04e+99999", _BIG, False),  # refused outright, never computed
        ("2.04e+x", {"value": "2.04"}, False),  # a variable exponent is an expression
        ("2.04 + 8", {"value": "2.04"}, False),
    ],
)
def test_a_signed_exponent_is_not_an_expression(answer, target, expected):
    p1 = _point("p1", "A", standalone=True, target=target)
    assert _engine().award(_rubric(p1), _spec(answers=(answer,))) == {"p1": expected}


def test_follow_through_never_takes_an_expression_as_the_earlier_value():
    engine = _engine()
    earlier = engine.evaluate(
        _rubric(_point("p1", "A", standalone=True, target={"value": 2}), leaf_id="1a"),
        _spec(answers=("2/x - 1",), leaf_id="1a"),
    )
    assert earlier.final_value is None
    rubric = _rubric(
        _point("p1", "A", standalone=True, target={"value": 6}),
        leaf_id="1b",
        inputs={"a": 3},
        compute="a*2",
        ft_from={"leaf": "1a", "symbol": "a"},
        ft_guard="a > 0",
    )
    result = engine.evaluate(rubric, _spec(answers=("4",), leaf_id="1b"), {"1a": earlier})
    assert result.awards == {"p1": False}
    assert result.ft_from is None


@pytest.mark.parametrize(
    ("answer", "target", "flags", "expected"),
    [
        ("36 2/3", {"value": "110/3"}, {}, True),
        ("36 2/3 %", {"value": "110/3", "unit": "%", "unit_required": True}, {}, True),
        ("\N{MINUS SIGN}1 1/2", {"value": "-3/2"}, {}, True),
        ("36 4/6", {"value": "110/3"}, {"cao": True}, False),
        ("1 200/3", {"value": 400}, {}, True),
        ("1 200", {"value": 1200}, {}, True),
    ],
)
def test_a_mixed_number_is_one_value(answer, target, flags, expected):
    p1 = _point("p1", "A", standalone=True, target=target)
    result = _engine().evaluate(_rubric(p1, flags=flags), _spec(answers=(answer,)))
    assert result.awards == {"p1": expected}
    if flags.get("cao") and not expected:
        assert "simplest form" in result.reasons["p1"]


def test_a_mixed_number_in_later_working_spoils_without_isw():
    p1 = _point("p1", "A", standalone=True, target={"value": 36.7})
    spec = _spec()
    spec["blocks"] = [
        {"region": "answer", "text": "36.7"},
        {"region": "working", "lines": ["= 36 1/3"]},
    ]
    result = _engine().evaluate(_rubric(p1), spec)
    assert result.awards == {"p1": False}
    assert "isw" in result.reasons["p1"]
    assert _engine().evaluate(_rubric(p1, flags={"isw": True}), spec).awards == {"p1": True}


@pytest.mark.parametrize(
    ("answer", "target", "expected"),
    [
        ("-273", {"value": -273}, True),
        ("\N{MINUS SIGN}273", {"value": -273}, True),
        ("\N{EN DASH}273", {"value": -273}, True),
        ("= \N{EN DASH}273", {"value": -273}, True),
        ("\N{EN DASH}273 \N{DEGREE SIGN}C", {"value": -273, "unit": "\N{DEGREE SIGN}C"}, True),
        ("\N{EN DASH}1 1/2", {"value": "-3/2"}, True),
        ("\N{EN DASH}273", {"value": 273}, False),
        ("2 \N{EN DASH} x", {"value": 2}, False),
    ],
)
def test_an_en_dash_or_unicode_minus_is_a_negative_sign(answer, target, expected):
    p1 = _point("p1", "A", standalone=True, target=target)
    assert _engine().award(_rubric(p1), _spec(answers=(answer,))) == {"p1": expected}


_DOLLARS = {"value": 27.8, "unit": "dollars", "unit_aliases": ["dollar", "USD"]}
_POUNDS = {"value": 250, "unit": "pounds", "unit_aliases": ["pound"]}


@pytest.mark.parametrize(
    ("answer", "target", "expected"),
    [
        ("$27.80", _DOLLARS, True),
        ("= $27.80", _DOLLARS, True),
        ("$ 27.80", _DOLLARS, True),
        ("$27.80", _DOLLARS | {"unit_required": True}, True),
        ("$27.80 dollars", _DOLLARS, True),
        ("\N{POUND SIGN}27.80", _DOLLARS, False),
        ("$27.80 cm", _DOLLARS, False),
        ("\N{POUND SIGN}250", _POUNDS, True),
        ("\N{POUND SIGN}250", _POUNDS | {"unit_required": True}, True),
        ("\N{POUND SIGN}250", {"value": 250}, False),
        ("$27.80", {"value": 27.8, "unit": "cm"}, False),
        ("$26.80", _DOLLARS, False),
    ],
)
def test_a_currency_prefix_is_read_as_the_unit(answer, target, expected):
    p1 = _point("p1", "A", standalone=True, target=target)
    assert _engine().award(_rubric(p1), _spec(answers=(answer,))) == {"p1": expected}


def test_a_struck_answer_replaced_by_working_takes_the_replacement_as_its_answer():
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    spec = _spec(
        answers=("28",),
        work=("= 24",),
        strikes=[{"block": 1, "line": 0, "replaced_by": {"block": 0, "line": 0}}],
    )
    result = _engine().evaluate(_rubric(p1), spec)
    assert result.awards == {"p1": True}
    assert result.canonical_answer == "= 24"
    assert result.final_value == 24
    assert result.crossed_out is True


@pytest.mark.parametrize(
    ("work", "answers", "strikes", "expected"),
    [
        (("= 12", "= 24"), ("24",), [{"block": 0, "line": 0}], False),
        ((), ("28\n24",), [{"block": 0, "line": 0}], True),
        (
            ("= 12", "= 24"),
            ("24",),
            [{"block": 0, "line": 0, "replaced_by": {"block": 0, "line": 1}}],
            True,
        ),
        (("= 24",), ("24",), [], False),
        ((), ("28",), [{"block": 0, "line": 0}], False),
    ],
)
def test_crossed_out_means_struck_and_replaced(work, answers, strikes, expected):
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    result = _engine().evaluate(_rubric(p1), _spec(answers=answers, work=work, strikes=strikes))
    assert result.crossed_out is expected


def _two_slots() -> dict[str, Any]:
    x = _point("x", "A", standalone=True, slot=0, target={"value": 3})
    y = _point("y", "A", standalone=True, slot=1, target={"value": 5})
    return _rubric(x, y, tariff=2)


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (("3", "5"), {"x": True, "y": True}),
        (("5", "3"), {"x": False, "y": False}),
        (("3",), {"x": True, "y": False}),
        (("3", "5", "4"), {"x": True, "y": True}),
        (("-", "5"), {"x": False, "y": True}),
    ],
)
def test_slotted_targets_read_only_their_own_answer_block(answers, expected):
    result = _engine().evaluate(_two_slots(), _spec(answers=answers))
    assert result.awards == expected
    assert result.official_marks == sum(expected.values())
    if answers == ("3",):
        assert "slot 1" in result.reasons["y"]


def test_a_struck_answer_is_replaced_only_within_its_own_slot():
    spec = _spec(answers=("3", "5"), strikes=[{"block": 0, "line": 0}])
    assert _engine().award(_two_slots(), spec) == {"x": True, "y": True}
    control = _rubric(_point("y", "A", standalone=True, target={"value": 5}))
    result = _engine().evaluate(control, spec)  # slot-less: block 0 is superseded by block 1
    assert result.awards == {"y": True}
    assert result.canonical_answer == "5"


@pytest.mark.parametrize(
    "point",
    [
        _point("b", "B", slot=0, criteria=[{"measure": "m", "min": 1}]),
        _point("d", "dep", slot=0, depends_on=["m"]),
    ],
)
def test_a_slot_needs_evidence_or_a_target(point):
    rubric = _rubric(_point("m", "M", evidence_any=["x"]), point, tariff=2)
    with pytest.raises(ValueError, match="a slot needs evidence_any or a target"):
        _engine().award(rubric, _spec(work=("x",)))


def _spoil_rubric() -> dict[str, Any]:
    p1 = _point("p1", "B", 2, slot=0, evidence_any=["14x - 22"])
    x2 = _point("x2", "B", 1, evidence_any=["14x - 22"])
    group = {"id": "g", "kind": "either_or", "members": ["p1", "x2"]}
    return _rubric(p1, x2, tariff=2, groups=[group])


@pytest.mark.parametrize(
    ("work", "answers", "expected", "marks", "why"),
    [
        (("14x - 22",), ("14x - 20",), {"p1": False, "x2": True}, 1, "evidence not written"),
        ((), ("14x - 22\n14x - 20",), {"p1": False, "x2": True}, 1, "contradiction"),
        (("7x - 11",), ("14x - 22",), {"p1": True, "x2": True}, 2, "evidence"),
        (("14x - 22",), (), {"p1": False, "x2": True}, 1, "slot 0"),
    ],
)
def test_slotted_evidence_must_be_the_whole_answer_in_its_slot(work, answers, expected, marks, why):
    result = _engine().evaluate(_spoil_rubric(), _spec(work=work, answers=answers))
    assert result.awards == expected
    assert result.official_marks == marks
    assert why in result.reasons["p1"]


@pytest.mark.parametrize(
    ("answers", "expected"), [(("0.044", "0.067"), False), (("0.067", "0.044"), True)]
)
def test_slotted_evidence_reads_its_own_slot(answers, expected):
    g1 = _point("g1", "B", slot=0, evidence_any=["0.067"])
    assert _engine().award(_rubric(g1), _spec(answers=answers)) == {"g1": expected}


def _show_that_rubric(**fields: Any) -> dict[str, Any]:
    m = _point("m", "M", evidence_any=["F = 0.16 × 18 / 0.12"])
    a = _point("a", "A", depends_on=["m"], target={"value": 24})
    return _rubric(m, a, tariff=2, **fields)


def test_show_that_reads_the_last_working_line_as_the_final_answer():
    engine = _engine()
    rubric = _show_that_rubric(show_that=True)
    result = engine.evaluate(rubric, _spec(work=("F = 0.16 × 18 / 0.12", "= 24")))
    assert result.awards == {"m": True, "a": True}
    assert result.official_marks == 2
    assert result.final_value == 24
    assert result.canonical_answer == "= 24"
    later = engine.evaluate(rubric, _spec(work=("F = 0.16 × 18 / 0.12", "= 24", "= 12")))
    assert later.awards == {"m": True, "a": False}  # the last line is the answer
    not_a_value = engine.evaluate(rubric, _spec(work=("= 24", "F = 0.16 × 18 / 0.12")))
    assert not_a_value.awards == {"m": True, "a": False}


def test_show_that_slot_zero_evidence_is_the_last_line():
    form = "5x² - 15x - 8 = 0"
    m = _point("m", "M", evidence_any=["3x(5x - 1) = 2x² + 8"])
    p4 = _point("p4", "dep", depends_on=["m"], slot=0, evidence_any=[form])
    rubric = _rubric(m, p4, tariff=2, show_that=True)
    ends_on_form = _spec(work=("3x(5x - 1) = 2x² + 8", form))
    assert _engine().award(rubric, ends_on_form) == {"m": True, "p4": True}
    copied_first = _spec(work=(form, "3x(5x - 1) = 2x² + 8"))
    assert _engine().award(rubric, copied_first) == {"m": True, "p4": False}


def test_show_that_has_one_final_answer():
    p = _point("p", "B", slot=1, evidence_any=["x"])
    with pytest.raises(ValueError, match="show_that has one final answer"):
        _engine().award(_rubric(p, show_that=True), _spec(work=("x",)))


@pytest.mark.parametrize(
    ("blocks", "expected"),
    [
        (
            [{"region": "working", "lines": ["F = ma", "= 24"]}, {"region": "answer", "text": "-"}],
            True,
        ),
        ([{"region": "working", "lines": ["F = ma", "= 24"]}], True),
        (
            [{"region": "working", "lines": ["= 24", "F = ma"]}, {"region": "answer", "text": "-"}],
            False,
        ),
        ([{"region": "working", "lines": ["= 24"]}, {"region": "answer", "text": "28"}], False),
        (
            [{"region": "working", "lines": ["= 28", "= 24"]}, {"region": "answer", "text": ""}],
            True,
        ),
    ],
)
def test_a_blank_answer_line_is_credited_from_the_last_working_line(blocks, expected):
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    spec = {"leaf_id": "1a", "class": "test", "blocks": blocks}
    result = _engine().evaluate(_rubric(p1), spec)
    assert result.awards == {"p1": expected}
    if expected:
        assert result.final_value == 24
        assert result.canonical_answer == "= 24"


@pytest.mark.parametrize(
    ("answers", "strikes"),
    [
        (("28",), []),  # a wrong answer line is not blank
        (("28",), [{"block": 1, "line": 0}]),  # nor is one struck with nothing written instead
        (("see working",), []),  # nor words
        (("-", "28"), []),  # one blank answer block does not blank the other
    ],
)
def test_a_working_answer_is_credited_only_when_every_answer_line_is_blank(answers, strikes):
    p1 = _point("p1", "A", standalone=True, target={"value": 24})
    blocks = [{"region": "working", "lines": ["F = ma", "= 24"]}]
    blocks += [{"region": "answer", "text": text} for text in answers]
    spec = {"leaf_id": "1a", "class": "test", "blocks": blocks, "strikes": strikes}
    assert _engine().award(_rubric(p1), spec) == {"p1": False}


def test_a_credited_working_answer_takes_the_printed_unit_of_the_blank_answer_line():
    target = {"value": 24, "unit": "N", "unit_required": True}
    p1 = _point("p1", "A", standalone=True, target=target)
    work = {"region": "working", "lines": ["= 24"]}
    printed = {"region": "unit_line", "text": "", "printed_unit": "N"}
    bare = {"region": "unit_line", "text": ""}
    spec = {"leaf_id": "1a", "class": "test", "blocks": [work, printed]}
    assert _engine().award(_rubric(p1), spec) == {"p1": True}
    assert _engine().award(_rubric(p1), spec | {"blocks": [work, bare]}) == {"p1": False}


_SPEED = {"value": 11.5, "unit": "m/s", "unit_required": True, "unit_aliases": ["m s⁻¹"]}


@pytest.mark.parametrize(
    ("work", "answer", "expected"),
    [
        (("v = d / t", "= 11.5 m/s"), "11.5", True),  # 0625_s25_43/1a: unit only in the working
        (("= 11.50 m s⁻¹",), "11.5", True),  # same value, another spelling and a unit alias
        (("= 11.5 m/s", "= 12"), "11.5", True),  # a later line with another value is not the one
        (("= 11.5 m/s",), "= 11.5", True),
        (("= 11.5 s", "= 11.5 m/s"), "11.5", True),  # the last line stating the value decides
        (("= 11.5 m/s",), "11.5 m/s", True),  # a unit on the answer line is read as before
        (("= 11.5 m/s",), "11.5 kg", False),  # a wrong unit on the answer line is not rescued
        (("= 11.5 m/s", "= 11.5 s"), "11.5", False),  # the last line stating the value is wrong
        (("= 11.5 m/s", "= 11.5"), "11.5", False),  # ... or has no unit at all
        (("= 11.5",), "11.5", False),  # no unit anywhere
        (("= 12 m/s",), "11.5", False),  # the unit belongs to another value
        (("v = 11.5 m/s",), "11.5", True),  # the last "= value unit" segment of any working line
        (("v = d / t = 23 / 2 = 11.5 m/s",), "11.5", True),
        (("v = 11.5 m/s = 12",), "11.5", False),  # the last segment is another value
        (("v = 11.5 s",), "11.5", False),  # ... or the wrong unit
        (("x < 11.5 m/s",), "11.5", False),  # an inequality does not state a value
        (("= 11.5 M/S",), "11.5", True),  # 0625 accepts a unit's wrong case
        ((), "11.5", False),
    ],
)
def test_a_unit_written_only_in_the_working_is_credited(work, answer, expected):
    p1 = _point("p1", "A", standalone=True, target=_SPEED)
    assert _engine().award(_rubric(p1), _spec(answers=(answer,), work=work)) == {"p1": expected}


_DECELERATION = {
    "value": 5.7,
    "tol_abs": 0.05,
    "unit": "m/s²",
    "unit_required": True,
    "unit_aliases": ["m s⁻²", "m s-2"],
}


@pytest.mark.parametrize(
    ("unit", "written", "expected"),
    [
        # The case of a unit's symbols is forgiven (0625 schemes), but never when it is the case of
        # an SI prefix, which changes the unit: milli (m) against mega (M), pico against peta.
        ("mW", "mW", True),
        ("mW", "MW", False),
        ("MW", "mW", False),
        ("MW", "MW", True),
        ("mm", "Mm", False),
        ("Mm", "mm", False),
        ("ms", "Ms", False),
        ("mg", "Mg", False),
        ("mV", "MV", False),
        ("pF", "PF", False),
        ("mm/s", "Mm/s", False),  # in a compound unit too
        ("m/s", "M/S", True),
        # ... while a case error that changes no prefix is accepted: the scheme's own example.
        ("Pa", "pA", True),
        ("kW", "KW", True),
        ("kg", "KG", True),
        ("cm", "CM", True),
        ("°C", "°c", True),
    ],
)
@pytest.mark.parametrize("where", ["answer line", "working"])
def test_unit_case_is_forgiven_unless_it_is_the_case_of_an_si_prefix(
    unit, written, expected, where
):
    target = {"value": 5, "unit": unit, "unit_required": True}
    p1 = _point("p1", "A", standalone=True, target=target)
    if where == "answer line":
        spec = _spec(answers=(f"5 {written}",))
    else:
        spec = _spec(answers=("5",), work=(f"= 5 {written}",))
    assert _engine().award(_rubric(p1), spec) == {"p1": expected}


@pytest.mark.parametrize(
    ("work", "answer", "marks"),
    [
        # 0625_s25_43 1c, a = 20 / 3.5 = 5.7 m/s²: the four shapes of the unit-in-working case.
        (("a = 17 / 3 = 5.7 m/s²",), "5.7", 3),  # last segment of a line that starts with a letter
        (("= 5.7 m/s²",), "5.7 M/S²", 3),  # the wrong case on the answer line is accepted
        (("= 5.7 m/s²",), "5.7 m/s", 0),  # a wrong unit on the answer line is not rescued
        (("= 5.7 m/s",), "5.7", 0),  # the working's unit is wrong
    ],
)
def test_0625_s25_43_1c_unit_in_the_working_examples(work, answer, marks):
    p1 = _point("p1", "A", 3, standalone=True, target=_DECELERATION)
    rubric = _rubric(p1, tariff=3, flags={"isw": True})
    result = _engine().evaluate(rubric, _spec(answers=(answer,), work=work))
    assert result.official_marks == marks


@pytest.mark.parametrize(
    ("printed", "expected"),
    [(None, True), ("", True), ("m/s", True), ("M/S", True), ("s", False)],
)
def test_a_printed_unit_on_the_answer_line_is_not_overridden_by_the_working(printed, expected):
    p1 = _point("p1", "A", standalone=True, target=_SPEED)
    work = {"region": "working", "lines": ["= 11.5 m/s"]}
    answer = {"region": "unit_line", "text": "11.5", "printed_unit": printed}
    spec = {"leaf_id": "1a", "class": "test", "blocks": [work, answer]}
    assert _engine().award(_rubric(p1), spec) == {"p1": expected}


def test_a_unit_in_the_working_does_not_rescue_a_value_the_target_refuses():
    p1 = _point("p1", "A", standalone=True, target=_SPEED | {"value": 12})
    work = ("= 11.5 m/s",)
    assert _engine().award(_rubric(p1), _spec(answers=("11.5",), work=work)) == {"p1": False}


def test_a_currency_written_only_in_the_working_is_the_unit():
    target = {"value": 27.8, "unit": "dollars", "unit_required": True}
    p1 = _point("p1", "A", standalone=True, target=target)
    assert _engine().award(_rubric(p1), _spec(answers=("27.80",), work=("= $27.80",))) == {
        "p1": True
    }
    pounds = _spec(answers=("27.80",), work=("= \N{POUND SIGN}27.80",))
    assert _engine().award(_rubric(p1), pounds) == {"p1": False}


def _best_n_rubric(*extra: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """``0625_s25_43/4a`` in small: name any three of a, b, c, d; x, y and z are authored wrong."""
    points = [
        _point("p1", "B", evidence_any=["a"], contradicts_any=["x"]),
        _point("p2", "B", evidence_any=["b"]),
        _point("p3", "B", evidence_any=["c"]),
        _point("p4", "B", evidence_any=["d"], contradicts_any=["y", "z"]),
    ]
    group = {"id": "g", "kind": "any_n", "members": ["p1", "p2", "p3", "p4"], "select_count": 3}
    fields.setdefault("tariff", 3)
    return _rubric(*points, *extra, groups=[group], **fields)


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ("a\nb\nc", 3),
        ("a\nb\nc\ny", 3),  # a wrong extra costs nothing: the old list rule is retired
        ("a\nb\nc\nd\ny", 3),  # four right: capped at three
        ("a\nb\nc\nq", 3),
        ("a\nb\nc\ny z", 3),
        ("a\nb\nc\nY", 3),
        ("a\nb\nc\ny\nz", 3),
        ("a\nb\ny\nz\nx", 1),  # p1 is contradicted by x, as any B point is
        ("a\nb\nc\nx", 2),
        ("b\nc\nd\nx", 3),
        ("a\nb", 2),
    ],
)
def test_an_any_n_group_pays_its_best_n_members_and_wrong_extras_cost_nothing(lines, expected):
    result = _engine().evaluate(_best_n_rubric(), _spec(answers=(lines,)))
    assert result.official_marks == expected


def test_any_n_reads_the_lines_that_still_stand():
    rubric = _best_n_rubric()
    engine = _engine()
    wrong_in_working = _spec(work=("y",), answers=("a\nb\nc",))
    assert engine.evaluate(rubric, wrong_in_working).official_marks == 3
    right_in_working = _spec(work=("a", "b", "c"), answers=("y",))
    assert engine.evaluate(rubric, right_in_working).official_marks == 3
    struck = _spec(answers=("a\nb\nc\ny",), strikes=[{"block": 0, "line": 3}])
    assert engine.evaluate(rubric, struck).official_marks == 3


def test_an_any_n_group_only_touches_its_own_group():
    q = _point("q", "B", evidence_any=["q"])
    rubric = _best_n_rubric(q, tariff=4)
    result = _engine().evaluate(rubric, _spec(answers=("a\nb\nc\ny\nq",)))
    assert result.official_marks == 4
    assert result.awards["q"]


def test_an_any_n_special_case_replaces_the_main_scheme_when_it_earns_more():
    sc = _point("sc", "SC", 3, evidence_any=["sc"])
    result = _engine().evaluate(_best_n_rubric(sc), _spec(answers=("a\nb\nsc",)))
    assert result.official_marks == 3
    assert result.awards == {"p1": False, "p2": False, "p3": False, "p4": False, "sc": True}
    main = _engine().evaluate(_best_n_rubric(sc), _spec(answers=("a\nb\nc\nsc",)))
    assert main.official_marks == 3
    assert main.awards["p1"]
    assert not main.awards["sc"]


def test_the_retired_list_rule_is_refused_not_ignored():
    group = {"id": "g", "kind": "any_n", "members": ["p1", "p2"], "select_count": 1}
    points = [_point(pid, "B", evidence_any=[pid]) for pid in ("p1", "p2")]
    rubric = _rubric(*points, groups=[{**group, "list_rule": True}])
    with pytest.raises(ValueError, match="list_rule"):
        _engine().award(rubric, _spec(work=("p1",)))
    assert "list_rule" not in _engine().Group.model_fields


def test_an_any_n_group_can_claim_a_clean_scheme_against_a_select_count():
    parsed = [AnswerPoint(id=f"p{i}", point=f"p{i}", marks=1) for i in range(1, 5)]
    rubric = _best_n_rubric(
        parsed_scheme={"marks": 3, "select_count": 3, "answer_points": parsed},
        scheme_fidelity="clean",
    )
    result = _engine().evaluate(rubric, _spec(answers=("a\nb\nc\nd",)))
    assert (result.official_marks, result.scheme_marks) == (3, 3)


def _first_n_rubric(*extra: dict[str, Any], kind: str = "first_n", **group: Any) -> dict[str, Any]:
    """``0625_s25_43/9c`` in small: any two of four, one mark each; x1, x2 have contradictions."""
    points = [
        _point(
            "x1",
            "B",
            evidence_any=["less power is lost"],
            contradicts_any=["more power is lost"],
        ),
        _point(
            "x2",
            "B",
            evidence_any=["thinner cables can be used"],
            contradicts_any=["thicker cables can be used"],
        ),
        _point("x3", "B", evidence_any=["pylons can be further apart"]),
        _point("x4", "B", evidence_any=["energy can be sent a longer distance"]),
    ]
    group = {
        "id": "g1",
        "kind": kind,
        "members": ["x1", "x2", "x3", "x4"],
        "select_count": 2,
    } | group
    return _rubric(*points, *extra, tariff=2, groups=[group])


_X1, _X2, _X3, _X4 = (
    "less power is lost",
    "thinner cables can be used",
    "pylons can be further apart",
    "energy can be sent a longer distance",
)


@pytest.mark.parametrize(
    ("lines", "marks"),
    [
        # Report part 2, n = 2: right/wrong/right under best-n gave 2, Cambridge gives 1.
        ((_X2, "cables are cheap", _X3), 1),
        (("wear sunglasses", "wear a lab coat", _X2), 0),  # wrong, wrong, right
        ((_X2, _X3, "cables are heavy"), 2),  # right, right, wrong
        (("cables are heavy", _X2, _X3), 1),  # wrong, right, right
        ((_X2, _X3, _X4), 2),  # a third right response is beyond n and earns nothing
        ((_X2, _X3, "more power is lost"), 2),  # an authored wrong answer after n costs nothing
        (("more power is lost", _X2, _X3), 1),  # ... but it counts as response one when first
        ((_X2, _X2, _X3), 1),  # a repeat is a response, but one point is one mark
        ((_X1, "more power is lost", _X2), 1),  # a contradicting pair is one incorrect response
        ((_X2, "thicker cables can be used", _X3), 1),  # ... in whichever order they come
        (("thicker cables can be used", _X3, _X2), 1),  # ... and wherever the partner comes
        ((_X3, _X4, _X2, "thicker cables can be used"), 2),  # the pair is beyond n: nothing lost
        ((), 0),
    ],
)
def test_a_first_n_group_credits_one_mark_per_distinct_point_among_the_first_n_responses(
    lines, marks
):
    spec = _spec(answers=("\n".join(lines),))
    assert _engine().evaluate(_first_n_rubric(), spec).official_marks == marks


def test_a_first_n_group_reads_each_answer_block_line_in_order():
    spec = _spec(answers=("cables are heavy", f"{_X2}\n{_X3}"))
    result = _engine().evaluate(_first_n_rubric(), spec)
    assert result.official_marks == 1
    assert result.awards == {"x1": False, "x2": True, "x3": False, "x4": False}
    assert "first 2 responses" in result.reasons["x3"]


def test_the_same_lines_earn_more_under_best_n_than_under_first_n():
    lines = ("cables are heavy", "cables are cheap", _X2, _X3)
    spec = _spec(answers=("\n".join(lines),))
    assert _engine().evaluate(_first_n_rubric(), spec).official_marks == 0
    assert _engine().evaluate(_first_n_rubric(kind="any_n"), spec).official_marks == 2


@pytest.mark.parametrize(("ignore", "marks"), [((), 1), (("cables are heavy",), 2)])
def test_a_line_authored_as_ignore_does_not_count_towards_n(ignore, marks):
    rubric = _first_n_rubric(ignore_any=list(ignore))
    spec = _spec(answers=(f"cables are heavy\n{_X2}\n{_X3}",))
    assert _engine().evaluate(rubric, spec).official_marks == marks


def test_a_first_n_response_is_an_answer_line_that_still_stands():
    engine, rubric = _engine(), _first_n_rubric()
    in_working = _spec(work=(_X2, _X3), answers=("cables are heavy",))
    assert engine.evaluate(rubric, in_working).official_marks == 0  # working is not a response
    struck = _spec(answers=(f"{_X2}\ncables are heavy\n{_X3}",), strikes=[{"block": 0, "line": 1}])
    assert engine.evaluate(rubric, struck).official_marks == 2  # a struck line is no response


def test_first_n_only_touches_its_own_group():
    q = _point("q", "B", evidence_any=["q"])
    rubric = _first_n_rubric(q)
    rubric["tariff"] = 3
    spec = _spec(answers=(f"cables are heavy\ncables are cheap\n{_X2}\nq",))
    result = _engine().evaluate(rubric, spec)
    assert result.official_marks == 1
    assert result.awards["q"]


def test_first_n_follows_a_special_case_that_beats_the_main_scheme():
    sc = _point("sc", "SC", 2, evidence_any=["sc"])
    spec = _spec(answers=(f"cables are heavy\ncables are cheap\n{_X2}\nsc",))
    result = _engine().evaluate(_first_n_rubric(sc), spec)
    assert result.official_marks == 2
    assert result.awards["sc"]


@pytest.mark.parametrize(
    ("group", "message"),
    [
        ({"select_count": None}, "needs select_count"),
        ({"select_count": 5}, "needs select_count"),
        ({"kind": "any_n", "ignore_any": ["x"]}, "ignore_any needs a first_n group"),
        ({"ignore_any": [" "]}, "empty ignore text"),
        ({"ignore_any": [_X2]}, "ignore_any form"),
        ({"ignore_any": ["more power is lost"]}, "ignore_any form"),
    ],
)
def test_a_first_n_group_is_validated(group, message):
    rubric = _first_n_rubric(**group)
    with pytest.raises(ValueError, match=message):
        _engine().award(rubric, _spec(answers=(_X2,)))


def test_first_n_members_must_be_b_points_with_evidence():
    rubric = _first_n_rubric()
    rubric["points"][0] = _point("x1", "C", evidence_any=[_X1])
    with pytest.raises(ValueError, match="first_n group member"):
        _engine().award(rubric, _spec(answers=(_X2,)))


# ------------------------------------------------------------------ L10 Part A: matching additions


def _magnification(*, unit_required: bool = True, **target: Any) -> dict[str, Any]:
    point = _point(
        "p1",
        "A",
        standalone=True,
        target={"value": 12, "unit": "×", "unit_required": unit_required, **target},
    )
    return _rubric(point)


@pytest.mark.parametrize(
    "text", ["×12", "x12", "X12", "× 12", "X 12", "x 12", "12×", "12 ×", "12x", "12 x", "12 X"]
)
def test_magnification_is_read_before_or_after_the_number(text):
    assert _engine().award(_magnification(), _spec(answers=(text,))) == {"p1": True}


@pytest.mark.parametrize("text", ["12 times", "12 Times", "12.0 ×", "×12.00", "24/2 ×"])
def test_magnification_words_and_other_number_shapes(text):
    assert _engine().award(_magnification(), _spec(answers=(text,))) == {"p1": True}


def test_a_bare_number_is_a_magnification_only_when_the_unit_is_not_required():
    rubric = _magnification(unit_required=True)
    assert _engine().award(rubric, _spec(answers=("12",))) == {"p1": False}
    loose = _magnification(unit_required=False)
    assert _engine().award(loose, _spec(answers=("12",))) == {"p1": True}


@pytest.mark.parametrize("text", ["12 mm", "12 cm", "×13", "12 ×  mm", "× 12 mm", "x = 12", "x"])
def test_a_wrong_value_or_unit_is_not_a_magnification(text):
    assert _engine().award(_magnification(), _spec(answers=(text,))) == {"p1": False}
    assert _engine().award(_magnification(unit_required=False), _spec(answers=(text,))) == {
        "p1": False
    }


def test_a_printed_magnification_sign_supplies_the_unit():
    spec = _spec()
    spec["blocks"].append({"region": "unit_line", "text": "12", "printed_unit": "×"})
    assert _engine().award(_magnification(), spec) == {"p1": True}


@pytest.mark.parametrize("text", ["×12", "x12", "12×", "12 times"])
def test_a_magnification_form_is_no_value_for_another_target(text):
    point = _point("p1", "A", standalone=True, target={"value": 12, "unit": "mm"})
    assert _engine().award(_rubric(point), _spec(answers=(text,))) == {"p1": False}
    bare = _point("p1", "A", standalone=True, target={"value": 12})
    assert _engine().award(_rubric(bare), _spec(answers=(text,))) == {"p1": False}


def test_the_magnification_mutation_would_be_red(monkeypatch):
    """Without the pre-normalisation ``x12`` is no value, so the accept cases above are red."""
    engine = _engine()
    assert engine.award(_magnification(), _spec(answers=("×12",))) == {"p1": True}
    monkeypatch.setattr(engine, "_magnified", lambda text: None)
    assert engine.award(_magnification(), _spec(answers=("×12",))) == {"p1": False}


def _awrt(awrt: str, text: str, **rubric: Any) -> bool:
    point = _point("p1", "A", standalone=True, target={"awrt": awrt})
    return _engine().award(_rubric(point, **rubric), _spec(answers=(text,)))["p1"]


@pytest.mark.parametrize(
    ("awrt", "text", "expected"),
    [
        ("2.35", "2.347", True),
        ("2.35", "2.35", True),
        ("2.35", "2.3549", True),
        ("2.35", "2.345", True),  # the lower bound is in
        ("2.35", "2.3", False),
        ("2.35", "2.4", False),
        ("2.35", "2.355", False),  # the upper bound is out
        ("2.35", "2.3449", False),
        ("0.520", "0.52", False),  # too few decimal places, though the value is in range
        ("0.520", "0.5204", True),
        ("0.520", "0.5195", True),
        ("0.520", "0.5205", False),
        ("0.520", "0.520", True),
        ("35", "35.4", True),
        ("35", "35.5", False),
        ("35", "34.5", True),
        ("35", "34.4", False),
        ("35", "35", True),
        ("2.33", "7/3", True),  # an exact fraction counts as enough places
        ("2.33", "2 1/3", True),
        ("2.33", "5/2", False),
        ("-2.35", "-2.35", True),
        ("-2.35", "-2.345", True),  # mirrored: the upper bound is in for a negative
        ("-2.35", "-2.355", False),
        ("-2.35", "-2.3549", True),
        ("0.0230", "2.30 × 10^-2", True),  # standard form counts mantissa places plus the power
        ("0.0230", "2.3 × 10^-2", False),
        ("0.0230", "2.302e-2", True),
        ("2.35", "2.35 x 10^0", True),
        ("2.35", "4/0", False),
    ],
)
def test_awrt_accepts_what_rounds_to_the_given_figure(awrt, text, expected):
    assert _awrt(awrt, text) is expected


def test_cao_does_not_change_awrt():
    assert _awrt("2.35", "2.347", flags={"cao": True})
    assert not _awrt("2.35", "2.4", flags={"cao": True})


def test_awrt_has_its_own_unit_and_contradiction_rules():
    point = _point(
        "p1",
        "A",
        standalone=True,
        target={"awrt": "2.35", "unit": "N", "unit_required": True},
    )
    rubric = _rubric(point)
    assert _engine().award(rubric, _spec(answers=("2.347 N",))) == {"p1": True}
    assert _engine().award(rubric, _spec(answers=("2.347",))) == {"p1": False}
    assert _engine().award(rubric, _spec(answers=("2.347 N", "9.9 N"))) == {"p1": False}
    reason = _engine().evaluate(_rubric(point), _spec(answers=("2.3 N",))).reasons["p1"]
    assert "outside" in reason or "decimal" in reason


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ({"awrt": "2.35", "value": 2.35}, "exactly one of value, range or awrt"),
        ({"awrt": "2.35", "range": [2, 3]}, "exactly one of value, range or awrt"),
        ({"awrt": "2.35", "tol_abs": 0.1}, "awrt target takes no tol_abs or compute"),
        ({"awrt": "2.35", "compute": "1+1"}, "awrt target takes no tol_abs or compute"),
        ({"awrt": "2.3.5"}, "awrt must be a decimal"),
        ({"awrt": "abc"}, "awrt must be a decimal"),
        ({"awrt": ""}, "awrt must be a decimal"),
        ({"awrt": "1/3"}, "awrt must be a decimal"),
        ({"awrt": "2e3"}, "awrt must be a decimal"),
        ({"awrt": " 2.35"}, "awrt must be a decimal"),
        ({"awrt": 2.35}, "awrt"),  # a number, not the string that keeps its trailing zeros
        ({"unit_required": True, "awrt": "2.35"}, "unit_required and unit_aliases need a unit"),
    ],
)
def test_the_awrt_validator(target, message):
    point = _point("p1", "A", standalone=True, target=target)
    with pytest.raises(ValueError, match=message):
        _engine().Rubric.model_validate(_rubric(point))


def test_awrt_cannot_be_used_with_ft_from():
    point = _point("p1", "A", standalone=True, target={"awrt": "2.35"})
    rubric = _rubric(
        point,
        inputs={"v": 2},
        compute="v + 0.35",
        ft_from={"leaf": "1a", "symbol": "v"},
        ft_guard="v > 0",
    )
    with pytest.raises(ValueError, match="ft_from cannot use an awrt target"):
        _engine().Rubric.model_validate(rubric)


def _cso_rubric(**fields: Any) -> dict[str, Any]:
    points = [
        _point("m1", "M", evidence_any=["F = ma"]),
        _point("m2", "M", evidence_any=["m = 4"]),
        _point("a1", "A", depends_on=["m1"], cso=True, target={"value": 24}),
    ]
    return _rubric(*points, tariff=3, **fields)


FULL_WORKING = ("F = ma", "m = 4")


def test_cso_gives_the_a_to_a_full_correct_solution():
    result = _engine().evaluate(_cso_rubric(), _spec(answers=("24",), work=FULL_WORKING))
    assert result.awards == {"m1": True, "m2": True, "a1": True}
    assert result.official_marks == 3


def test_cso_loses_the_a_when_an_earlier_mark_is_missing():
    result = _engine().evaluate(_cso_rubric(), _spec(answers=("24",), work=("F = ma",)))
    assert result.awards == {"m1": True, "m2": False, "a1": False}
    assert "cso" in result.reasons["a1"]
    assert result.official_marks == 1
    plain = _cso_rubric()
    plain["points"][2].pop("cso")  # without cso the right answer keeps its A
    assert _engine().award(plain, _spec(answers=("24",), work=("F = ma",)))["a1"] is True


def test_cso_ignores_special_case_and_zero_value_points():
    rubric = _cso_rubric()
    rubric["points"].append(_point("sc", "SC", evidence_any=["answer is 6"]))
    rubric["points"].append(_point("z", "dep", 0, depends_on=["m1"]))
    result = _engine().evaluate(rubric, _spec(answers=("24",), work=FULL_WORKING))
    assert result.awards["a1"] is True
    assert result.awards["sc"] is False


@pytest.mark.parametrize("isw", [False, True])
def test_cso_loses_the_a_when_listed_wrong_work_appears(isw):
    rubric = _cso_rubric(wrong_work_any=["F = m + a"], flags={"isw": isw})
    clean = _engine().award(rubric, _spec(answers=("24",), work=FULL_WORKING))
    assert clean["a1"] is True
    work = ("F = ma", "F = m + a", "m = 4")
    dirty = _engine().evaluate(rubric, _spec(answers=("24",), work=work))
    assert dirty.awards["a1"] is False
    assert "cso" in dirty.reasons["a1"]
    # The wrong work costs the cso point only, never a method mark.
    assert dirty.awards["m1"] is True
    assert dirty.awards["m2"] is True


def _wrong_work_after_answer(
    *, before: tuple[str, ...] = FULL_WORKING, answer: str = "24", after: tuple[str, ...]
) -> dict[str, Any]:
    """Working, then the final answer, then more working (the later lines are "subsequent")."""
    blocks: list[dict[str, Any]] = [
        {"region": "working", "lines": list(before)},
        {"region": "answer", "text": answer},
        {"region": "working", "lines": list(after)},
    ]
    return {"leaf_id": "1a", "class": "test", "blocks": blocks}


def test_cso_with_isw_keeps_the_a_when_wrong_work_comes_after_the_correct_answer():
    rubric = _cso_rubric(wrong_work_any=["F = m + a"], flags={"isw": True})
    result = _engine().evaluate(rubric, _wrong_work_after_answer(after=("F = m + a",)))
    assert result.awards == {"m1": True, "m2": True, "a1": True}
    assert result.official_marks == 3


def test_cso_without_isw_still_loses_the_a_to_wrong_work_after_the_answer():
    rubric = _cso_rubric(wrong_work_any=["F = m + a"], flags={"isw": False})
    result = _engine().evaluate(rubric, _wrong_work_after_answer(after=("F = m + a",)))
    assert result.awards["a1"] is False
    assert "cso: wrong working" in result.reasons["a1"]


def test_cso_with_isw_still_loses_the_a_to_wrong_work_before_the_correct_answer():
    rubric = _cso_rubric(wrong_work_any=["F = m + a"], flags={"isw": True})
    before = ("F = ma", "F = m + a", "m = 4")
    result = _engine().evaluate(rubric, _wrong_work_after_answer(before=before, after=()))
    assert result.awards["a1"] is False
    assert "cso: wrong working" in result.reasons["a1"]


def test_cso_with_isw_still_loses_the_a_when_an_earlier_mark_is_missing():
    rubric = _cso_rubric(wrong_work_any=["F = m + a"], flags={"isw": True})
    spec = _wrong_work_after_answer(before=("F = ma",), after=("F = m + a",))
    result = _engine().evaluate(rubric, spec)
    assert result.awards == {"m1": True, "m2": False, "a1": False}
    assert "cso: m2 not awarded" in result.reasons["a1"]


@pytest.mark.parametrize(("isw", "expected"), [(True, True), (False, False)])
def test_cso_isw_reads_a_correct_value_stated_in_the_working_as_the_answer(isw, expected):
    """As nfww does: ``= 24`` in the working is already the correct answer for what follows it."""
    rubric = _cso_rubric(wrong_work_any=["F = m + a"], flags={"isw": isw})
    before = ("F = ma", "m = 4", "= 24", "F = m + a")
    result = _engine().evaluate(rubric, _wrong_work_after_answer(before=before, after=()))
    assert result.awards["a1"] is expected
    assert result.awards["m1"] is True
    assert result.awards["m2"] is True


def test_cso_and_cao_behave_as_both():
    rubric = _cso_rubric(flags={"cao": True})
    assert _engine().award(rubric, _spec(answers=("24",), work=FULL_WORKING))["a1"] is True
    assert _engine().award(rubric, _spec(answers=("24.2",), work=FULL_WORKING))["a1"] is False
    assert _engine().award(rubric, _spec(answers=("24",), work=("F = ma",)))["a1"] is False
    loose = _cso_rubric()
    loose["points"][2]["target"]["tol_abs"] = 0.5
    assert _engine().award(loose, _spec(answers=("24.2",), work=FULL_WORKING))["a1"] is True
    assert _engine().award(loose, _spec(answers=("24.2",), work=("F = ma",)))["a1"] is False


def test_two_cso_points_do_not_deny_each_other():
    rubric = _cso_rubric()
    rubric["points"].append(_point("a2", "A", depends_on=["m1"], cso=True, target={"value": 24}))
    rubric["tariff"] = 4
    result = _engine().award(rubric, _spec(answers=("24",), work=FULL_WORKING))
    assert result["a1"] is True
    assert result["a2"] is True
    short = _engine().award(rubric, _spec(answers=("24",), work=("F = ma",)))
    assert short["a1"] is False
    assert short["a2"] is False


def test_cso_applies_to_the_follow_through_branch_too():
    def rubric(*, cso: bool) -> dict[str, Any]:
        built = _cso_rubric(
            inputs={"v": 24},
            compute="v",
            ft_from={"leaf": "0", "symbol": "v"},
            ft_guard="v > 0",
        )
        built["points"][2]["cso"] = cso
        return built

    earlier = _engine().evaluate(
        _rubric(_point("p0", "A", standalone=True, target={"value": 5}), leaf_id="0"),
        {"leaf_id": "0", "class": "t", "blocks": [{"region": "answer", "text": "30"}]},
    )
    spec = _spec(answers=("30",), work=("F = ma",))  # m2 is missing; 30 follows through from "0"
    kept = _engine().evaluate(rubric(cso=False), spec, prior_awards={"0": earlier})
    assert kept.ft_from == "0"
    assert kept.awards["a1"] is True  # the follow-through branch earns the A
    lost = _engine().evaluate(rubric(cso=True), spec, prior_awards={"0": earlier})
    assert lost.awards["a1"] is False  # and cso takes it back there too
    assert lost.ft_from is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "b1", "kind": "B", "evidence_any": ["x"], "cso": True}, "only A points take cso"),
        ({"id": "c1", "kind": "M", "evidence_any": ["x"], "cso": True}, "only A points take cso"),
        ({"id": "a2", "kind": "A", "standalone": True, "cso": True}, "cso point cannot be"),
        ({"id": "a2", "kind": "A", "implies": ["m2"], "cso": True}, "cso point cannot"),
    ],
)
def test_the_cso_validator(change, message):
    rubric = _cso_rubric()
    point = {"value": 1, "target": {"value": 24}, "depends_on": ["m1"], **change}
    if change["kind"] != "A":
        point.pop("target")
        point.pop("depends_on")
    rubric["points"].append(point)
    rubric["tariff"] = 4
    with pytest.raises(ValueError, match=message):
        _engine().Rubric.model_validate(rubric)


def test_no_point_may_depend_on_a_cso_point():
    rubric = _cso_rubric()
    rubric["points"].append(_point("d1", "dep", depends_on=["a1"]))
    rubric["tariff"] = 4
    with pytest.raises(ValueError, match="cannot depend on cso point"):
        _engine().Rubric.model_validate(rubric)
