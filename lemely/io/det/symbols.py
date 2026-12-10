"""Adobe SymbolEncoding glyph recovery, shared by the det parsers.

CAIE PDFs embed a "Symbol" subset font for Greek letters and a handful of
maths operators. Both det parsers hit it — the mark-scheme table extractor
(:mod:`lemely.io.det.tables`) and the question-paper stem extractor
(:mod:`lemely.io.det.question_papers`) — so the table and the conversion
live here rather than being duplicated or imported sideways.
"""

from __future__ import annotations

import re

# CAIE PDFs embed a "Symbol" subset font for Greek letters and a handful of
# math operators. pdfplumber/PyPDF surface each glyph as whatever codepoint
# the PDF's (missing or trivial) ToUnicode CMap gives it — for these fonts
# that is consistently 0xF000 + <SymbolEncoding byte>, landing squarely in
# the Unicode Private Use Area (verified against every PUA codepoint found
# across a 30-file 0625 corpus scan: every one decoded cleanly to
# `0xF0xx`). ``SYMBOL_FONT_MAP`` is keyed by that low byte, using Adobe's
# own SymbolEncoding vector (PostScript LRM Appendix E) — a stable, publicly
# documented 40-year-old table, not a guess.
#
# Deliberately partial. A handful of low-range codes look like they should
# be ASCII punctuation but are officially something else in SymbolEncoding
# (0x22 "universal" ∀, 0x24 "existential" ∃, 0x27 "suchthat" ∋, 0x40
# "congruent" ≅) — those are left OUT rather than guessed, and the large
# 0xE0–0xFF range of glyph-assembly pieces (parenthesis/bracket/brace/
# integral fragments used to draw multi-line delimiters around a stacked
# fraction) has no single-character Unicode equivalent at all and is also
# left out. Any PUA codepoint not in this table is, by construction,
# something this module is not confident about — see ``desymbolize``.
SYMBOL_FONT_MAP: dict[int, str] = {
    # Greek uppercase
    0x41: "Α",
    0x42: "Β",
    0x43: "Χ",
    0x44: "Δ",
    0x45: "Ε",
    0x46: "Φ",
    0x47: "Γ",
    0x48: "Η",
    0x49: "Ι",
    0x4B: "Κ",
    0x4C: "Λ",
    0x4D: "Μ",
    0x4E: "Ν",
    0x4F: "Ο",
    0x50: "Π",
    0x51: "Θ",
    0x52: "Ρ",
    0x53: "Σ",
    0x54: "Τ",
    0x55: "Υ",
    0x57: "Ω",
    0x58: "Ξ",
    0x59: "Ψ",
    0x5A: "Ζ",
    # Greek lowercase
    0x61: "α",
    0x62: "β",
    0x63: "χ",
    0x64: "δ",
    0x65: "ε",
    0x66: "φ",
    0x67: "γ",
    0x68: "η",
    0x69: "ι",
    0x6B: "κ",
    0x6C: "λ",
    0x6D: "μ",
    0x6E: "ν",
    0x6F: "ο",
    0x70: "π",
    0x71: "θ",
    0x72: "ρ",
    0x73: "σ",
    0x74: "τ",
    0x75: "υ",
    0x77: "ω",
    0x78: "ξ",
    0x79: "ψ",
    0x7A: "ζ",
    # ASCII-identical punctuation/digits (SymbolEncoding, verified positions only)
    0x20: " ",
    0x21: "!",
    0x23: "#",
    0x25: "%",
    0x26: "&",
    0x28: "(",
    0x29: ")",
    0x2B: "+",
    0x2C: ",",
    0x2D: "-",
    0x2E: ".",
    0x2F: "/",
    0x30: "0",
    0x31: "1",
    0x32: "2",
    0x33: "3",
    0x34: "4",
    0x35: "5",
    0x36: "6",
    0x37: "7",
    0x38: "8",
    0x39: "9",
    0x3A: ":",
    0x3B: ";",
    0x3C: "<",
    0x3D: "=",
    0x3E: ">",
    0x3F: "?",
    # Well-known math/arrow operators (SymbolEncoding upper range)
    0xA3: "≤",
    0xA5: "∞",
    0xAB: "↔",
    0xAC: "←",
    0xAD: "↑",
    0xAE: "→",
    0xAF: "↓",
    0xB0: "°",
    0xB1: "±",
    0xB3: "≥",
    0xB4: "×",
    0xB5: "∝",
    0xB6: "∂",
    0xB7: "•",
    0xB8: "÷",
    0xB9: "≠",
    0xBA: "≡",
    0xBB: "≈",
    0xBC: "…",
    # Delimiters. SymbolEncoding names these bracketleft/bracketright/
    # braceleft/braceright/bar at exactly their ASCII positions, so the
    # mapping is an identity, not a guess. Added after a corpus scan found
    # 0xF07B/0xF07D (brace pairs, used around grouped marking points) as the
    # only unmappable glyphs left in the whole 0625 mark-point corpus.
    0x5B: "[",
    0x5D: "]",
    0x7B: "{",
    0x7C: "|",
    0x7D: "}",
}


