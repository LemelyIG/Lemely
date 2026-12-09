"""Chemical formulas, equations and state symbols in the synthetic-written truth engine (A3)."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.synth_written import award, chem


def _spec(**fields: Any) -> chem.ChemSpec:
    return chem.ChemSpec.model_validate(fields)


def _equation(**fields: Any) -> chem.ChemSpec:
    return _spec(form="equation", **fields)


FORMULA = _spec(form="formula")


@pytest.mark.parametrize(
    ("written", "authored"),
    [
        ("H₂O", "H2O"),
        ("H2O", "H₂O"),
        ("Fe³⁺", "Fe^3+"),
        ("Fe^3+", "Fe³⁺"),
        ("Cl⁻", "Cl^-"),
        ("SO₄²⁻", "SO4^2-"),
        ("Ca(OH)₂", "Ca(OH)2"),
        ("H 2 O", "H2O"),
        ("CuSO₄·5H₂O", "CuSO4·5H2O"),
        ("Ag⁺", "Ag^+"),
        ("Ag^(+)", "Ag⁺"),
    ],
)
def test_one_formula_has_one_spelling(written, authored):
    assert chem.matches(written, authored, FORMULA)


@pytest.mark.parametrize(
    ("written", "authored"),
    [
        ("co2", "CO2"),  # case is kept
        ("CO2", "Co2"),
        ("Co", "CO"),
        ("H2O2", "H2O"),
        ("Fe³⁺", "Fe²⁺"),
        ("Fe³⁺", "Fe"),
        ("Cl⁻", "Cl"),
        ("SO42-", "SO4^2-"),  # an unmarked charge is ambiguous and never matches
        ("SO42-", "SO42-"),
        ("Na+", "Na^+"),
        ("2H2O", "H2O"),
        ("H2O →", "H2O"),
        ("x²", "x2"),
        ("", "H2O"),
    ],
)
def test_a_different_or_unparseable_formula_never_matches(written, authored):
    assert not chem.matches(written, authored, FORMULA)


def test_an_ambiguous_charge_is_named_by_the_checker():
    assert "ambiguous charge" in (chem.evidence_problem("SO42-", FORMULA) or "")
    assert chem.evidence_problem("SO4^2-", FORMULA) is None
    assert chem.evidence_problem("co2", FORMULA) is not None
    assert chem.evidence_problem("Ca(OH", FORMULA) is not None


AUTHORED = "2H2 + O2 → 2H2O"


@pytest.mark.parametrize(
    ("written", "spec", "expected"),
    [
        ("O2 + 2H2 → 2H2O", _equation(), True),  # species order is free
        ("2H₂ + O₂ → 2H₂O", _equation(), True),
        ("2H2 + O2 -> 2H2O", _equation(), True),
        ("2H2 + O2 --> 2H2O", _equation(), True),
        ("2 H2 + O2 → 2 H2O", _equation(), True),
        ("4H2 + 2O2 → 4H2O", _equation(), False),
        ("4H2 + 2O2 → 4H2O", _equation(coefficients="multiples"), True),
        ("H2 + O2 → H2O", _equation(coefficients="multiples"), False),
        ("H2 + O2 → H2O", _equation(coefficients="ignore"), True),
        ("H2 + O2 → H2O", _equation(), False),
        ("2H2O → 2H2 + O2", _equation(coefficients="ignore"), False),  # sides swapped
        ("2H2 + O2 → 2H2O + H2", _equation(coefficients="ignore"), False),  # extra species
        ("2H2 → 2H2O", _equation(coefficients="ignore"), False),  # a species missing
        ("2H2 + O2 = 2H2O", _equation(), False),  # "=" is no arrow unless listed
        ("2H2 + O2 = 2H2O", _equation(arrows=["→", "="]), True),
        ("2H2 + O2 ⇌ 2H2O", _equation(), False),
        ("2H2 + O2 <=> 2H2O", _equation(arrows=["→", "⇌"]), True),
        ("2H2 + O2 ⇌ 2H2O", _equation(arrows=["⇌"]), True),
        ("2H2 + O2 → 2H2O", _equation(arrows=["⇌"]), False),
        ("2H2 + O2 2H2O", _equation(), False),  # no arrow
        ("2H2 + O2 → 2H2O → H2", _equation(), False),  # two arrows
        ("2H2 + → 2H2O", _equation(), False),  # an empty species
        ("2h2 + o2 → 2h2o", _equation(), False),  # case is kept
    ],
)
def test_equations_compare_by_formulae_coefficients_and_arrow(written, spec, expected):
    assert chem.matches(written, AUTHORED, spec) is expected


def test_half_and_fractional_coefficients():
    authored = "H2 + ½O2 → H2O"
    assert chem.matches("H2 + ½O2 → H2O", authored, _equation())
    assert chem.matches("H2 + 1/2O2 → H2O", authored, _equation())
    assert chem.matches("2H2 + O2 → 2H2O", authored, _equation(coefficients="multiples"))
    assert not chem.matches("2H2 + O2 → 2H2O", authored, _equation())


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("2H2(g) + O2(g) → 2H2O(l)", True),
        ("2H2(G) + O2(g) → 2H2O(L)", True),
        ("2H2 (g) + O2 (g) → 2H2O (l)", True),
        ("2H2(g) + O2(g) → 2H2O(g)", False),  # a wrong state
        ("2H2(g) + O2 → 2H2O(l)", False),  # a missing state
        ("2H2 + O2 → 2H2O", False),
    ],
)
def test_required_state_symbols_must_equal_the_authored_ones(written, expected):
    spec = _equation(state_symbols="required")
    assert chem.matches(written, "2H2(g) + O2(g) → 2H2O(l)", spec) is expected


def test_state_symbols_are_ignored_unless_required():
    spec = _equation()
    assert chem.matches("2H2 + O2 → 2H2O", "2H2(g) + O2(g) → 2H2O(l)", spec)
    assert chem.matches("2H2(g) + O2(g) → 2H2O(g)", AUTHORED, spec)


def test_aqueous_silver_chloride_parses_with_charges():
    text = "Ag⁺(aq) + Cl⁻(aq) → AgCl(s)"
    parsed = chem.parse_equation(text)
    assert parsed is not None
    assert parsed.arrow == "→"
    assert set(parsed.left) == {"Ag^+", "Cl^-"}
    assert parsed.left["Ag^+"].state == "aq"
    assert parsed.right["AgCl"].state == "s"
    spec = _equation(state_symbols="required")
    assert chem.matches("Ag^+(aq) + Cl^-(aq) -> AgCl(s)", text, spec)
    assert chem.matches("Cl⁻(aq) + Ag⁺(AQ) → AgCl(S)", text, spec)
    assert not chem.matches("Ag⁺(aq) + Cl⁻(aq) → AgCl(aq)", text, spec)
    assert not chem.matches("Ag(aq) + Cl(aq) → AgCl(s)", text, spec)
    assert chem.matches("Fe^3+ + 3OH^- → Fe(OH)3", "Fe³⁺ + 3OH⁻ → Fe(OH)₃", _equation())


def test_an_ambiguous_charge_in_an_equation_never_matches_and_is_refused():
    assert not chem.matches("SO42- + Ba2+ → BaSO4", "SO4²⁻ + Ba²⁺ → BaSO4", _equation())
    assert "ambiguous charge" in (chem.evidence_problem("SO42- + Ba^2+ → BaSO4", _equation()) or "")


def test_the_checker_refuses_an_authored_equation_that_cannot_match_itself():
    spec = _equation()
    assert chem.evidence_problem(AUTHORED, spec) is None
    assert chem.evidence_problem("2H2 + O2 2H2O", spec) is not None
    assert chem.evidence_problem("2H2 + O2 = 2H2O", spec) is not None  # "=" not listed
    assert chem.evidence_problem("2H2 + O2 → 2h2o", spec) is not None
    required = _equation(state_symbols="required")
    assert chem.evidence_problem(AUTHORED, required) is not None  # no states authored
    assert chem.evidence_problem("2H2(g) + O2(g) → 2H2O(l)", required) is None


def test_a_formula_spec_takes_no_equation_options():
    for option in ({"coefficients": "ignore"}, {"state_symbols": "required"}, {"arrows": ["="]}):
        with pytest.raises(ValueError, match="equation only"):
            _spec(form="formula", **option)
    with pytest.raises(ValueError):
        _spec(form="equation", arrows=[])
    with pytest.raises(ValueError):
        _spec(form="equation", arrows=["->"])


# ------------------------------------------------------------------------- inside the award engine


def _point(pid: str, kind: str = "B", value: int = 1, **fields: Any) -> dict[str, Any]:
    return {"id": pid, "kind": kind, "value": value, **fields}


def _rubric(*points: dict[str, Any], tariff: int | None = None, **fields: Any) -> dict[str, Any]:
    marks = sum(p["value"] for p in points) if tariff is None else tariff
    return {"leaf_id": "1a", "tariff": marks, "points": list(points), **fields}


def _spec_of(*lines: str, work: tuple[str, ...] = ()) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [{"region": "working", "lines": list(work)}] if work else []
    blocks += [{"region": "answer", "text": line} for line in lines]
    return {"leaf_id": "1a", "class": "test", "blocks": blocks}


def test_a_chem_point_matches_a_respelled_formula_a_plain_point_does_not():
    chemical = _point("p1", evidence_any=["H2O"], chem={"form": "formula"})
    plain = _point("p1", evidence_any=["H2O"])
    answer = _spec_of("H₂O")
    assert award.award(_rubric(chemical), answer) == {"p1": True}
    assert award.award(_rubric(plain), answer) == {"p1": False}


def test_the_normalisation_is_scoped_to_the_chem_point():
    chemical = _point("p1", evidence_any=["CO2"], chem={"form": "formula"})
    plain = _point("p2", evidence_any=["x2"])
    rubric = _rubric(chemical, plain)
    both = _spec_of("CO₂", "x²")
    assert award.award(rubric, both) == {"p1": True, "p2": False}  # x² is not x2


def test_chem_contradictions_use_the_same_comparison():
    point = _point("p1", evidence_any=["CO2"], contradicts_any=["CO"], chem={"form": "formula"})
    assert award.award(_rubric(point), _spec_of("CO₂")) == {"p1": True}
    assert award.award(_rubric(point), _spec_of("CO₂", "CO")) == {"p1": False}


def test_cambridge_splits_the_equation_marks_into_formulae_balance_and_states():
    given = "2H2(g) + O2(g) → 2H2O(l)"
    rubric = _rubric(
        _point(
            "m1", "M", evidence_any=[given], chem={"form": "equation", "coefficients": "ignore"}
        ),
        _point("m2", "M", evidence_any=[given], chem={"form": "equation"}, depends_on=["m1"]),
        _point(
            "m3",
            "M",
            evidence_any=[given],
            chem={"form": "equation", "coefficients": "ignore", "state_symbols": "required"},
            depends_on=["m1"],
        ),
        tariff=3,
    )
    assert award.award(rubric, _spec_of(given)) == {"m1": True, "m2": True, "m3": True}
    unbalanced = "H2(g) + O2(g) → H2O(l)"
    assert award.award(rubric, _spec_of(unbalanced)) == {"m1": True, "m2": False, "m3": True}
    stateless = "2H2 + O2 → 2H2O"
    assert award.award(rubric, _spec_of(stateless)) == {"m1": True, "m2": True, "m3": False}
    wrong = "2H2 + O2 → 2H2O2"
    assert award.award(rubric, _spec_of(wrong)) == {"m1": False, "m2": False, "m3": False}


def test_chem_evidence_may_be_written_in_the_working():
    point = _point("p1", "M", evidence_any=["2Mg + O2 → 2MgO"], chem={"form": "equation"})
    spec = _spec_of("MgO", work=("2Mg + O₂ -> 2MgO",))
    assert award.award(_rubric(point), spec) == {"p1": True}


def test_chem_placeholders_are_filled_from_the_inputs():
    point = _point("p1", "M", evidence_any=["{n}Mg + O2 → {n}MgO"], chem={"form": "equation"})
    rubric = _rubric(point, inputs={"n": 2})
    assert award.award(rubric, _spec_of("2Mg + O₂ → 2MgO")) == {"p1": True}
    assert award.award(rubric, _spec_of("Mg + O₂ → MgO")) == {"p1": False}


NO_OTHER_SOURCE = "a chem point takes no slot, target or criteria"


@pytest.mark.parametrize(
    ("point", "message"),
    [
        (
            _point("p1", "A", target={"value": 1}, standalone=True, chem={"form": "formula"}),
            "only B, M, C and dep points take chem",
        ),
        (_point("p1", "B", target={"value": 1}, chem={"form": "formula"}), NO_OTHER_SOURCE),
        (
            _point("p1", "B", criteria=[{"measure": "count", "min": 1}], chem={"form": "formula"}),
            NO_OTHER_SOURCE,
        ),
        (
            _point("p1", "SC", evidence_any=["H2O"], chem={"form": "formula"}),
            "only B, M, C and dep points take chem",
        ),
        (
            _point("p1", "B", evidence_any=[], chem={"form": "formula"}),
            "a chem point needs evidence",
        ),
        (
            _point("p1", "B", evidence_any=["H2O"], slot=0, chem={"form": "formula"}),
            NO_OTHER_SOURCE,
        ),
        (
            _point("p1", "B", evidence_any=["co2"], chem={"form": "formula"}),
            "chem evidence 'co2'",
        ),
        (
            _point("p1", "B", evidence_any=["SO42-"], chem={"form": "formula"}),
            "ambiguous charge",
        ),
        (
            _point("p1", "B", evidence_any=["2H2 + O2 2H2O"], chem={"form": "equation"}),
            "exactly one arrow",
        ),
        (
            _point(
                "p1",
                "B",
                evidence_any=["H2O"],
                contradicts_any=["h2o"],
                chem={"form": "formula"},
            ),
            "chem evidence 'h2o'",
        ),
    ],
)
def test_the_validator_refuses_a_chem_point_that_cannot_work(point, message):
    with pytest.raises(ValueError, match=message):
        award.Rubric.model_validate(_rubric(point, tariff=1))


def _first_n_gases(*, count: int = 2, **group: Any) -> dict[str, Any]:
    """ "State two gases": a first_n list of chemical formulae, one mark each (decision 131)."""
    formula = {"form": "formula"}
    points = [
        _point("g1", evidence_any=["CO2"], contradicts_any=["CO"], chem=formula),
        _point("g2", evidence_any=["SO2"], chem=formula),
        _point("g3", evidence_any=["NO2"], chem=formula),
    ]
    listed = {"id": "gas", "kind": "first_n", "members": ["g1", "g2", "g3"], "select_count": count}
    return _rubric(*points, tariff=count, groups=[listed | group])


@pytest.mark.parametrize(
    ("lines", "awards", "marks"),
    [
        (("CO₂", "SO₂"), {"g1": True, "g2": True, "g3": False}, 2),  # respelled, both within n
        (("CO₂", "SO₂", "NO₂"), {"g1": True, "g2": True, "g3": False}, 2),  # a third is beyond n
        (("CH4", "CO₂", "SO₂"), {"g1": True, "g2": False, "g3": False}, 1),  # wrong is response 1
        (("SO 2", "NO₂"), {"g1": False, "g2": True, "g3": True}, 2),  # spaces inside are dropped
        (("CO₂", "CO", "SO₂"), {"g1": False, "g2": True, "g3": False}, 1),  # CO2 + CO: one pair
        (("co2", "so2"), {"g1": False, "g2": False, "g3": False}, 0),  # case is kept
    ],
)
def test_a_first_n_list_of_chem_answers_compares_them_as_formulae(lines, awards, marks):
    result = award.evaluate(_first_n_gases(), _spec_of("\n".join(lines)))
    assert result.awards == awards
    assert result.official_marks == marks


def test_a_first_n_list_of_equations_compares_each_as_an_equation():
    equation = {"form": "equation", "coefficients": "multiples"}
    points = [
        _point("e1", evidence_any=["2Mg + O2 → 2MgO"], chem=equation),
        _point("e2", evidence_any=["N2 + 3H2 → 2NH3"], chem=equation),
    ]
    group = {"id": "g", "kind": "first_n", "members": ["e1", "e2"], "select_count": 2}
    rubric = _rubric(*points, tariff=2, groups=[group])
    both = _spec_of("4Mg + 2O₂ -> 4MgO\nN₂ + 3H₂ → 2NH₃")
    assert award.evaluate(rubric, both).awards == {"e1": True, "e2": True}
    wrong = _spec_of("Mg + O₂ → MgO\nN₂ + 3H₂ → 2NH₃")
    assert award.evaluate(rubric, wrong).awards == {"e1": False, "e2": True}


def test_plain_and_chem_members_of_one_first_n_group_each_keep_their_own_comparison():
    members = [
        _point("p1", evidence_any=["NaCl"], chem={"form": "formula"}),
        _point("p2", evidence_any=["H₂O"]),
    ]
    group = {"id": "g", "kind": "first_n", "members": ["p1", "p2"], "select_count": 2}
    rubric = _rubric(*members, tariff=2, groups=[group])
    assert award.award(rubric, _spec_of("NaCl\nH₂O")) == {"p1": True, "p2": True}
    assert award.award(rubric, _spec_of("N a C l\nH2O")) == {"p1": True, "p2": False}


def test_an_ignore_form_that_is_a_chem_members_formula_is_refused():
    rubric = _first_n_gases(ignore_any=["C O₂"])
    with pytest.raises(ValueError, match="ignore_any form 'C O₂' is also evidence"):
        award.Rubric.model_validate(rubric)


def test_a_chem_point_may_be_a_table_cell():
    point = _point(
        "p1",
        evidence_any=["2Mg + O2 → 2MgO"],
        contradicts_any=["Mg + O2 → MgO"],
        cell=[1, 2],
        chem={"form": "equation"},
    )
    formula = _point("p2", evidence_any=["H2O"], cell=[2, 1], chem={"form": "formula"})
    rubric = {**_rubric(point, formula), "answer_type": "table"}

    def table(*cells: tuple[int, int, str]) -> dict[str, Any]:
        block = {"region": "table", "cells": [{"row": r, "col": c, "text": t} for r, c, t in cells]}
        return {"leaf_id": "1a", "class": "test", "blocks": [block]}

    right = table((1, 2, "2Mg + O₂ -> 2MgO"), (2, 1, "H₂O"))
    assert award.evaluate(rubric, right).awards == {"p1": True, "p2": True}
    elsewhere = table((1, 1, "2Mg + O₂ -> 2MgO"), (1, 2, "H₂O"))
    assert award.evaluate(rubric, elsewhere).awards == {"p1": False, "p2": False}
    unbalanced = table((1, 2, "Mg + O₂ → MgO"), (2, 1, "H₂O₂"))
    assert award.evaluate(rubric, unbalanced).awards == {"p1": False, "p2": False}
    twice = table((1, 2, "2Mg + O₂ -> 2MgO"))
    twice["blocks"].append(
        {"region": "table", "cells": [{"row": 1, "col": 2, "text": "Mg + O₂ → MgO"}]}
    )
    both = award.evaluate(
        rubric, twice
    )  # the same cell written twice: right, then the contradiction
    assert both.awards["p1"] is False
    assert "contradicted by" in both.reasons["p1"]


def test_mutation_equality_in_a_first_n_list_or_a_cell_turns_the_chem_tests_red(monkeypatch):
    """Falling back to string equality loses the respelled formula in both places."""
    cell = _point("p1", evidence_any=["H2O"], cell=[0, 0], chem={"form": "formula"})
    block = {"region": "table", "cells": [{"row": 0, "col": 0, "text": "H₂O"}]}
    table = {"leaf_id": "1a", "class": "test", "blocks": [block]}
    rubric = {**_rubric(cell), "answer_type": "table"}
    lines = _spec_of("CO₂\nSO₂")
    assert award.evaluate(_first_n_gases(), lines).official_marks == 2
    assert award.award(rubric, table) == {"p1": True}
    monkeypatch.setattr(chem, "matches", lambda written, authored, spec: written == authored)
    assert award.evaluate(_first_n_gases(), lines).official_marks == 0
    assert award.award(rubric, table) == {"p1": False}


def test_chem_may_sit_in_an_any_n_group():
    members = [
        _point("p1", evidence_any=["NaCl"], chem={"form": "formula"}),
        _point("p2", evidence_any=["KCl"], chem={"form": "formula"}),
    ]
    group = {"id": "g", "kind": "any_n", "members": ["p1", "p2"], "select_count": 1}
    rubric = _rubric(*members, tariff=1, groups=[group])
    assert award.award(rubric, _spec_of("NaCl", "KCl")) == {"p1": True, "p2": True}
    assert award.evaluate(rubric, _spec_of("NaCl", "KCl")).official_marks == 1


def test_mutation_without_normalisation_the_chem_tests_would_be_red(monkeypatch):
    """Forcing a plain string comparison turns the formula match red, so the test is not vacuous."""
    point = _point("p1", evidence_any=["H2O"], chem={"form": "formula"})
    assert award.award(_rubric(point), _spec_of("H₂O")) == {"p1": True}
    monkeypatch.setattr(chem, "matches", lambda written, authored, spec: written == authored)
    assert award.award(_rubric(point), _spec_of("H₂O")) == {"p1": False}
