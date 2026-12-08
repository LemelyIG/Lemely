"""Chemical formulas, equations and state symbols for the synthetic-written truth engine.

Pure (no I/O). A rubric point with ``chem`` set compares its ``evidence_any`` and
``contradicts_any`` lines through :func:`matches` instead of as plain text, and nothing else
about the point changes. Cambridge splits an equation's marks into correct formulae, balancing and
state symbols, so a spec says which of those it checks.

Writing rules, which are also what the rubric checker holds an authored form to:

* subscripts are digits (``H₂O`` is ``H2O``); spaces inside a formula are dropped; case is kept
  (``Co`` is not ``CO``, ``co2`` is no formula);
* a charge is a superscript (``Fe³⁺``) or follows ``^`` (``Fe^3+``, ``Cl^-``, ``SO4^2-``), so a
  plain ``+`` is always the separator between species. A charge written without either
  (``SO42-``) is ambiguous: it never matches, and the checker refuses an authored form like it;
* an equation is ``left ARROW right``: ``->`` and ``-->`` are ``→``, ``<=>`` is ``⇌``, and ``=``
  is an arrow only when the spec lists it; a species has an optional coefficient (an integer,
  ``½`` or ``a/b``) and an optional state ``(s)``, ``(l)``, ``(g)`` or ``(aq)`` in any case.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ARROWS = ("→", "⇌", "=")
"""The arrows a spec may list; ``->``/``-->`` read as ``→`` and ``<=>`` as ``⇌``."""
_SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_SUPERSCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_SUPERSCRIPT_CHARGE = re.compile(r"([⁰¹²³⁴⁵⁶⁷⁸⁹]*)([⁺⁻])")
_SIGNS = r"[+\-\N{MINUS SIGN}\N{EN DASH}]"
_CARET_CHARGE = re.compile(r"\^\s*\(?\s*(\d*)\s*(" + _SIGNS + r")\s*\)?")
_CHARGE = "\ue000"
"""Marks a charge once found, so its ``+``/``-`` is never read as a separator or an arrow."""
_PROTECTED = re.compile(_CHARGE + r"(\d*)([pm])")
_ARROW = re.compile(r"<=>|⇌|⟶|-->|->|→|=")
_COEFFICIENT = re.compile(r"^(?:(?P<frac>\d+/\d+)|(?P<int>\d+)|(?P<half>[½¼¾⅓⅔]))?\s*(?P<rest>.+)$")
_HALVES = {"½": Fraction(1, 2), "¼": Fraction(1, 4), "¾": Fraction(3, 4)}
_HALVES |= {"⅓": Fraction(1, 3), "⅔": Fraction(2, 3)}
_STATE = re.compile(r"\(\s*(s|l|g|aq)\s*\)\s*$", re.IGNORECASE)
_FORMULA = re.compile(r"(?:[A-Z][a-z]?|[()\[\]]|\d+|·)+(?:" + _CHARGE + r"\d*[pm])?")
_AMBIGUOUS_CHARGE = re.compile(r"[A-Za-z0-9)\]][0-9]*" + _SIGNS + "$")


class ChemSpec(BaseModel):
    """How one point's evidence lines are compared as chemistry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    form: Literal["formula", "equation"]
    coefficients: Literal["exact", "multiples", "ignore"] = "exact"
    """Equation only: ``exact`` coefficients, a common multiple of them, or not compared."""
    state_symbols: Literal["ignore", "required"] = "ignore"
    """Equation only: with ``required`` every species' state symbol must equal the authored one."""
    arrows: list[Literal["→", "⇌", "="]] = Field(default_factory=lambda: ["→"])
    """Equation only: the arrows a written equation may use (``->`` counts as ``→``)."""

    @model_validator(mode="after")
    def _shape(self) -> ChemSpec:
        if self.form == "formula" and (
            self.coefficients != "exact" or self.state_symbols != "ignore" or self.arrows != ["→"]
        ):
            raise ValueError("coefficients, state_symbols and arrows apply to an equation only")
        if not self.arrows:
            raise ValueError("an equation needs at least one arrow")
        return self


@dataclass(frozen=True)
class Species:
    coefficient: Fraction
    state: str | None


@dataclass(frozen=True)
class Equation:
    arrow: str
    left: dict[str, Species]
    right: dict[str, Species]


def _protect(text: str) -> str:
    """Subscripts as digits, and every charge as one private token."""
    text = text.translate(_SUBSCRIPTS)

    def superscript(match: re.Match[str]) -> str:
        sign = "p" if match[2] == "⁺" else "m"
        return f"{_CHARGE}{match[1].translate(_SUPERSCRIPT_DIGITS)}{sign}"

    def caret(match: re.Match[str]) -> str:
        return f"{_CHARGE}{match[1]}{'p' if match[2] == '+' else 'm'}"

    return _CARET_CHARGE.sub(caret, _SUPERSCRIPT_CHARGE.sub(superscript, text))


def _unprotect(text: str) -> str:
    return _PROTECTED.sub(lambda m: f"^{m[1]}{'+' if m[2] == 'p' else '-'}", text)


def formula_problem(text: str) -> str | None:
    """Why ``text`` is no formula, or None when it is one."""
    return _formula_problem(_protect(text))


