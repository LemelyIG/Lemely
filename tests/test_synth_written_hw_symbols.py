"""Stroke-primitive symbols and the per-subject glyph-coverage check."""

from __future__ import annotations

import string

import numpy as np
import pytest

from scripts.synth_written.hw import fonts, symbols

LISTED_SYMBOLS = {
    "\u2212",  # minus
    "\u00d7",  # times
    "\u00f7",  # divide
    "\u2206",  # increment (Delta)
    "\u0394",  # Greek capital Delta
    "\u03a9",  # Omega
    "\u03bc",  # mu
    "\u00b0",  # degree
    "\u00b2",
    "\u00b3",
    "\u207b",  # superscript minus
    "\u00b9",
    "\u221a",  # square root
    "\u03c0",  # pi
    "\u2264",
    "\u2265",
    "\u2248",
    "\u2192",  # arrow
    "\u00bd",  # one half
    "\u2015",  # horizontal bar, drawn as a fraction bar
}
ASCII_PUNCT = set("+-=/().,%")


@pytest.mark.parametrize("subject", ["physics", "maths"])
def test_required_charset_has_the_listed_characters(subject):
    req = symbols.required_charset(subject)
    assert set(string.digits) <= req
    assert set(string.ascii_letters) <= req
    assert req >= ASCII_PUNCT
    assert req >= LISTED_SYMBOLS


def test_required_charset_rejects_unknown_subject():
    with pytest.raises(ValueError, match="subject"):
        symbols.required_charset("chemistry")


def test_every_required_symbol_has_a_primitive():
    for subject in ("physics", "maths"):
        wanted = {c for c in symbols.required_charset(subject) if ord(c) > 127}
        assert wanted <= set(symbols.PRIMITIVES), wanted - set(symbols.PRIMITIVES)


def _ascii_font(ch: str) -> bool:
    return ch in string.printable


@pytest.mark.parametrize("subject", ["physics", "maths"])
def test_coverage_is_complete_when_a_font_has_ascii_and_primitives_exist(subject):
    assert symbols.coverage_gaps(subject, _ascii_font) == frozenset()


@pytest.mark.parametrize("subject", ["physics", "maths"])
def test_coverage_fails_when_a_primitive_is_removed(subject, monkeypatch):
    monkeypatch.delitem(symbols.PRIMITIVES, "\u221a")
    assert symbols.coverage_gaps(subject, _ascii_font) == frozenset({"\u221a"})


def test_coverage_fails_when_a_font_lacks_a_plain_character_with_no_primitive():
    def no_plus(ch: str) -> bool:
        return ch != "+" and ch in string.printable

    assert symbols.coverage_gaps("physics", no_plus) == frozenset({"+"})


def test_coverage_counts_a_font_glyph_as_cover_without_a_primitive(monkeypatch):
    monkeypatch.delitem(symbols.PRIMITIVES, "\u00d7")
    has_times = lambda ch: ch in string.printable or ch == "\u00d7"  # noqa: E731
    assert symbols.coverage_gaps("physics", has_times) == frozenset()


needs_cache = pytest.mark.skipif(
    not fonts.cache_ready(),
    reason="font cache missing; run: python -I scripts/synth_written/hw/fonts.py fetch",
)


@needs_cache
@pytest.mark.parametrize("subject", ["physics", "maths"])
@pytest.mark.parametrize("family", fonts.families())
def test_every_required_character_is_covered_for_every_locked_font(subject, family):
    font = fonts.load_font(family)
    assert symbols.coverage_gaps(subject, font.has_glyph) == frozenset()


@needs_cache
def test_removing_a_primitive_no_font_has_fails_real_coverage(monkeypatch):
    loaded = [fonts.load_font(f) for f in fonts.families()]
    required = symbols.required_charset("maths")
    primitive_only = sorted(
        c for c in symbols.PRIMITIVES if c in required and not any(f.has_glyph(c) for f in loaded)
    )
    assert "\u2192" in primitive_only and "\u207b" in primitive_only, (
        "premise: arrows and super-minus are never in a font"
    )
    for ch in primitive_only:
        with monkeypatch.context() as m:
            m.delitem(symbols.PRIMITIVES, ch)
            for font in loaded:
                assert ch in symbols.coverage_gaps("maths", font.has_glyph), (font.family, ch)


def test_percent_has_a_fallback_primitive_for_fonts_that_lack_it():
    assert symbols.has_primitive("%")
    assert symbols.use_primitive("%", font_has_glyph=False)
    assert not symbols.use_primitive("%", font_has_glyph=True)  # the font wins for plain ASCII