def desymbolize(text: str) -> tuple[str, bool]:
    """String-level Symbol-glyph substitution (no char position data needed).

    Used by :mod:`lemely.io.det.tables` on every extracted mark-scheme cell,
    and by :mod:`lemely.io.det.question_papers` as the fallback when no
    ``page.chars`` fall in a line's band and as the base case inside its
    per-character line reconstruction. Returns ``(converted_text,
    had_unmapped_glyph)`` — a raw, unmapped PUA glyph is dropped from the
    text entirely (never emitted) and flagged so the caller excludes the
    leaf, per the module docstring.
    """
    out: list[str] = []
    unmapped = False
    for ch in text:
        cp = ord(ch)
        if 0xE000 <= cp <= 0xF8FF:
            mapped = SYMBOL_FONT_MAP.get(cp - 0xF000) if 0xF000 <= cp <= 0xF0FF else None
            if mapped is not None:
                out.append(mapped)
            else:
                unmapped = True
        else:
            out.append(ch)
    return "".join(out), unmapped


# --- Font-aware glyph recovery (0610 / 5070 mark schemes) ------------------------------------
#
# `desymbolize` above reads every 0xF0xx glyph as the Symbol font, which is right for the
# Greek letters and operators CAIE prints in Symbol but wrong for the tick and cross glyphs
# the biology and chemistry schemes print in Wingdings / Wingdings 2: Wingdings 2 0xF050 is a
# tick and would come out as the Greek capital pi, and Wingdings 0xF0FC (also a tick) is not in
# the Symbol table at all, so it vanished. The font-aware path below reads the glyph's own
# font. It is used only for the subjects whose profile asks for it.

#: What the font-aware path leaves in the text for a private-use glyph it cannot map. Never
#: dropped silently: a caller refuses the leaf instead of scoring text with a hole in it.
UNMAPPED_GLYPH = "\ufffd"
TICK = "\u2713"
CROSS = "\u2717"

# Wingdings 2 and Wingdings, keyed by the low byte of the 0xF0xx codepoint (and, for a font with
# a simple encoding, by the character code itself). Only glyphs the schemes print are listed; the
# rest stay unmapped (and so refused) rather than guessed.
_WINGDINGS2_MAP: dict[int, str] = {0x20: " ", 0x50: TICK, 0x4F: CROSS, 0x53: CROSS}
# Wingdings 0xE0 is the reaction arrow in 5070_s20_ms_21 ("MnCO3 -> MnO + CO2") and
# 0610_w20_ms_43 ("protein -> amino acids").
_WINGDINGS_MAP: dict[int, str] = {0x20: " ", 0xFC: TICK, 0xFB: CROSS, 0xE0: "\u2192"}
# Symbol 0xF8F7 sits where a division sign belongs in 0610_w19_ms_41 p8 ("575 / 320 = 1.797").
# RISK: in Adobe's Symbol private-use mapping 0xF8F7 is "parenrightex", a piece of a tall bracket,
# and this mapping is applied to every Symbol font. It occurs twice in the corpus, both times as
# that division sign; a future scheme that draws a tall bracket in Symbol would read as a made-up
# division sign. The glyph carries no context here that could tell the two apart.
_SYMBOL_EXTRA: dict[int, str] = {0xF8F7: "\u00f7"}
_ZAPF_DINGBATS_MAP: dict[int, str] = {0x20: " ", 0x33: TICK, 0x34: TICK, 0x37: CROSS, 0x38: CROSS}


