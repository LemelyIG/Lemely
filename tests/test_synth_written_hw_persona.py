"""Writer personas: deterministic, in-range, twelve distinct."""

from __future__ import annotations

import dataclasses

import pytest

from scripts.synth_written.hw import fonts
from scripts.synth_written.hw.persona import WriterPersona, make_persona, make_personas


def test_make_persona_is_deterministic_per_name_and_seed():
    assert make_persona("ada", 7) == make_persona("ada", 7)
    assert make_persona("ada", 7) != make_persona("ada", 8)
    assert make_persona("ada", 7) != make_persona("bea", 7)
    assert make_persona("ada", 7).name == "ada"


@pytest.mark.parametrize("seed", range(40))
def test_persona_fields_are_in_range(seed):
    p = make_persona(f"w{seed}", seed)
    assert -6.0 <= p.slant_deg <= 14.0
    assert 2.0 <= p.x_height_mm <= 3.2
    assert p.pen in {"blue", "black", "pencil"}
    assert p.neatness_sigma > 0
    assert 0.5 <= p.pressure <= 1.0
    assert 0.95 <= p.letter_spacing <= 1.3
    assert p.primary_font != p.secondary_font
    assert p.primary_font in fonts.families()
    assert p.secondary_font in fonts.families()


def test_twelve_distinct_personas_and_deterministic():
    ps = make_personas(2026)
    assert len(ps) == 12
    assert len({p.name for p in ps}) == 12
    assert len(set(ps)) == 12
    assert ps == make_personas(2026)
    assert ps != make_personas(2027)


def test_twelve_personas_mix_pens_and_fonts():
    ps = make_personas(1)
    assert {p.pen for p in ps} >= {"blue", "black"}
    assert len({p.primary_font for p in ps}) >= 4
    assert len({round(p.slant_deg) for p in ps}) >= 4


def test_persona_is_frozen_and_validates_ranges():
    p = make_persona("ada", 1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.slant_deg = 0.0  # type: ignore[misc]
    with pytest.raises(ValueError, match="slant"):
        dataclasses.replace(p, slant_deg=30.0)
    with pytest.raises(ValueError, match="x_height"):
        dataclasses.replace(p, x_height_mm=5.0)
    with pytest.raises(ValueError, match="pen"):
        dataclasses.replace(p, pen="red")  # type: ignore[arg-type]
    assert isinstance(dataclasses.replace(p, pen="pencil"), WriterPersona)