def _formula_problem(protected: str) -> str | None:
    squeezed = "".join(protected.split())
    if not squeezed:
        return "empty formula"
    if _FORMULA.fullmatch(squeezed) is None or not re.search(r"[A-Z]", squeezed):
        if _AMBIGUOUS_CHARGE.search(squeezed):
            return (
                f"ambiguous charge in {_unprotect(squeezed)!r}: write it as a superscript or "
                "after ^ (SO4^2-)"
            )
        return f"{_unprotect(squeezed)!r} is not a chemical formula"
    if squeezed[0] in ")]" or squeezed[0].isdigit() or squeezed[0] == "·":
        return f"{_unprotect(squeezed)!r} is not a chemical formula"
    depth: list[str] = []
    for char in re.sub(_CHARGE + r"\d*[pm]", "", squeezed):
        if char in "([":
            depth.append(char)
        elif char in ")]":
            opener = depth.pop() if depth else None
            if opener != ("(" if char == ")" else "["):
                return f"unbalanced brackets in {_unprotect(squeezed)!r}"
    return f"unbalanced brackets in {_unprotect(squeezed)!r}" if depth else None


def formula_key(text: str) -> str | None:
    """The canonical spelling of a formula, or None when it is not one.

    ``H₂O`` and ``H2O`` are ``H2O``; ``Fe³⁺`` and ``Fe^3+`` are ``Fe^3+``; case is kept.
    """
    protected = _protect(text)
    if _formula_problem(protected) is not None:
        return None
    return _unprotect("".join(protected.split()))


def _species(text: str) -> tuple[str, Species] | None:
    match = _COEFFICIENT.match(text.strip())
    if match is None:
        return None
    if match["frac"] is not None:
        top, bottom = (int(part) for part in match["frac"].split("/"))
        if bottom == 0 or top == 0:
            return None
        coefficient = Fraction(top, bottom)
    elif match["int"] is not None:
        coefficient = Fraction(int(match["int"]))
        if coefficient == 0:
            return None
    elif match["half"] is not None:
        coefficient = _HALVES[match["half"]]
    else:
        coefficient = Fraction(1)
    rest = match["rest"].strip()
    state_match = _STATE.search(rest)
    state = None
    if state_match is not None:
        state = state_match[1].lower()
        rest = rest[: state_match.start()]
    key = None if _formula_problem(rest) else _unprotect("".join(rest.split()))
    return None if key is None else (key, Species(coefficient, state))


def _side(text: str) -> dict[str, Species] | None:
    found: dict[str, Species] = {}
    for part in text.split("+"):
        read = _species(part)
        if read is None:
            return None
        key, species = read
        if key in found:
            before = found[key]
            if before.state != species.state:
                return None
            species = Species(before.coefficient + species.coefficient, species.state)
        found[key] = species
    return found


def parse_equation(text: str) -> Equation | None:
    """``left ARROW right`` as species by formula, or None when the line is not an equation."""
    protected = _protect(text)
    arrows = list(_ARROW.finditer(protected))
    if len(arrows) != 1:
        return None
    arrow = arrows[0]
    name = {"->": "→", "-->": "→", "⟶": "→", "<=>": "⇌"}.get(arrow[0], arrow[0])
    left, right = _side(protected[: arrow.start()]), _side(protected[arrow.end() :])
    if left is None or right is None:
        return None
    return Equation(name, left, right)


def _same_coefficients(written: Equation, authored: Equation, mode: str) -> bool:
    if mode == "ignore":
        return True
    pairs = [
        (written.left[name].coefficient, authored.left[name].coefficient) for name in authored.left
    ] + [
        (written.right[name].coefficient, authored.right[name].coefficient)
        for name in authored.right
    ]
    if mode == "exact":
        return all(a == b for a, b in pairs)
    return len({a / b for a, b in pairs}) == 1  # one common ratio (b is never zero)


def _same_equation(written: Equation, authored: Equation, spec: ChemSpec) -> bool:
    if written.arrow not in spec.arrows:
        return False
    if written.left.keys() != authored.left.keys() or written.right.keys() != authored.right.keys():
        return False
    if not _same_coefficients(written, authored, spec.coefficients):
        return False
    if spec.state_symbols == "ignore":
        return True
    return all(
        written_side[name].state == authored_side[name].state
        for written_side, authored_side in (
            (written.left, authored.left),
            (written.right, authored.right),
        )
        for name in authored_side
    )


def matches(written: str, authored: str, spec: ChemSpec) -> bool:
    """Whether the written line is the authored formula or equation under ``spec``.

    A line that does not parse never matches, and neither does one whose authored form does not.
    """
    if spec.form == "formula":
        left, right = formula_key(written), formula_key(authored)
        return left is not None and left == right
    first, second = parse_equation(written), parse_equation(authored)
    return first is not None and second is not None and _same_equation(first, second, spec)


def evidence_problem(authored: str, spec: ChemSpec) -> str | None:
    """Why an authored evidence form is unusable under ``spec``, or None when it is fine."""
    if spec.form == "formula":
        return formula_problem(authored)
    protected = _protect(authored)
    arrows = list(_ARROW.finditer(protected))
    if len(arrows) != 1:
        return f"{authored!r} needs exactly one arrow ({', '.join(ARROWS)}, ->, <=>)"
    for side in (protected[: arrows[0].start()], protected[arrows[0].end() :]):
        for part in side.split("+"):
            read = _COEFFICIENT.match(part.strip())
            rest = "" if read is None else _STATE.sub("", read["rest"].strip())
            if (why := _formula_problem(rest)) is not None:
                return why
    equation = parse_equation(authored)
    if equation is None:
        return f"{authored!r} is not a chemical equation"
    if equation.arrow not in spec.arrows:
        return f"{authored!r} uses the arrow {equation.arrow!r}, which the spec does not list"
    if spec.state_symbols == "required" and any(
        species.state is None
        for side in (equation.left, equation.right)
        for species in side.values()
    ):
        return f"{authored!r} needs a state symbol on every species"
    return None
