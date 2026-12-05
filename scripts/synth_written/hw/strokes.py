"""The StrokeSource seam: where a line of text becomes ink geometry.

The renderer never touches fonts. It asks a :class:`StrokeSource` for one
:class:`GlyphInk` per character of a line, then lays out, distorts and inks them. The
default :class:`FontStrokeSource` draws from pinned OFL fonts plus Bezier primitives for
symbols. An internal-only handwriting model can replace it by implementing the same
single method; nothing downstream changes.

Geometry is in **x-height units** (the writer's lowercase x-height is 1.0, baseline 0,
y up, x from the glyph origin), so every source speaks the same scale and the renderer
alone maps it to points.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import numpy as np

from scripts.synth_written.hw import fonts, symbols

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from scripts.synth_written.hw.persona import WriterPersona

# the 15 most frequent characters of exam answers; the secondary font draws ~20% of them
COMMON_CHARS = "etaoinshrdlu120"
SECONDARY_RATE = 0.2
# A numeral is the one character a marker cannot guess from context, and a second face draws
# it at another height and weight (a half-height 0 beside a full-height 6 reads as "o").
# Digits always come from the primary face; per-glyph jitter still keeps repeats different.
NEVER_SWAPPED = frozenset("0123456789")


class UnsupportedCharacterError(ValueError):
    """The source has no glyph and no primitive for one or more characters."""


@dataclass(frozen=True)
class GlyphInk:
    """One character's ink.

    ``outlines`` are closed polygons to be filled (non-zero winding); ``strokes`` are open
    centre-lines drawn with a pen of width ``stroke_w``. A blank glyph (a space) has neither.
    ``origin`` labels where the ink came from (a font family, ``"primitive"``, a model name).
    """

    char: str
    advance: float
    outlines: tuple[np.ndarray, ...] = ()
    strokes: tuple[np.ndarray, ...] = ()
    stroke_w: float = 0.12
    origin: str = ""

    @property
    def is_blank(self) -> bool:
        return not self.outlines and not self.strokes


@runtime_checkable
class StrokeSource(Protocol):
    """Anything that can turn a line of text into per-character ink geometry."""

    def line_ink(
        self, text: str, persona: WriterPersona, rng: np.random.Generator
    ) -> Sequence[GlyphInk]:
        """Return exactly one :class:`GlyphInk` per character of ``text``, in order.

        Draw all randomness from ``rng`` so the result is reproducible from its seed.
        Raise :class:`UnsupportedCharacterError` for characters it cannot draw.
        """
        ...


class FontStrokeSource:
    """Default source: OFL handwriting fonts, with Bezier primitives for symbols."""

    def __init__(
        self,
        *,
        lock_path: Path | None = None,
        cache: Path | None = None,
        secondary_rate: float = SECONDARY_RATE,
    ) -> None:
        self._lock_path = lock_path
        self._cache = cache
        self._secondary_rate = secondary_rate
        self._glyphs: dict[tuple[str, str], GlyphInk] = {}
        self._aligned: dict[tuple[str, str, str], GlyphInk] = {}

    def _font(self, family: str) -> fonts.HandFont:
        return fonts.load_font(family, lock_path=self._lock_path, cache=self._cache)

    def _font_glyph(self, font: fonts.HandFont, ch: str) -> GlyphInk:
        key = (font.family, ch)
        hit = self._glyphs.get(key)
        if hit is None:
            raw = font.glyph(ch)
            inv = 1.0 / font.x_height_em
            hit = GlyphInk(
                ch,
                raw.advance_em * inv,
                outlines=tuple(c * inv for c in raw.contours),
                stroke_w=font.stroke_w_em * inv,
                origin=font.family,
            )
            self._glyphs[key] = hit
        return hit

    def _secondary_glyph(
        self, primary: fonts.HandFont, secondary: fonts.HandFont, ch: str
    ) -> GlyphInk:
        """A secondary-font glyph re-seated in the primary font's advance.

        Fonts differ in side bearings, so drawing a few letters from a second font at its own
        advance leaves holes and collisions. Centre the ink on the primary glyph's ink and
        keep the primary advance (widened only if the secondary ink would not fit).
        """
        key = (primary.family, secondary.family, ch)
        hit = self._aligned.get(key)
        if hit is None:
            glyph = self._font_glyph(secondary, ch)
            ref = self._font_glyph(primary, ch)
            gx = np.concatenate([c[:, 0] for c in glyph.outlines])
            rx = np.concatenate([c[:, 0] for c in ref.outlines])
            shift = (float(rx.min() + rx.max()) - float(gx.min() + gx.max())) / 2.0
            width = float(gx.max() - gx.min())
            hit = replace(
                glyph,
                advance=max(ref.advance, width + 0.12),
                outlines=tuple(c + np.array([shift, 0.0]) for c in glyph.outlines),
            )
            self._aligned[key] = hit
        return hit

    def line_ink(
        self, text: str, persona: WriterPersona, rng: np.random.Generator
    ) -> list[GlyphInk]:
        text = symbols.normalise_text(text)
        primary = self._font(persona.primary_font)
        secondary = self._font(persona.secondary_font)
        space = (
            primary.glyph(" ").advance_em / primary.x_height_em if primary.has_glyph(" ") else 0.6
        )
        out: list[GlyphInk] = []
        missing: list[str] = []
        for ch in text:
            # one draw per character, used or not, so the stream never depends on the font
            use_secondary = bool(rng.random() < self._secondary_rate)
            if ch == " ":
                out.append(GlyphInk(" ", space))
                continue
            has_primary = primary.has_glyph(ch)
            if symbols.use_primitive(ch, has_primary):
                advance, strokes = symbols.draw_primitive(ch, rng, persona.neatness_sigma)
                out.append(
                    GlyphInk(
                        ch,
                        advance,
                        strokes=strokes,
                        stroke_w=primary.stroke_w_em / primary.x_height_em,
                        origin="primitive",
                    )
                )
            else:
                order = (
                    [secondary, primary]
                    if use_secondary and ch in COMMON_CHARS and ch not in NEVER_SWAPPED
                    else [primary, secondary]
                )
                font = next((f for f in order if f.has_glyph(ch)), None)
                if font is None:
                    missing.append(ch)
                elif font is secondary and has_primary:
                    out.append(self._secondary_glyph(primary, secondary, ch))
                else:
                    out.append(self._font_glyph(font, ch))
        if missing:
            shown = ", ".join(f"{c!r} (U+{ord(c):04X})" for c in dict.fromkeys(missing))
            raise UnsupportedCharacterError(
                f"no glyph or primitive for {shown} in {persona.primary_font!r}"
            )
        return out
