"""The StrokeSource seam and its default, font-backed implementation."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

import numpy as np
import pytest

from scripts.synth_written.hw import fonts
from scripts.synth_written.hw.persona import WriterPersona, make_persona
from scripts.synth_written.hw.strokes import (
    COMMON_CHARS,
    FontStrokeSource,
    GlyphInk,
    StrokeSource,
    UnsupportedCharacterError,
)

needs_cache = pytest.mark.skipif(
    not fonts.cache_ready(),
    reason="font cache missing; run: python -I scripts/synth_written/hw/fonts.py fetch",
)


def _persona(primary: str = "Kalam", secondary: str = "Patrick Hand") -> WriterPersona:
    return dataclasses.replace(
        make_persona("t", 1), primary_font=primary, secondary_font=secondary, neatness_sigma=1.0
    )


class _Bars:
    """A trivial StrokeSource: every non-space character is a vertical bar."""

    def line_ink(
        self, text: str, persona: WriterPersona, rng: np.random.Generator
    ) -> Sequence[GlyphInk]:
        bar = np.array([[0.1, 0.0], [0.1, 1.0]])
        return [
            GlyphInk(c, 0.5) if c == " " else GlyphInk(c, 0.5, strokes=(bar,), origin="bars")
            for c in text
        ]


def test_any_object_with_line_ink_is_a_stroke_source():
    assert isinstance(_Bars(), StrokeSource)
    assert isinstance(FontStrokeSource(), StrokeSource)
    assert not isinstance(object(), StrokeSource)


def test_glyph_ink_space_has_no_ink():
    assert GlyphInk(" ", 0.4).is_blank
    assert not GlyphInk("a", 0.4, strokes=(np.zeros((2, 2)),)).is_blank


def test_common_chars_are_the_fifteen_most_frequent():
    assert len(COMMON_CHARS) == 15
    assert set("etaoinshr") <= set(COMMON_CHARS)


@needs_cache
def test_one_glyph_ink_per_character_with_spaces_blank():
    glyphs = FontStrokeSource().line_ink("a b = 3", _persona(), np.random.default_rng(0))
    assert [g.char for g in glyphs] == list("a b = 3")
    assert all(g.is_blank and g.advance > 0 for g in glyphs if g.char == " ")
    assert all(not g.is_blank for g in glyphs if g.char != " ")


@needs_cache
def test_letters_come_from_the_font_and_symbols_from_primitives():
    src = FontStrokeSource()
    glyphs = {g.char: g for g in src.line_ink("a\u00d7√", _persona(), np.random.default_rng(0))}
    assert glyphs["a"].outlines and not glyphs["a"].strokes
    assert glyphs["a"].origin in {"Kalam", "Patrick Hand"}
    assert glyphs["\u00d7"].strokes and not glyphs["\u00d7"].outlines
    assert glyphs["\u00d7"].origin == "primitive"
    assert glyphs["√"].origin == "primitive"


@needs_cache
def test_percent_is_a_primitive_only_when_the_font_lacks_it():
    rng = np.random.default_rng(0)
    src = FontStrokeSource()
    lacking = src.line_ink("%", _persona("Covered By Your Grace", "Kalam"), rng)[0]
    has = src.line_ink("%", _persona("Caveat", "Kalam"), rng)[0]
    assert lacking.origin == "primitive" and lacking.strokes
    assert has.origin in {"Caveat", "Kalam"} and has.outlines


@needs_cache
@pytest.mark.parametrize("family", fonts.families())
def test_every_font_is_normalised_to_a_unit_x_height(family):
    other = next(f for f in fonts.families() if f != family)
    g = FontStrokeSource().line_ink("x", _persona(family, other), np.random.default_rng(0))[0]
    top = max(float(c[:, 1].max()) for c in g.outlines)
    assert top == pytest.approx(1.0, abs=0.06)
    assert 0.1 < g.advance < 2.5
    assert 0.05 < g.stroke_w < 0.35


@needs_cache
def test_secondary_font_is_used_on_about_a_fifth_of_common_draws_and_never_on_rare_ones():
    src = FontStrokeSource()
    persona = _persona("Kalam", "Patrick Hand")
    rng = np.random.default_rng(7)
    common = [g for g in src.line_ink("e" * 600, persona, rng)]
    rate = sum(g.origin == "Patrick Hand" for g in common) / len(common)
    assert 0.14 < rate < 0.26
    rare = src.line_ink("z" * 200, persona, rng)
    assert all(g.origin == "Kalam" for g in rare)


@needs_cache
def test_same_rng_gives_identical_ink_and_a_different_rng_does_not():
    src, persona = FontStrokeSource(), _persona()
    text = "Force = mass \u00d7 acceleration ²"

    def run(seed: int):
        return src.line_ink(text, persona, np.random.default_rng(seed))

    a, b, c = run(3), run(3), run(4)
    assert [g.origin for g in a] == [g.origin for g in b]
    for ga, gb in zip(a, b, strict=True):
        assert all(np.array_equal(x, y) for x, y in zip(ga.strokes, gb.strokes, strict=True))
    assert [g.origin for g in a] != [g.origin for g in c] or any(
        not np.array_equal(x, y)
        for ga, gc in zip(a, c, strict=True)
        for x, y in zip(ga.strokes, gc.strokes, strict=False)
    )


@needs_cache
def test_unsupported_characters_are_reported_not_dropped():
    with pytest.raises(UnsupportedCharacterError) as err:
        FontStrokeSource().line_ink("a \u4e2d b \u2603", _persona(), np.random.default_rng(0))
    assert "U+4E2D" in str(err.value) and "U+2603" in str(err.value)


@needs_cache
def test_typographic_variants_are_normalised_before_lookup():
    glyphs = FontStrokeSource().line_ink("it\u2019s", _persona(), np.random.default_rng(0))
    assert [g.char for g in glyphs] == list("it's")


@needs_cache
@pytest.mark.parametrize("ch", list("etaoinshr"))
def test_secondary_glyphs_sit_in_the_primary_advance_so_spacing_stays_even(ch):
    persona = _persona("Kalam", "Patrick Hand")
    rng = np.random.default_rng(0)
    sec = FontStrokeSource(secondary_rate=1.0).line_ink(ch, persona, rng)[0]
    pri = FontStrokeSource(secondary_rate=0.0).line_ink(ch, persona, rng)[0]
    assert sec.origin == "Patrick Hand" and pri.origin == "Kalam"

    def centre(g: GlyphInk) -> float:
        xs = np.concatenate([c[:, 0] for c in g.outlines])
        return float(xs.min() + xs.max()) / 2.0

    assert abs(centre(sec) - centre(pri)) < 0.03
    assert pri.advance - 1e-9 <= sec.advance < pri.advance + 0.3


@needs_cache
def test_digits_never_come_from_the_secondary_face_but_letters_still_do():
    """A second face draws a 0 at another height and weight, so "690" read "69o" or "69"."""
    persona = _persona("Kalam", "Patrick Hand")
    src = FontStrokeSource(secondary_rate=1.0)
    digits = src.line_ink("0123456789 690 1000 5880", persona, np.random.default_rng(0))
    assert {g.origin for g in digits if g.char.isdigit()} == {"Kalam"}
    letters = src.line_ink("etaoinshrdlu", persona, np.random.default_rng(0))
    assert {g.origin for g in letters} == {"Patrick Hand"}


@needs_cache
def test_digit_swap_exclusion_does_not_shift_the_random_stream():
    """One draw per character is spent whether or not the swap applies."""
    persona = _persona("Kalam", "Patrick Hand")
    src = FontStrokeSource(secondary_rate=0.5)
    a = src.line_ink("e0e", persona, np.random.default_rng(9))
    b = src.line_ink("e1e", persona, np.random.default_rng(9))
    assert [g.origin for g in a][::2] == [g.origin for g in b][::2]
