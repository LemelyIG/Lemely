"""Writer personas: deterministic, in-range, twelve distinct."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from scripts.synth_written.hw import fonts
from scripts.synth_written.hw.persona import (
    X_HEIGHT_MM_RANGE,
    WriterPersona,
    make_persona,
    make_personas,
)
from scripts.synth_written.hw.strokes import FontStrokeSource

needs_cache = pytest.mark.skipif(
    not fonts.cache_ready(),
    reason="font cache missing; run: python -I scripts/synth_written/hw/fonts.py fetch",
)

SCAN_DPI = 150  # phone-mild and phone-moderate capture
MIN_X_HEIGHT_PX = 14.0  # a careful reader needs about this much to tell 0, 6, 8 and 9 apart
MIN_STROKE_PX = 1.4  # thinner strokes break into fragments after the phone blur and JPEG


def test_make_persona_is_deterministic_per_name_and_seed():
    assert make_persona("ada", 7) == make_persona("ada", 7)
    assert make_persona("ada", 7) != make_persona("ada", 8)
    assert make_persona("ada", 7) != make_persona("bea", 7)
    assert make_persona("ada", 7).name == "ada"


@pytest.mark.parametrize("seed", range(40))
def test_persona_fields_are_in_range(seed):
    p = make_persona(f"w{seed}", seed)
    assert -6.0 <= p.slant_deg <= 14.0
    assert 2.5 <= p.x_height_mm <= 3.2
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


def test_x_height_floor_keeps_digits_readable_at_scan_resolution():
    """At 2.05 mm the x-height is 12 px at 150 dpi and the digits are barely taller."""
    px_per_mm = SCAN_DPI / 25.4
    assert X_HEIGHT_MM_RANGE[0] * px_per_mm >= MIN_X_HEIGHT_PX
    drawn = [make_persona(f"w{i}", i).x_height_mm for i in range(300)]
    assert min(drawn) * px_per_mm >= MIN_X_HEIGHT_PX


def _drawn_fonts() -> set[str]:
    drawn: set[str] = set()
    for i in range(300):
        p = make_persona(f"w{i}", i)
        drawn |= {p.primary_font, p.secondary_font}
    return drawn


def _weight(outlines: tuple[np.ndarray, ...]) -> float:
    """Mean stroke width of filled outlines in x-heights: twice the net area over the perimeter."""
    area = perim = 0.0
    for c in outlines:
        nxt = np.roll(c, -1, axis=0)
        area += 0.5 * float(np.sum(c[:, 0] * nxt[:, 1] - nxt[:, 0] * c[:, 1]))
        perim += float(np.sum(np.hypot(*(nxt - c).T)))
    return 2.0 * abs(area) / perim


def test_no_persona_is_given_the_hairline_face():
    """Shadows Into Light strokes are about 0.07-0.09 x-heights: ghost loops after the scan."""
    assert "Shadows Into Light" not in _drawn_fonts()


@needs_cache
def test_every_font_a_persona_draws_keeps_digit_and_o_strokes_visible_at_150_dpi():
    xh_px = X_HEIGHT_MM_RANGE[0] * SCAN_DPI / 25.4
    drawn = _drawn_fonts()
    assert len(drawn) >= 6  # the check below is meaningless on a one-font pool
    for family in sorted(drawn):
        other = next(f for f in sorted(drawn) if f != family)
        persona = dataclasses.replace(
            make_persona("t", 1), primary_font=family, secondary_font=other
        )
        glyphs = FontStrokeSource(secondary_rate=0.0).line_ink(
            "0123456789o", persona, np.random.default_rng(0)
        )
        for g in glyphs:
            assert _weight(g.outlines) * xh_px >= MIN_STROKE_PX, (family, g.char)