# pdfminer prints a glyph whose font has no Unicode mapping as "(cid:N)", N being the glyph id.
# Each entry below was read off the rendered page (the glyph is the tick or dots the scheme
# shows there); every other "(cid:N)" stays unmapped.
# RISK: a glyph id is only meaningful for the font build it was read from. The corpus has exactly
# these three ids (Wingdings 57 x27, Wingdings 2 51 x17, Arial 171 x5) and no others; a future
# font build where id 57 or 51 is another glyph would silently read as a tick. Re-check this
# table whenever a new session's schemes are ingested (a "(cid:N)" with another N is unmapped).
_CID_GLYPH = re.compile(r"\(cid:(\d+)\)")
_WINGDINGS_CIDS: dict[int, str] = {57: TICK}  # 0610_s19_ms_33 p6, a tick beside "blood"
_WINGDINGS2_CIDS: dict[int, str] = {51: TICK}  # 0610_m19_ms_32 p11, ticks in the process grid
_ARIAL_CIDS: dict[int, str] = {171: "…"}  # 5070_w19_ms_42 p6, the dots of "titre……22.6 cm3"


def _font_key(fontname: str) -> str:
    """The font's name without its subset prefix, case, spaces, dashes and commas.

    "ABCDEF+Wingdings-2" and "Wingdings 2" are the same key, "wingdings2".
    """
    return fontname.split("+")[-1].lower().replace(" ", "").replace("-", "").replace(",", "")


def _is_dingbat_font(fontname: str) -> bool:
    key = _font_key(fontname)
    return "wingdings" in key or "dingbats" in key


def _glyph_table(fontname: str) -> dict[int, str] | None:
    """The low-byte map for the font a glyph is printed in, or None for an unknown font."""
    name = _font_key(fontname)
    if "symbol" in name:
        return SYMBOL_FONT_MAP
    if "wingdings2" in name:
        return _WINGDINGS2_MAP
    if "wingdings" in name and "3" not in name:
        return _WINGDINGS_MAP
    if "dingbats" in name:
        return _ZAPF_DINGBATS_MAP
    return None


def desymbolize_char(ch: str, fontname: str) -> str:
    """One character, with a private-use glyph read as the font it is printed in.

    A character outside the private-use area comes back unchanged, except in a dingbat font
    (Wingdings, Wingdings 2, ZapfDingbats): there every character below U+0100 is a glyph code
    of a font with a simple encoding (a tick arrives as "ü" or "P"), so it is looked up in the
    font's table and marked :data:`UNMAPPED_GLYPH` when the table does not list it. A private-use
    glyph from an unknown font, or one its font's table does not list, comes back as
    :data:`UNMAPPED_GLYPH` too.
    """
    cid = _CID_GLYPH.fullmatch(ch)
    if cid is not None:
        name = _font_key(fontname)
        cids = (
            _WINGDINGS2_CIDS
            if "wingdings2" in name
            else _WINGDINGS_CIDS
            if "wingdings" in name
            else _ARIAL_CIDS
            if name.startswith("arial")
            else {}
        )
        return cids.get(int(cid.group(1)), UNMAPPED_GLYPH)
    cp = ord(ch[0]) if ch else 0
    if len(ch) == 1 and cp < 0x100 and not ch.isspace() and _is_dingbat_font(fontname):
        table = _glyph_table(fontname)
        return UNMAPPED_GLYPH if table is None else table.get(cp, UNMAPPED_GLYPH)
    if not 0xE000 <= cp <= 0xF8FF:
        return ch
    table = _glyph_table(fontname)
    if table is SYMBOL_FONT_MAP and cp in _SYMBOL_EXTRA:
        return _SYMBOL_EXTRA[cp]
    if table is None or not 0xF000 <= cp <= 0xF0FF:
        return UNMAPPED_GLYPH
    return table.get(cp - 0xF000, UNMAPPED_GLYPH)


def contains_unmapped_glyph(text: str) -> bool:
    """True when ``text`` holds a glyph the font-aware path could not read."""
    return UNMAPPED_GLYPH in text
