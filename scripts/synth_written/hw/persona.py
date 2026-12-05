"""Writer personas: a font pair plus the handwriting traits that vary per student."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal, get_args

import numpy as np

from scripts.synth_written.hw import fonts

Pen = Literal["blue", "black", "pencil"]
PENS: tuple[str, ...] = get_args(Pen)
PEN_BLUE: Pen = "blue"
PEN_BLACK: Pen = "black"
PEN_PENCIL: Pen = "pencil"

SLANT_RANGE = (-6.0, 14.0)
# 2.5 mm is 14.8 px at the 150 dpi scan. At 2.0 mm the x-height is 11.8 px, digits in faces
# whose figures sit at x-height are barely taller, and "5880" reads "5850".
X_HEIGHT_MM_RANGE = (2.5, 3.2)
LETTER_SPACING_RANGE = (0.95, 1.3)
PRESSURE_RANGE = (0.5, 1.0)
# Faces whose strokes are thinner than about 0.1 x-heights (1.4 px at the floor above and
# 150 dpi). Shadows Into Light draws 0.07-0.09: after the phone blur and JPEG its 0 and o
# become pale ghost loops, so "690 x 10" reads "69 x 1". The font stays in the lock; no
# persona uses it.
HAIRLINE_FONTS = frozenset({"Shadows Into Light"})


@dataclass(frozen=True)
class WriterPersona:
    """One writer. ``neatness_sigma`` scales every random jitter (1.0 = typical)."""

    name: str
    primary_font: str
    secondary_font: str
    slant_deg: float
    x_height_mm: float
    letter_spacing: float
    neatness_sigma: float
    pen: Pen
    pressure: float

    def __post_init__(self) -> None:
        """Reject a persona outside the documented ranges."""
        _check("slant_deg", self.slant_deg, SLANT_RANGE)
        _check("x_height_mm", self.x_height_mm, X_HEIGHT_MM_RANGE)
        _check("letter_spacing", self.letter_spacing, LETTER_SPACING_RANGE)
        _check("pressure", self.pressure, PRESSURE_RANGE)
        if self.neatness_sigma <= 0:
            raise ValueError("neatness_sigma must be positive")
        if self.pen not in PENS:
            raise ValueError(f"pen must be one of {PENS}, got {self.pen!r}")
        if self.primary_font == self.secondary_font:
            raise ValueError("primary_font and secondary_font must differ")


def _check(field: str, value: float, bounds: tuple[float, float]) -> None:
    if not bounds[0] <= value <= bounds[1]:
        raise ValueError(f"{field} {value} outside {bounds}")


def _rng(name: str, seed: int) -> np.random.Generator:
    digest = hashlib.sha256(f"persona:{name}:{seed}".encode()).digest()
    return np.random.Generator(np.random.PCG64(int.from_bytes(digest[:8], "big")))


def make_persona(name: str, seed: int, *, pen: Pen | None = None) -> WriterPersona:
    """A deterministic persona for ``(name, seed)``; ``pen`` overrides the drawn pen."""
    rng = _rng(name, seed)
    fams = [f for f in fonts.families() if f not in HAIRLINE_FONTS]
    first, second = rng.choice(len(fams), size=2, replace=False)
    drawn = PENS[int(rng.choice(3, p=[0.5, 0.4, 0.1]))]
    return WriterPersona(
        name=name,
        primary_font=fams[int(first)],
        secondary_font=fams[int(second)],
        slant_deg=round(float(rng.uniform(*SLANT_RANGE)), 2),
        x_height_mm=round(float(rng.uniform(*X_HEIGHT_MM_RANGE)), 2),
        letter_spacing=round(float(rng.uniform(*LETTER_SPACING_RANGE)), 3),
        neatness_sigma=round(float(rng.uniform(0.55, 1.5)), 3),
        pen=pen or drawn,  # type: ignore[arg-type]
        pressure=round(float(rng.uniform(*PRESSURE_RANGE)), 3),
    )


def make_personas(seed: int, count: int = 12) -> tuple[WriterPersona, ...]:
    """``count`` distinct personas. Pens are dealt 50% blue, 40% black, the rest pencil."""
    order = _rng("pens", seed).permutation(count)
    blue = round(count * 0.5)
    black = round(count * 0.4)
    shares: tuple[tuple[Pen, int], ...] = (
        (PEN_BLUE, blue),
        (PEN_BLACK, black),
        (PEN_PENCIL, count - blue - black),
    )
    pens: list[Pen] = [pen for pen, n in shares for _ in range(n)]
    return tuple(
        make_persona(f"writer-{i + 1:02d}", seed, pen=pens[int(order[i])]) for i in range(count)
    )
