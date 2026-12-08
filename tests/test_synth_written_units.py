"""Structural science units for the synthetic-written truth engine (L10 Part A1)."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.synth_written import award, units


def _target(unit: str, **fields: Any) -> dict[str, Any]:
    return {"value": 0.5, "unit": unit, "unit_required": True, **fields}


def _mark(written: str, unit: str, **fields: Any) -> bool:
    """Whether ``0.5 <written>`` earns a point whose target unit is ``unit`` (no aliases)."""
    point = {
        "id": "p1",
        "kind": "A",
        "value": 1,
        "standalone": True,
        "target": _target(unit, **fields),
    }
    rubric = {"leaf_id": "1a", "tariff": 1, "points": [point]}
    spec = {"leaf_id": "1a", "class": "test", "blocks": [{"region": "answer", "text": written}]}
    return award.award(rubric, spec)["p1"]


@pytest.mark.parametrize(
    "written",
    ["mol dm⁻³", "mol dm^-3", "mol dm-3", "mol/dm3", "mol/dm³", "mol·dm⁻³", "mol.dm^-3"],
)
def test_a_target_unit_accepts_its_structural_spellings_with_no_aliases(written):
    assert _mark(f"0.5 {written}", "mol/dm³")


@pytest.mark.parametrize("written", ["mol/cm³", "g/dm³", "mol/dm²", "mol dm", "dm³/mol", "mol"])
def test_a_different_prefix_base_or_exponent_is_another_unit(written):
    assert not _mark(f"0.5 {written}", "mol/dm³")


@pytest.mark.parametrize(
    ("written", "accepted"),
    [
        ("kJ/mol", "kJ mol⁻¹"),
        ("kJ mol⁻¹", "kJ/mol"),
        ("J/(kg °C)", "J/kg°C"),
        ("J/kg°C", "J kg⁻¹ °C⁻¹"),
        ("J kg⁻¹ °C⁻¹", "J/(kg °C)"),
        ("J/(kg oC)", "J/(kg °C)"),
        ("J/(kg º C)", "J/(kg °C)"),
        ("cm³/min", "cm³ per min"),
        ("cm³ per min", "cm3/min"),
        ("m s⁻²", "m/s²"),
        ("kg m⁻³", "kg/m³"),
        ("m^2", "m²"),
        ("cm3", "cm³"),
    ],
)
def test_equivalent_unit_spellings_are_one_unit(written, accepted):
    assert award._same_unit(written, accepted)
    assert award._same_unit(accepted, written)


@pytest.mark.parametrize(
    ("written", "accepted"),
    [
        ("kJ/mol", "J/mol"),  # another prefix, so another number
        ("J/(kg °C)", "J/kg"),
        ("cm³/min", "cm³/s"),
        ("m/s", "m s"),  # sign of the exponent matters
        ("g/cm³", "kg/m³"),  # no conversion between units
        ("m/s²", "m/s"),
    ],
)
def test_different_units_are_not_merged(written, accepted):
    assert not award._same_unit(written, accepted)


def test_case_alone_is_forgiven_but_never_an_si_prefix():
    assert award._same_unit("MOL/DM3", "mol/dm³")
    assert award._same_unit("M S⁻¹", "m s⁻¹")
    assert not award._same_unit("MW", "mW")
    assert not award._same_unit("MW m⁻²", "mW/m²")
    assert not award._same_unit("Mm/S", "mm/s")


def test_unit_key_is_sorted_symbols_and_exponents_or_none():
    assert units.unit_key("mol/dm³") == (("dm", -3), ("mol", 1))
    assert units.unit_key("J kg⁻¹ °C⁻¹") == (("J", 1), ("kg", -1), ("°C", -1))
    assert (
        units.unit_key("J/(kg °C)") == units.unit_key("J/kg°C") == units.unit_key("J kg^-1 oC^-1")
    )
    assert units.unit_key("kg m^(-3)") == (("kg", 1), ("m", -3))
    for bad in ["", "   ", "//", "m/s/s", "m s ^", "(m", "m)", "3", "mol//dm", "m / ", "(m s)²"]:
        assert units.unit_key(bad) is None, bad


def test_an_unparseable_unit_falls_back_to_the_string_comparison():
    # Neither parses, so only today's rule applies: equal, or equal but for harmless case.
    assert units.unit_key("N/m//") is None
    assert award._same_unit("N/m//", "N/m//")
    assert award._same_unit("n/m//", "N/m//")
    assert not award._same_unit("N/m//", "N/m")
    assert not award._same_unit("N/m", "N/m//")


def test_ignoring_exponents_would_wrongly_pass_mol_per_dm(monkeypatch):
    """Mutation: with a ``unit_key`` blind to exponents, the guard test above would be red."""
    assert not award._same_unit("mol/dm", "mol/dm³")
    real = units.unit_key

    def blind(text: str) -> tuple[tuple[str, int], ...] | None:
        key = real(text)
        return None if key is None else tuple((sym, 1 if exp > 0 else -1) for sym, exp in key)

    monkeypatch.setattr(units, "unit_key", blind)
    assert award._same_unit("mol/dm", "mol/dm³")  # the mutation passes where the real code refuses


def test_existing_aliases_and_case_rules_are_unchanged():
    assert _mark("0.5 M/S", "m/s")
    assert not _mark("0.5 M", "m/s")
    assert _mark("0.5 cm2", "cm²")
    assert _mark("0.5 m s⁻¹", "m/s")
