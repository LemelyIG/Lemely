"""Structural science units for the synthetic-written truth engine (pure, no I/O).

Writer models write a unit in forms nobody listed: ``mol dm⁻³``, ``mol/dm3`` and ``mol dm^-3``
are one unit. :func:`unit_key` reads a unit as its sorted ``(symbol, exponent)`` factors, so
two spellings compare by what they mean. It never converts between units (``g/cm³`` is not
``kg/m³``) and it keeps symbols case-sensitive: the engine decides how far a case error is
forgiven. A text that does not parse gives ``None``, and the caller falls back to comparing
the strings.

Reads:

* a product written with a space, ``·``, ``.`` or ``*``, or by adjacency (``kg°C``);
* one division, ``/`` or the word ``per``, after which every factor is in the denominator
  (``J/kg°C`` is ``J/(kg °C)``); a parenthesised group after the ``/`` is the same;
* exponents as superscripts (``³``, ``⁻¹``), ``^3``, ``^-1``, ``^(-1)``, a trailing digit
  (``cm3``) or a trailing signed digit (``m s-1``);
* ``°C``, ``oC``, ``º C`` and ``℃`` as ``°C``.
"""

from __future__ import annotations

import re
import unicodedata

type UnitKey = tuple[tuple[str, int], ...]

_MINUS = r"[-\N{MINUS SIGN}\N{EN DASH}]"
_DEGREE_C = re.compile(r"(?:[°º˚]\s?|(?<![A-Za-z])o)C(?![A-Za-z])")
_TOKEN = re.compile(
    r"\s*(?:"
    r"(?P<open>\()|(?P<close>\))|(?P<div>/)|(?P<dot>[·⋅*.])"
    r"|(?P<sym>°C|[A-Za-zµμΩ%]+)"
    rf"(?P<exp>\^\s*\(?\s*{_MINUS}?\d+\s*\)?|{_MINUS}?\d+)?"
    r")"
)
_MAX_LENGTH = 80


def _exponent(text: str) -> int:
    digits = re.sub(r"[\s^()]", "", text)
    return int(digits.replace("\N{MINUS SIGN}", "-").replace("\N{EN DASH}", "-"))


def _tokens(text: str) -> list[tuple[str, str, int]] | None:
    """``(kind, symbol, exponent)`` tokens, or None when something in the text is not a unit."""
    found: list[tuple[str, str, int]] = []
    at = 0
    while at < len(text):
        match = _TOKEN.match(text, at)
        if match is None or match.end() == at:
            return None if text[at:].strip() else found
        at = match.end()
        if match["sym"] is not None:
            symbol = match["sym"]
            exponent = _exponent(match["exp"]) if match["exp"] else 1
            if symbol == "per" and match["exp"] is None:
                found.append(("div", "", 0))
            else:
                found.append(("sym", symbol, exponent))
        else:
            kind = next(name for name in ("open", "close", "div", "dot") if match[name])
            found.append((kind, "", 0))
    return found


def _read(
    tokens: list[tuple[str, str, int]], at: int, *, inside: bool
) -> tuple[dict[str, int], int] | None:
    """Sum the exponents of one parenthesis level starting at ``at``; the index after it."""
    factors: dict[str, int] = {}
    sign = 1
    divided = False
    below = 0  # factors read after the division sign
    while at < len(tokens):
        kind, symbol, exponent = tokens[at]
        at += 1
        if kind == "sym":
            factors[symbol] = factors.get(symbol, 0) + sign * exponent
            below += divided
        elif kind == "div":
            if divided:
                return None
            divided, sign = True, -1
        elif kind == "open":
            inner = _read(tokens, at, inside=True)
            if inner is None:
                return None
            group, at = inner
            for name, power in group.items():
                factors[name] = factors.get(name, 0) + sign * power
            below += divided
        elif kind == "close":
            return (factors, at) if inside and not (divided and below == 0) else None
    return None if inside or (divided and below == 0) else (factors, at)


def unit_key(text: str) -> UnitKey | None:
    """The unit as sorted ``(symbol, exponent)`` factors, or None when it does not parse."""
    if not text or len(text) > _MAX_LENGTH:
        return None
    text = unicodedata.normalize("NFKC", _DEGREE_C.sub("°C", text))
    tokens = _tokens(text)
    if not tokens:
        return None
    read = _read(tokens, 0, inside=False)
    if read is None:
        return None
    factors = {symbol: power for symbol, power in read[0].items() if power != 0}
    return tuple(sorted(factors.items())) if factors else None