def test_non_ascii_symbols_are_always_primitives_even_when_the_font_has_them():
    assert symbols.use_primitive("\u00d7", font_has_glyph=True)
    assert symbols.use_primitive("\u00b2", font_has_glyph=True)
    assert not symbols.use_primitive("a", font_has_glyph=True)
    assert not symbols.use_primitive("a", font_has_glyph=False)  # no primitive exists for it


def test_primitives_are_finite_and_sane():
    rng = np.random.default_rng(1)
    for ch in symbols.PRIMITIVES:
        advance, strokes = symbols.draw_primitive(ch, rng, 1.0)
        assert 0.2 < advance < 2.5, ch
        assert strokes, ch
        for s in strokes:
            assert s.ndim == 2 and s.shape[1] == 2 and len(s) >= 2, ch
            assert np.isfinite(s).all(), ch
            assert s[:, 1].min() > -0.9 and s[:, 1].max() < 2.2, ch
            reach = 2.6 if ch == "\u221a" else 0.3  # a root sign's bar runs over the radicand
            assert s[:, 0].min() > -0.3 and s[:, 0].max() < advance + reach, ch


def test_primitive_draws_are_jittered_but_deterministic():
    a1 = symbols.draw_primitive("\u00d7", np.random.default_rng(5), 1.0)[1]
    a2 = symbols.draw_primitive("\u00d7", np.random.default_rng(5), 1.0)[1]
    b = symbols.draw_primitive("\u00d7", np.random.default_rng(6), 1.0)[1]
    assert all(np.array_equal(x, y) for x, y in zip(a1, a2, strict=True))
    assert not all(np.array_equal(x, y) for x, y in zip(a1, b, strict=True))


def test_no_primitive_draw_repeats_across_a_hundred_draws():
    rng = np.random.default_rng(0)
    seen = {symbols.draw_primitive("\u00b2", rng, 1.0)[1][0].tobytes() for _ in range(100)}
    assert len(seen) == 100


def test_neater_writer_jitters_less():
    def spread(sigma: float) -> float:
        rng = np.random.default_rng(3)
        base = symbols.draw_primitive("\u03c0", np.random.default_rng(0), 0.0)[1]
        devs = []
        for _ in range(60):
            drawn = symbols.draw_primitive("\u03c0", rng, sigma)[1]
            devs.append(np.mean([np.abs(d - b).mean() for d, b in zip(drawn, base, strict=True)]))
        return float(np.mean(devs))

    assert spread(0.5) < spread(1.5)
    assert spread(0.0) == pytest.approx(0.0, abs=1e-9)


def test_superscripts_sit_above_the_x_height():
    rng = np.random.default_rng(2)
    for ch in "\u00b2\u00b3\u00b9\u207b":
        strokes = symbols.draw_primitive(ch, rng, 0.0)[1]
        ys = np.concatenate([s[:, 1] for s in strokes])
        assert ys.min() > 0.75, ch
        assert ys.max() < 1.9, ch


def test_all_ten_superscript_digits_exist():
    for ch in "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079":
        assert symbols.has_primitive(ch), hex(ord(ch))


def test_square_root_overbar_runs_past_its_advance_over_the_radicand():
    advance, strokes = symbols.draw_primitive("\u221a", np.random.default_rng(0), 0.0)
    top = max(s[:, 1].max() for s in strokes)
    assert top > 1.2  # reaches cap height
    xs = np.concatenate([s[:, 0] for s in strokes])
    assert xs.max() > advance + 0.8  # the next glyph sits under the bar


def test_normalise_maps_typographic_variants_to_supported_characters():
    assert symbols.normalise_text("it\u2019s\u00a05\u2013 3") == "it's 5- 3"
    assert symbols.normalise_text("10 \u00b5F") == "10 \u03bcF"
    assert symbols.normalise_text("5 \u2126") == "5 \u03a9"
    assert symbols.normalise_text("a\u2044b") == "a/b"
    assert symbols.normalise_text("plain") == "plain"


def test_one_half_numerator_and_denominator_are_legibly_large():
    strokes = symbols.draw_primitive("\u00bd", np.random.default_rng(0), 0.0)[1]
    numerator, denominator = strokes[0], strokes[-1]
    assert np.ptp(numerator[:, 1]) > 0.65
    assert np.ptp(denominator[:, 1]) > 0.65
    assert (
        numerator[:, 0].max() < denominator[:, 0].min() + 0.3
    )  # numerator left, denominator right
