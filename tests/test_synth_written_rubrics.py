"""Rubric loading and the per-paper checks that make every truth mark defensible.

A paper's rubric file is checked against its parsed scheme: the same leaves, the same
tariffs, a total that equals the paper, point ids that line up, and values that the
rubric's own ``compute`` reproduces.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
import yaml

from scripts.synth_written import award, rubrics, schemes

if TYPE_CHECKING:
    from pathlib import Path

STEM = "0625_s23_42"


def _point(pid: str, marks: int, kind: str | None = None) -> dict[str, Any]:
    return {"id": pid, "point": f"text of {pid}", "marks": marks, "math_mark_type": kind}


def _scheme(*leaves: schemes.ParsedLeaf, total: int | None = None) -> schemes.ParsedScheme:
    return schemes.ParsedScheme(
        STEM, total if total is not None else sum(leaf.marks for leaf in leaves), "0" * 64, leaves
    )


def _parsed() -> schemes.ParsedScheme:
    return _scheme(
        schemes.ParsedLeaf("1a", 2, (_point("p1", 1, "B"), _point("p2", 1, "B"))),
        schemes.ParsedLeaf("2b", 2, (_point("p1", 1), _point("p2", 1))),
        schemes.ParsedLeaf("3", 1, (_point("p1", 1, "B"),)),
    )


def _text_leaf() -> dict[str, Any]:
    return {
        "leaf_id": "1a",
        "tariff": 2,
        "answer_type": "text",
        "scheme_fidelity": "clean",
        "points": [
            {"id": "p1", "kind": "B", "value": 1, "evidence_any": ["no resultant force"]},
            {"id": "p2", "kind": "B", "value": 1, "evidence_any": ["no resultant moment"]},
        ],
    }


def _calc_leaf() -> dict[str, Any]:
    return {
        "leaf_id": "2b",
        "tariff": 2,
        "answer_type": "numeric_unit",
        "scheme_fidelity": "clean",
        "inputs": {"m": 0.16, "v": 18, "t": 0.12},
        "compute": "m*v/t",
        "points": [
            {
                "id": "p1",
                "kind": "A",
                "value": 2,
                "standalone": True,
                "implies": ["p2"],
                "target": {
                    "quantity": "force",
                    "value": 24,
                    "tol_abs": 0.5,
                    "unit": "N",
                    "unit_required": True,
                    "unit_aliases": ["newtons", "newton"],
                },
            },
            {"id": "p2", "kind": "C", "value": 1, "evidence_any": ["F = m a", "F t = m v"]},
        ],
    }


def _one_mark_leaf() -> dict[str, Any]:
    return {
        "leaf_id": "3",
        "tariff": 1,
        "answer_type": "short_text",
        "scheme_fidelity": "clean",
        "points": [{"id": "p1", "kind": "B", "value": 1, "evidence_any": ["gravity"]}],
    }


def _paper(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "paper_id": STEM,
        "leaves": [_text_leaf(), _calc_leaf(), _one_mark_leaf()],
    }
    data.update(changes)
    return data


def _check(tmp_path: Path, data: dict[str, Any], scheme: schemes.ParsedScheme | None = None):
    (tmp_path / f"{STEM}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))
    return rubrics.check_paper(STEM, data_dir=tmp_path, scheme=scheme or _parsed())


def _leaf_of(data: dict[str, Any], leaf_id: str) -> dict[str, Any]:
    return next(leaf for leaf in data["leaves"] if leaf["leaf_id"] == leaf_id)


def test_a_well_formed_paper_has_no_problems(tmp_path):
    assert _check(tmp_path, _paper()) == []


@pytest.mark.parametrize("kind", ["any_n", "first_n"])
def test_a_mixed_mark_counted_group_is_refused_with_a_clear_problem(tmp_path, kind):
    # Unsupported by design: "best n by value" needs a production node the rule grammar lacks.
    data = _paper()
    leaf = _leaf_of(data, "1a")
    leaf["groups"] = [{"id": "g", "kind": kind, "members": ["p1", "p2"], "select_count": 2}]
    assert _check(tmp_path, data) == []  # equal marks: fine
    leaf["points"][1]["value"] = 2
    problems = _check(tmp_path, data)
    assert any(
        p.startswith("1a:")
        and f"group 'g' ({kind}): every member must carry the same mark" in p
        and "not supported" in p
        for p in problems
    )


def test_load_rubrics_injects_the_parsed_scheme_into_each_leaf(tmp_path):
    (tmp_path / f"{STEM}.yaml").write_text(yaml.safe_dump(_paper(), allow_unicode=True))
    loaded = rubrics.load_rubrics(STEM, data_dir=tmp_path, scheme=_parsed())
    assert [r.leaf_id for r in loaded] == ["1a", "2b", "3"]
    two_b = loaded[1]
    assert two_b.parsed_scheme is not None
    assert two_b.parsed_scheme.marks == 2
    assert [p.id for p in two_b.parsed_scheme.answer_points] == ["p1", "p2"]


def test_unsupported_leaf_is_reported_but_cannot_feed_truth_rows(tmp_path):
    data = _paper()
    data["leaves"][1] = {
        "leaf_id": "2b",
        "tariff": 2,
        "status": "unsupported",
        "reason": "same-leaf table follow-through",
    }
    assert _check(tmp_path, data) == []
    loaded = rubrics.load_rubrics(STEM, data_dir=tmp_path, scheme=_parsed())
    assert [leaf.leaf_id for leaf in loaded] == ["1a", "3"]
    excluded = rubrics.unsupported_leaves(STEM, data_dir=tmp_path, scheme=_parsed())
    assert [(leaf.paper_id, leaf.leaf_id, leaf.tariff, leaf.reason) for leaf in excluded] == [
        (STEM, "2b", 2, "same-leaf table follow-through")
    ]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"reason": ""}, "unsupported reason must be a nonempty single line"),
        ({"reason": "   "}, "unsupported reason must be a nonempty single line"),
        ({"reason": "one\ntwo"}, "unsupported reason must be a nonempty single line"),
        ({"tariff": 1}, "unsupported tariff must equal the parsed leaf's 2"),
        ({"tariff": True}, "unsupported tariff must equal the parsed leaf's 2"),
        ({"status": "unsuported"}, "answer_type is required"),
        ({"points": []}, "unsupported stub must contain exactly"),
    ],
)
def test_invalid_unsupported_stub_is_rejected(tmp_path, changes, message):
    stub = {
        "leaf_id": "2b",
        "tariff": 2,
        "status": "unsupported",
        "reason": "same-leaf table follow-through",
    }
    stub.update(changes)
    data = _paper()
    data["leaves"][1] = stub
    assert any(p.startswith("2b:") and message in p for p in _check(tmp_path, data))
    with pytest.raises(rubrics.RubricError):
        rubrics.load_rubrics(STEM, data_dir=tmp_path, scheme=_parsed())


@pytest.mark.parametrize("tariff", [True, 1.0])
def test_a_stub_tariff_must_be_an_int_even_when_it_equals_the_parsed_marks(tmp_path, tariff):
    # True == 1 and 1.0 == 1, so only the type check can reject these on the 1-mark leaf "3".
    data = _paper()
    data["leaves"][2] = {
        "leaf_id": "3",
        "tariff": tariff,
        "status": "unsupported",
        "reason": "shaded Venn region",
    }
    assert any(
        p.startswith("3:") and "unsupported tariff must equal the parsed leaf's 1" in p
        for p in _check(tmp_path, data)
    )
    with pytest.raises(rubrics.RubricError):
        rubrics.load_rubrics(STEM, data_dir=tmp_path, scheme=_parsed())


def test_load_rubrics_refuses_a_paper_with_problems(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["tariff"] = 2
    (tmp_path / f"{STEM}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))
    with pytest.raises(rubrics.RubricError, match="tariff"):
        rubrics.load_rubrics(STEM, data_dir=tmp_path, scheme=_parsed())


def test_a_missing_rubric_file_is_a_problem(tmp_path):
    problems = rubrics.check_paper(STEM, data_dir=tmp_path, scheme=_parsed())
    assert len(problems) == 1
    assert "no rubric file" in problems[0]


def test_the_paper_id_must_match_the_stem(tmp_path):
    assert any(
        p.startswith(STEM) and "paper_id" in p
        for p in _check(tmp_path, _paper(paper_id="0625_w24_42"))
    )


def test_a_scheme_leaf_with_no_rubric_is_a_problem(tmp_path):
    data = _paper(leaves=[_text_leaf(), _calc_leaf()])
    problems = _check(tmp_path, data)
    assert any(p.startswith("3:") and "no rubric" in p for p in problems)


def test_a_rubric_for_a_leaf_the_scheme_lacks_is_a_problem(tmp_path):
    extra = {**_one_mark_leaf(), "leaf_id": "4"}
    problems = _check(tmp_path, _paper(leaves=[*_paper()["leaves"], extra]))
    assert any(p.startswith("4:") and "not in the parsed scheme" in p for p in problems)


def test_a_repeated_leaf_is_a_problem(tmp_path):
    problems = _check(tmp_path, _paper(leaves=[*_paper()["leaves"], _one_mark_leaf()]))
    assert any("twice" in p for p in problems)


def test_a_tariff_that_differs_from_the_parsed_leaf_is_a_problem(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["tariff"] = 2
    leaf["points"][0]["value"] = 2
    assert any(p.startswith("3:") and "tariff 2 differs" in p for p in _check(tmp_path, data))


def test_the_tariffs_must_add_up_to_the_paper_total(tmp_path):
    problems = _check(tmp_path, _paper(), _scheme(*_parsed().leaves, total=6))
    assert any("total" in p and "6" in p for p in problems)


def test_a_wrong_typed_answer_is_caught_by_the_leafs_compute(tmp_path):
    data = _paper()
    _leaf_of(data, "2b")["points"][0]["target"]["value"] = 28  # 0.16 * 18 / 0.12 is 24
    problems = _check(tmp_path, data)
    assert any(p.startswith("2b:") and "does not match computed" in p for p in problems)


def test_a_leaf_that_breaks_the_rubric_model_names_the_leaf(tmp_path):
    data = _paper()
    del _leaf_of(data, "1a")["points"][0]["evidence_any"]
    problems = _check(tmp_path, data)
    assert any(p.startswith("1a:") for p in problems)


def test_parsed_scheme_is_injected_never_written_by_hand(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["parsed_scheme"] = {"marks": 1, "answer_points": []}
    assert any("parsed_scheme" in p and "injected" in p for p in _check(tmp_path, data))


def test_an_unverified_fidelity_is_a_problem(tmp_path):
    data = _paper()
    del _leaf_of(data, "3")["scheme_fidelity"]
    assert any(p.startswith("3:") and "scheme_fidelity" in p for p in _check(tmp_path, data))


def test_a_clean_label_on_a_leaf_with_a_point_the_scheme_lacks_is_refused(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["points"][0]["id"] = "p9"
    assert any(p.startswith("3:") and "p9" in p for p in _check(tmp_path, data))


def test_a_genuine_mismatch_is_accepted_with_its_note(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["points"][0]["id"] = "p9"
    leaf["scheme_fidelity"] = "mismatch"
    leaf["fidelity_note"] = "the official point is missing from the parsed scheme"
    assert _check(tmp_path, data) == []


def test_a_mismatch_label_on_a_clean_leaf_is_refused(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "1a")
    leaf["scheme_fidelity"] = "mismatch"
    leaf["fidelity_note"] = "no real difference"
    assert any(p.startswith("1a:") and "consistent" in p for p in _check(tmp_path, data))


def test_a_mismatch_without_a_note_is_refused(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["points"][0]["id"] = "p9"
    leaf["scheme_fidelity"] = "mismatch"
    assert any(p.startswith("3:") and "fidelity_note" in p for p in _check(tmp_path, data))


def test_an_unknown_answer_type_is_a_problem(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["answer_type"] = "essay"
    assert any(
        p.startswith("3:") and "answer_type" in p and "essay" in p for p in _check(tmp_path, data)
    )


def test_a_missing_answer_type_is_a_problem(tmp_path):
    data = _paper()
    del _leaf_of(data, "3")["answer_type"]
    assert any(
        p.startswith("3:") and "answer_type is required" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_must_name_a_leaf_of_the_paper(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "9z", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert any(
        "ft_from" in p and "9z" in p and "not in the paper" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_cannot_name_its_own_leaf(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "2b", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert any(
        p.startswith("2b:") and "ft_from" in p and "itself" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_must_name_an_earlier_leaf(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "3", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert any(
        p.startswith("2b:") and "ft_from" in p and "earlier" in p for p in _check(tmp_path, data)
    )


def test_a_follow_through_on_an_earlier_leaf_is_accepted(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "1a", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert _check(tmp_path, data) == []


def test_a_follow_through_cannot_start_from_an_unsupported_leaf(tmp_path):
    data = _paper()
    data["leaves"][0] = {
        "leaf_id": "1a",
        "tariff": 2,
        "status": "unsupported",
        "reason": "same-leaf table follow-through",
    }
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "1a", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    problems = _check(tmp_path, data)
    assert any(p.startswith("2b:") and "ft_from" in p and "unsupported" in p for p in problems)


def test_an_unsupported_leaf_later_in_the_file_still_blocks_follow_through(tmp_path):
    data = _paper()
    data["leaves"][0] = {
        "leaf_id": "1a",
        "tariff": 2,
        "status": "unsupported",
        "reason": "same-leaf table follow-through",
    }
    data["leaves"].reverse()
    leaf = _leaf_of(data, "2b")
    leaf["ft_from"] = {"leaf": "1a", "symbol": "v"}
    leaf["ft_guard"] = "v > 0"
    assert any(p.startswith("2b:") and "unsupported" in p for p in _check(tmp_path, data))


def test_an_unknown_criterion_measure_is_a_problem(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["answer_type"] = "drawing"
    leaf["points"] = [
        {"id": "p1", "kind": "B", "value": 1, "criteria": [{"measure": "prettiness", "min": 1}]}
    ]
    assert any(p.startswith("3:") and "prettiness" in p for p in _check(tmp_path, data))


def test_a_known_criterion_measure_is_accepted(tmp_path):
    data = _paper()
    leaf = _leaf_of(data, "3")
    leaf["answer_type"] = "drawing"
    leaf["points"] = [
        {
            "id": "p1",
            "kind": "B",
            "value": 1,
            "criteria": [{"measure": "angle_to_surface_deg", "min": 88, "max": 92}],
        }
    ]
    assert _check(tmp_path, data) == []


def test_a_unit_with_standard_spellings_needs_aliases(tmp_path):
    data = _paper()
    _leaf_of(data, "2b")["points"][0]["target"]["unit_aliases"] = []
    problems = _check(tmp_path, data)
    assert any(p.startswith("2b:") and "unit_aliases" in p and "N" in p for p in problems)


def test_a_unit_without_a_standard_table_entry_needs_no_aliases(tmp_path):
    data = _paper()
    target = _leaf_of(data, "2b")["points"][0]["target"]
    target["unit"] = "widgets"
    target["unit_aliases"] = []
    assert _check(tmp_path, data) == []


@pytest.mark.parametrize("unit", ["mol/dm³", "g/dm³", "dm³", "kJ/mol", "cm³/min", "mol"])
def test_the_chemistry_units_a_student_spells_several_ways_need_aliases(tmp_path, unit):
    """The renderer draws the aliases, so the author must list them (L10 A1)."""
    data = _paper()
    target = _leaf_of(data, "2b")["points"][0]["target"]
    target["unit"] = unit
    target["unit_aliases"] = []
    problems = _check(tmp_path, data)
    assert any(p.startswith("2b:") and "unit_aliases" in p and unit in p for p in problems)
    target["unit_aliases"] = ["written another way"]
    assert _check(tmp_path, data) == []


# ------------------------------------------------------------------ L10 A6: chemistry and awrt


def _equation_leaf(evidence: str, **chem: Any) -> dict[str, Any]:
    leaf = _one_mark_leaf()
    leaf["answer_type"] = "equation"
    leaf["points"] = [
        {
            "id": "p1",
            "kind": "B",
            "value": 1,
            "evidence_any": [evidence],
            "chem": {"form": "equation", **chem},
        }
    ]
    return leaf


def _with_leaf(leaf: dict[str, Any]) -> dict[str, Any]:
    data = _paper()
    data["leaves"][2] = leaf
    return data


def test_equation_is_an_answer_type(tmp_path):
    assert "equation" in rubrics.ANSWER_TYPES
    assert _check(tmp_path, _with_leaf(_equation_leaf("2H2 + O2 → 2H2O"))) == []


def test_a_chem_evidence_form_that_does_not_parse_is_a_problem(tmp_path):
    problems = _check(tmp_path, _with_leaf(_equation_leaf("2H2 + O2 2H2O")))
    assert any(p.startswith("3:") and "chem evidence" in p and "arrow" in p for p in problems)
    leaf = _equation_leaf("co2")
    leaf["points"][0]["chem"] = {"form": "formula"}
    problems = _check(tmp_path, _with_leaf(leaf))
    assert any(p.startswith("3:") and "chem evidence 'co2'" in p for p in problems)


def test_an_ambiguous_charge_in_chem_evidence_is_a_problem(tmp_path):
    leaf = _equation_leaf("SO42-")
    leaf["points"][0]["chem"] = {"form": "formula"}
    problems = _check(tmp_path, _with_leaf(leaf))
    assert any(p.startswith("3:") and "ambiguous charge" in p for p in problems)
    leaf["points"][0]["evidence_any"] = ["SO4^2-"]
    assert _check(tmp_path, _with_leaf(leaf)) == []


def test_an_awrt_that_is_not_a_decimal_string_is_a_problem(tmp_path):
    data = _paper()
    target = _leaf_of(data, "2b")["points"][0]["target"]
    del target["value"]
    del target["tol_abs"]
    target["awrt"] = "24.0"
    assert _check(tmp_path, data) == []
    for bad in ("24.0.1", "about 24", "24e0", "1/3"):
        target["awrt"] = bad
        problems = _check(tmp_path, data)
        assert any(p.startswith("2b:") and "awrt must be a decimal" in p for p in problems), bad
    target["awrt"] = 24.0  # a number loses its trailing zeros, so it is not a string
    assert any(p.startswith("2b:") and "awrt" in p for p in _check(tmp_path, data))


def test_every_problem_is_reported_not_just_the_first(tmp_path):
    data = _paper()
    _leaf_of(data, "3")["answer_type"] = "essay"
    _leaf_of(data, "2b")["points"][0]["target"]["value"] = 28
    del _leaf_of(data, "1a")["points"][0]["evidence_any"]
    assert len(_check(tmp_path, data)) >= 3


def _stub(leaf_id: str, tariff: int, reason: str) -> dict[str, Any]:
    return {"leaf_id": leaf_id, "tariff": tariff, "status": "unsupported", "reason": reason}


@pytest.mark.parametrize(
    ("reason", "capability"),
    [
        ("same-leaf follow-through between table cells", "table_follow_through"),
        ("in-leaf table follow through", "table_follow_through"),
        ("shaded Venn region", "venn_shading"),
        ("dashed and solid boundary lines and inequality region", "inequality_region"),
        ("shade the region of the inequality on a Venn diagram", "inequality_region"),
        ("translation of a shape on a grid", "transformations"),
        ("enlargement with a negative scale factor", "transformations"),
        ("sketch of a trigonometric curve", "sketch"),
        ("something no renderer draws", "other"),
    ],
)
def test_a_stub_reason_names_its_capability(reason, capability):
    assert rubrics.capability_of(reason) == capability
    leaf = rubrics.UnsupportedLeaf("0580_w23_21", "1a", 2, reason)
    assert leaf.capability == capability


@pytest.mark.parametrize(
    "reason",
    [
        "step-up transformer coil drawing",
        "turning effect of a rotating coil",
        "sketch the reflected graph",
        "translational kinetic energy of a gas molecule",
        "rotational motion of a flywheel",
    ],
)
def test_a_capability_keyword_must_be_a_whole_word(reason):
    assert rubrics.capability_of(reason) in {"sketch", "other"}
    assert rubrics.capability_of(reason) != "transformations"


def test_a_sketch_with_a_reflected_curve_is_still_a_sketch():
    assert rubrics.capability_of("sketch the reflected graph") == "sketch"


@pytest.mark.parametrize(
    ("paper_id", "capability"),
    [("0580_w23_21", "transformations"), ("0625_s23_42", "other")],
)
def test_reflection_is_a_transformation_only_on_a_mathematics_paper(paper_id, capability):
    reason = "ray diagram of reflection in a plane mirror"
    assert rubrics.UnsupportedLeaf(paper_id, "1a", 2, reason).capability == capability


def test_report_lists_each_unsupported_leaf_with_its_marks_and_capability(tmp_path):
    data = _paper()
    data["leaves"][0] = _stub("1a", 2, "shaded Venn region")
    data["leaves"][1] = _stub("2b", 2, "inequality region")
    lines = rubrics.report_paper(STEM, data_dir=_write(tmp_path, data), scheme=_parsed())
    assert lines == [
        f"{STEM}: ok",
        "  unsupported 1a: 2 marks [venn_shading] shaded Venn region",
        "  unsupported 2b: 2 marks [inequality_region] inequality region",
    ]


def test_report_says_one_mark_for_a_single_mark_stub(tmp_path):
    data = _paper()
    data["leaves"][2] = _stub("3", 1, "shaded Venn region")
    lines = rubrics.report_paper(STEM, data_dir=_write(tmp_path, data), scheme=_parsed())
    assert lines[1] == "  unsupported 3: 1 mark [venn_shading] shaded Venn region"


def test_report_with_no_stubs_is_just_the_status_line(tmp_path):
    lines = rubrics.report_paper(STEM, data_dir=_write(tmp_path, _paper()), scheme=_parsed())
    assert lines == [f"{STEM}: ok"]


def test_report_still_lists_valid_stubs_beside_problems(tmp_path):
    data = _paper()
    data["leaves"][0] = _stub("1a", 2, "shaded Venn region")
    _leaf_of(data, "3")["answer_type"] = "essay"
    lines = rubrics.report_paper(STEM, data_dir=_write(tmp_path, data), scheme=_parsed())
    assert lines[0] == f"{STEM}: 1 problem(s)"
    assert any(line.startswith("  3: answer_type") for line in lines)
    assert "  unsupported 1a: 2 marks [venn_shading] shaded Venn region" in lines


OTHER_STEM = "0580_w23_21"


def _other_scheme() -> schemes.ParsedScheme:
    return schemes.ParsedScheme(
        OTHER_STEM,
        2,
        "1" * 64,
        (
            schemes.ParsedLeaf("1", 1, (_point("p1", 1, "B"),)),
            schemes.ParsedLeaf("2", 1, (_point("p1", 1, "B"),)),
        ),
    )


def _other_paper() -> dict[str, Any]:
    supported = {
        "leaf_id": "1",
        "tariff": 1,
        "answer_type": "short_text",
        "scheme_fidelity": "clean",
        "points": [{"id": "p1", "kind": "B", "value": 1, "evidence_any": ["gravity"]}],
    }
    return {"paper_id": OTHER_STEM, "leaves": [supported, _stub("2", 1, "shaded Venn region")]}


def _write(tmp_path: Path, data: dict[str, Any], stem: str = STEM) -> Path:
    (tmp_path / f"{stem}.yaml").write_text(yaml.safe_dump(data, allow_unicode=True))
    return tmp_path


def test_coverage_totals_unsupported_marks_per_capability_across_papers(tmp_path):
    first = _paper()
    first["leaves"][0] = _stub("1a", 2, "shaded Venn region")
    first["leaves"][1] = _stub("2b", 2, "inequality region")
    _write(tmp_path, first)
    _write(tmp_path, _other_paper(), OTHER_STEM)
    coverage = rubrics.coverage(
        [STEM, OTHER_STEM],
        data_dir=tmp_path,
        parsed={STEM: _parsed(), OTHER_STEM: _other_scheme()},
    )
    assert coverage.papers == (STEM, OTHER_STEM)
    assert coverage.skipped == ()
    assert (coverage.total_marks, coverage.unsupported_marks) == (7, 5)
    assert coverage.unsupported_share == pytest.approx(5 / 7)
    assert [(c.capability, c.leaves, c.marks) for c in coverage.by_capability] == [
        ("venn_shading", 2, 3),
        ("inequality_region", 1, 2),
    ]
    assert coverage.by_capability[0].share_of(coverage.total_marks) == pytest.approx(3 / 7)


def test_coverage_counts_a_repeated_stem_once(tmp_path):
    _write(tmp_path, _other_paper(), OTHER_STEM)
    coverage = rubrics.coverage(
        [OTHER_STEM, OTHER_STEM], data_dir=tmp_path, parsed={OTHER_STEM: _other_scheme()}
    )
    assert coverage.papers == (OTHER_STEM,)
    assert (coverage.total_marks, coverage.unsupported_marks) == (2, 1)
    assert [(c.capability, c.leaves, c.marks) for c in coverage.by_capability] == [
        ("venn_shading", 1, 1)
    ]


def test_coverage_with_no_stubs_is_zero_unsupported(tmp_path):
    _write(tmp_path, _paper())
    coverage = rubrics.coverage([STEM], data_dir=tmp_path, parsed={STEM: _parsed()})
    assert (coverage.total_marks, coverage.unsupported_marks) == (5, 0)
    assert coverage.by_capability == ()
    assert coverage.unsupported_share == 0


def test_coverage_leaves_a_paper_with_problems_out_of_the_totals(tmp_path):
    broken = _paper()
    broken["leaves"][0] = _stub("1a", 2, "shaded Venn region")
    _leaf_of(broken, "3")["answer_type"] = "essay"
    _write(tmp_path, broken)
    _write(tmp_path, _other_paper(), OTHER_STEM)
    missing = "0580_w24_23"
    coverage = rubrics.coverage(
        [STEM, OTHER_STEM, missing],
        data_dir=tmp_path,
        parsed={STEM: _parsed(), OTHER_STEM: _other_scheme()},
    )
    assert coverage.papers == (OTHER_STEM,)
    assert coverage.skipped == (STEM, missing)
    assert (coverage.total_marks, coverage.unsupported_marks) == (2, 1)


def test_coverage_with_no_counted_paper_has_a_zero_share(tmp_path):
    coverage = rubrics.coverage([STEM], data_dir=tmp_path, parsed={STEM: _parsed()})
    assert (coverage.total_marks, coverage.unsupported_share) == (0, 0)
    assert coverage.skipped == (STEM,)


def test_format_coverage_prints_the_share_of_marks_per_capability(tmp_path):
    first = _paper()
    first["leaves"][0] = _stub("1a", 2, "shaded Venn region")
    first["leaves"][1] = _stub("2b", 2, "inequality region")
    _write(tmp_path, first)
    _write(tmp_path, _other_paper(), OTHER_STEM)
    coverage = rubrics.coverage(
        [STEM, OTHER_STEM, "0580_w24_23"],
        data_dir=tmp_path,
        parsed={STEM: _parsed(), OTHER_STEM: _other_scheme()},
    )
    assert rubrics.format_coverage(coverage) == [
        "coverage: 5 of 7 marks unsupported (71.4%) across 2 paper(s)",
        "  venn_shading: 2 leaves, 3 marks (42.9%)",
        "  inequality_region: 1 leaf, 2 marks (28.6%)",
        "skipped, not counted: 0580_w24_23",
    ]


def test_main_check_prints_stubs_and_the_coverage_summary(tmp_path, capsys):
    data = _paper()
    data["leaves"][0] = _stub("1a", 2, "shaded Venn region")
    _write(tmp_path, data)
    code = rubrics.main(["check", STEM], data_dir=tmp_path, parsed={STEM: _parsed()})
    out = capsys.readouterr().out.splitlines()
    assert code == 0
    assert out == [
        f"{STEM}: ok",
        "  unsupported 1a: 2 marks [venn_shading] shaded Venn region",
        "coverage: 2 of 5 marks unsupported (40.0%) across 1 paper(s)",
        "  venn_shading: 1 leaf, 2 marks (40.0%)",
    ]


def test_main_coverage_prints_only_the_summary(tmp_path, capsys):
    _write(tmp_path, _other_paper(), OTHER_STEM)
    code = rubrics.main(
        ["coverage", OTHER_STEM], data_dir=tmp_path, parsed={OTHER_STEM: _other_scheme()}
    )
    assert code == 0
    assert capsys.readouterr().out.splitlines() == [
        "coverage: 1 of 2 marks unsupported (50.0%) across 1 paper(s)",
        "  venn_shading: 1 leaf, 1 mark (50.0%)",
    ]


def test_main_counts_a_repeated_stem_once(tmp_path, capsys):
    _write(tmp_path, _other_paper(), OTHER_STEM)
    code = rubrics.main(
        ["coverage", OTHER_STEM, OTHER_STEM],
        data_dir=tmp_path,
        parsed={OTHER_STEM: _other_scheme()},
    )
    assert code == 0
    assert capsys.readouterr().out.splitlines() == [
        "coverage: 1 of 2 marks unsupported (50.0%) across 1 paper(s)",
        "  venn_shading: 1 leaf, 1 mark (50.0%)",
    ]


def test_main_coverage_fails_when_it_skips_a_paper(tmp_path, capsys):
    _write(tmp_path, _other_paper(), OTHER_STEM)
    missing = "0580_w24_23"
    code = rubrics.main(
        ["coverage", OTHER_STEM, missing],
        data_dir=tmp_path,
        parsed={OTHER_STEM: _other_scheme()},
    )
    assert code == 1
    assert capsys.readouterr().out.splitlines()[-1] == f"skipped, not counted: {missing}"


@pytest.mark.parametrize("args", [[], ["check"], ["verify", STEM]])
def test_main_prints_usage_for_a_missing_or_unknown_command(args, capsys):
    assert rubrics.main(args) == 2
    assert capsys.readouterr().out.startswith("usage: python -m scripts.synth_written.rubrics")


def test_main_check_fails_when_a_paper_has_problems(tmp_path, capsys):
    data = _paper()
    _leaf_of(data, "3")["answer_type"] = "essay"
    _write(tmp_path, data)
    code = rubrics.main(["check", STEM], data_dir=tmp_path, parsed={STEM: _parsed()})
    assert code == 1
    assert capsys.readouterr().out.startswith(f"{STEM}: 1 problem(s)")


@pytest.mark.parametrize("stem", schemes.PAPERS)
def test_each_authored_paper_checks_clean_against_its_parsed_scheme(stem):
    if not (rubrics.DATA_DIR / f"{stem}.yaml").exists():
        pytest.skip("not authored yet")
    assert rubrics.check_paper(stem) == []


_LIST_GROUPS = {
    ("0625_m21_62", "2e"),
    ("0625_s23_42", "9d"),
    ("0625_s25_43", "9c"),
    ("0625_w24_42", "3a"),
}
_ANY_N_GROUPS = {
    ("0625_s25_43", "4a"),
    ("0625_s25_43", "5d"),
    ("0625_s25_43", "9a_i"),
    ("0625_w24_42", "4b"),
    ("0625_w24_42", "5d"),
    ("0625_w24_42", "9a"),
}


def _authored_leaves(stem: str) -> dict[str, award.Rubric]:
    if not (rubrics.DATA_DIR / f"{stem}.yaml").exists():
        pytest.skip("not authored yet")
    return {rubric.leaf_id: rubric for rubric in rubrics.load_rubrics(stem)}


def test_only_the_four_true_list_groups_are_first_n_and_the_explain_caps_stay_best_n():
    found: dict[str, set[tuple[str, str]]] = {"first_n": set(), "any_n": set()}
    for stem in sorted({stem for stem, _ in _LIST_GROUPS | _ANY_N_GROUPS}):
        for leaf_id, rubric in _authored_leaves(stem).items():
            for group in rubric.groups:
                if group.kind in found:
                    found[group.kind].add((stem, leaf_id))
    assert found == {"first_n": _LIST_GROUPS, "any_n": _ANY_N_GROUPS}


@pytest.mark.parametrize(
    ("stem", "leaf_id", "lines", "marks"),
    [
        # Cambridge generic principle 5, n = 2 (the old best-n engine gave 1, 2, 1, 2, 2).
        (
            "0625_s23_42",
            "9d",
            ("wear sunglasses", "wear a lab coat", "limit the time of exposure"),
            0,
        ),
        (
            "0625_s23_42",
            "9d",
            ("limit the time of exposure", "wear sunglasses", "store sources in lead boxes"),
            1,
        ),
        ("0625_w24_42", "3a", ("nuclear fission", "geothermal", "wind"), 0),
        (
            "0625_s25_43",
            "9c",
            ("thinner cables can be used", "pylons can be further apart", "more power is lost"),
            2,
        ),
        (
            "0625_s25_43",
            "9c",
            ("more power is lost", "thinner cables can be used", "pylons can be further apart"),
            1,
        ),
        # The remaining probes: a contradicting pair is one incorrect response, as is m21 2e's miss.
        (
            "0625_s25_43",
            "9c",
            ("less power is lost", "more power is lost", "thinner cables can be used"),
            1,
        ),
        (
            "0625_m21_62",
            "2e",
            ("the same colour of cup", "the same lid", "same volume of water"),
            0,
        ),
    ],
)
def test_the_cambridge_list_rule_awards_the_true_list_leaves(stem, leaf_id, lines, marks):
    rubric = _authored_leaves(stem)[leaf_id]
    spec = {
        "leaf_id": leaf_id,
        "class": "t",
        "blocks": [{"region": "answer", "text": "\n".join(lines)}],
    }
    assert award.evaluate(rubric, spec).official_marks == marks
