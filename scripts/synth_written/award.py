"""Deterministic award engine: truth marks from a rubric and the rendered response.

Every expected mark in the synthetic written set comes from :func:`evaluate`.
It is pure (no I/O, no randomness, no model calls) and reads only what the
renderer draws: the response spec's blocks and strikes. Mark claims carried in
the spec as metadata (``awards``, ``dropped``) are never read.

Matching rules (plan §3.2):

* Evidence (``evidence_any``, ``contradicts_any``, ``wrong_work_any``) matches a
  whole written line after whitespace is collapsed. It is case-sensitive and
  never a substring match, so ``no more energy`` does not earn ``more energy``
  and ``F = ma + 1`` does not earn ``F = ma``. The renderer must put each
  evidence form on its own line. ``{name}`` in evidence is filled from the
  rubric ``inputs`` (or, on the follow-through branch, from the earlier leaf's
  written value).
* Final answers are the counted, non-blank lines of ``answer``/``unit_line``
  blocks. Values parse exactly (decimals, space-grouped thousands, ``a/b``, mixed
  numbers such as ``36 2/3`` and standard form, ``2.04 x 10^8`` or ``2.04e+8``, as
  rationals); units are compared against ``unit`` and ``unit_aliases``, falling back to the
  block's ``printed_unit``, forgiving a case error in the symbols (the 0625 schemes: "Accept units
  with incorrect use of upper-case and lower-case symbols, e.g. pA for Pa"), but not one that
  changes an SI prefix (``MW`` for ``mW``, ``Mm`` for ``mm``: another unit). A right value with
  no unit on the answer line (and no printed unit) takes the unit of the last working line
  whose final ``= value unit`` segment states that same value (``= 11.5 m/s`` or
  ``v = d / t = 11.5 m/s`` in the working, ``11.5`` as the answer; the 0625/42 scheme credits a
  unit "shown correctly in the candidate's working"); a unit written on the answer line, right
  or wrong, is never replaced by the working's. A negative may start with a hyphen, minus sign
  or en dash, and a
  currency symbol before the number (``$27.80``) counts as its unit.
  A line that is an expression (``2/x - 1``, ``2x + 1``) is not a number: value points
  ignore it, as they ignore a line that starts with a letter. Table cells and text
  written on a drawing are evidence, never final answers.
* Two different numeric final answers where one is right is a contradiction
  and earns nothing for value points. Without ``isw``, a wrong value stated in
  working after the answer spoils it; under ``cao`` an unsimplified fraction
  earns nothing.
* Drawing, graph, chart and table ``criteria`` read the renderer's own
  ``measures`` on ``grid``/``diagram``/``table`` blocks: every counted block that
  measured the quantity must lie inside the bounds, and one must have measured it.
* A unit also matches by structure (:mod:`units`): ``mol dm⁻³``, ``mol/dm3`` and ``mol dm^-3`` are
  one unit, a case error is forgiven as above, a changed SI prefix never is, and no unit is
  converted. A target whose ``unit`` is the multiplication sign is a magnification: ``x12``,
  ``X 12``, ``12 x`` and ``12 times`` read as 12 with the unit given (a bare ``12`` needs
  ``unit_required`` off).
* ``awrt`` ("answers which round to"): the goal accepts ``a - h <= c < a + h`` (``h`` is half the
  last decimal place of the authored string, mirrored below zero), and the answer must be written to
  at least that many decimal places (``0.52`` is not ``awrt 0.520``). ``cso`` ("correct solution
  only") keeps an A only when every other positive, non-SC mark is awarded and no ``wrong_work_any``
  line is written; under ``isw`` a wrong line written after the A's correct answer is ignored (as
  for ``nfww``), one written before it still costs the A. ``chem`` compares a point's evidence
  lines as chemical formulae or equations (:mod:`chem`): subscripts, charges, species order,
  coefficients and state symbols, as that point's spec says, also for a ``first_n`` member and in
  the point's table ``cell``.
* Kinds: ``B`` (evidence or an independent value), ``M`` and ``C`` (evidence),
  ``A`` (value, gated by ``depends_on`` unless ``standalone``, ``cao`` or it
  only ``implies`` compensatory points), ``dep`` (gated by ``depends_on``,
  optional own evidence), ``SC`` (evidence). An awarded ``A`` awards every
  point in its ``implies``.
* Answer slots: a point with ``slot`` k reads only the k-th ``answer`` or ``unit_line``
  block (0-based, in spec order; a blank block still counts), so two answers swapped
  between their lines earn nothing. A value point's contradiction, unit, ``cao``,
  ``nfww`` and spoil checks run over that block alone. Slotted evidence earns only when
  every non-blank line in the block is one of its forms, so a final answer written and
  then spoilt in the same block earns nothing; unslotted evidence still matches any line
  (a mark for work "seen"). In a rubric with any slotted point a struck answer line is
  superseded only by a line written in its own block.
* A blank or missing answer line: when no answer line holds text, the last working line is
  credited as the final answer (slot 0) if it states a value (``= 24``). A ``show_that``
  rubric does so whatever the last line says, since its last line is the thing shown (a
  slot-0 evidence form can match it). The line also stays in the working.
* First n (Cambridge generic principle 5, "List rule"): a ``first_n`` group, set only on a
  true "state n" list, reads the answer lines in order, one response per line, and drops
  lines the group authors as ``ignore_any``. A line matching no member is an incorrect response
  that still counts towards n; a member's evidence line and its ``contradicts_any`` line,
  wherever they fall, merge into one incorrect response at the earlier position. Only the first
  n responses are read: each distinct member among them earns its mark, later responses neither
  earn nor cost. Working-band lines are not responses.
* Official marks: one cap path. The rubric's groups are authoring shorthand that
  :func:`compile_rule` turns into a production ``ScoringRule`` (independent points add, an
  ``either_or`` group is a ``best``, an ``any_n`` or ``first_n`` group a sum capped at
  ``select_count`` marks), or the rubric authors a ``scoring_rule`` of its own (nested caps,
  routes, section ``cover``). :func:`lemely.core.scoring_rules.evaluate_scoring_rule` scores it.
  Special-case points replace the main scheme when they earn more (never add to it), and the
  total is clamped at ``cap`` (default ``tariff``). ``scheme_marks`` projects the same awarded
  point set through production's parsed-scheme arithmetic: the parsed leaf's ``scoring_rule``
  when it has one, else its group cap (:func:`lemely.core.point_groups.group_points`).
* Follow-through: with ``ft_from``, a second branch re-evaluates the leaf on
  the earlier leaf's written value, only when that value is wrong, single and
  passes ``ft_guard``. The branch is used only when it earns strictly more.
  Under ``cao`` value points cannot earn on that branch.
* Crossed out: a struck working line, cell or drawing counts unless the strike
  names ``replaced_by``; a struck final answer counts unless another final
  answer is still written, and a struck answer replaced by a working line hands
  that line its place as the answer. ``crossed_out`` is true only when a strike
  was replaced (crossed out then corrected), not for any struck line.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import operator
import re
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Literal

import sympy
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)

from lemely.core.loose_schemas import AnswerPoint  # noqa: TC001
from lemely.core.point_groups import group_capped_points_total, group_points
from lemely.core.scoring_rules import (
    ScoringBest,
    ScoringCover,
    ScoringNode,
    ScoringPenalty,
    ScoringPoint,
    ScoringRule,
    ScoringSum,
    evaluate_scoring_rule,
    validate_scoring_rule,
)
from scripts.synth_written import chem, units
from scripts.synth_written.chem import ChemSpec  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

TRUTH_SCHEMA = "synth-written-truth/1"

type Number = StrictInt | StrictFloat | StrictStr
Kind = Literal["B", "M", "A", "C", "SC", "dep"]

_BLANK_MARKS = frozenset({"", "?", "-", "\N{EM DASH}", "\N{EN DASH}", "\N{MINUS SIGN}"})
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SIGN = r"[+\-\N{MINUS SIGN}\N{EN DASH}]"
"""A sign: handwriting and typesetting write a negative as a hyphen, a minus or an en dash."""
_CURRENCIES = {
    "$": ("dollar", "usd", "sgd", "aud", "cad", "$"),
    "\N{POUND SIGN}": ("pound", "gbp", "\N{POUND SIGN}"),
    "\N{EURO SIGN}": ("euro", "eur", "\N{EURO SIGN}"),
}
"""Currency prefixes and the lower-case words that a unit written in words may contain."""
# Space-grouped thousands (``1 200``, the CAIE style) come before bare digit runs.
_NUMBER = rf"{_SIGN}?(?:(?:\d{{1,3}}(?: \d{{3}})+|\d+)(?:\.\d*)?|\.\d+)"
_VALUE = re.compile(
    r"^=?\s*(?:(?P<cur>[$\N{POUND SIGN}\N{EURO SIGN}])\s*)?"
    rf"(?P<number>(?P<a>{_NUMBER})(?:\s*/\s*(?P<b>{_NUMBER}))?"
    r"(?:\s*[\N{MULTIPLICATION SIGN}x*]\s*10\s*"
    rf"(?:\^\s*(?P<e>{_SIGN}?\d+)|(?P<s>[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))"
    rf"|[eE](?P<c>{_SIGN}?\d+))?)"  # calculator style: 2.04e+8, 2.04E+08
    r"(?P<rest>.*)$"
)
# ``36 2/3``: whole part, space, proper fraction. Tried before ``_VALUE`` so it is never read as
# the whole part with a leftover; an improper part (``1 200/3``) falls back to thousands.
_MIXED = re.compile(
    rf"^=?\s*(?P<number>(?P<sign>{_SIGN})?(?P<w>\d+) (?P<n>\d+)\s*/\s*(?P<d>\d+))"
    r"(?!\d|\.\d)(?P<rest>.*)$"
)
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
# What cannot follow a number if the rest is a unit: an operator, ``=`` or a ``+`` that is not an
# exponent sign (``m s^+1``), or a digit that is not a unit exponent (``cm2``, ``m s^-1``,
# ``m s-1``), so ``2x + 1`` is no value.
_NOT_A_UNIT = re.compile(
    r"=|(?<!\^)\+|^[\N{MULTIPLICATION SIGN}x*/÷\-\N{MINUS SIGN}\N{EN DASH}^]"
    r"|(?<![A-Za-z°µΩ^+\-\N{MINUS SIGN}\N{EN DASH}⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹])\d"
)

_AWRT = re.compile(r"-?\d+(?:\.\d+)?")
_MAX_EXPRESSION = 300
_MAX_CLEAN_POINTS = 14
_MAX_EXPONENT = 64
_DEGREE = sympy.pi / 180
_FUNCTIONS: dict[str, Callable[[Any], Any]] = {
    "sqrt": sympy.sqrt,
    # Cambridge angles are in degrees, so the trigonometry says so in its name.
    "sin_deg": lambda x: sympy.sin(x * _DEGREE),
    "cos_deg": lambda x: sympy.cos(x * _DEGREE),
    "tan_deg": lambda x: sympy.tan(x * _DEGREE),
    "asin_deg": lambda x: sympy.asin(x) / _DEGREE,
    "acos_deg": lambda x: sympy.acos(x) / _DEGREE,
    "atan_deg": lambda x: sympy.atan(x) / _DEGREE,
    "log10": lambda x: sympy.log(x, 10),
    "ln": sympy.log,
    "exp": sympy.exp,
}
_PRECISION = 60
"""Significant digits for a computed value that is not rational (trigonometry, logs, roots)."""
_CONSTANTS: dict[str, Any] = {"pi": sympy.pi}
_ARITHMETIC: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


# --------------------------------------------------------------------------- numbers


def _normalise(text: str) -> str:
    return " ".join(text.split())


def _ascii_sign(text: str) -> str:
    return text.replace("\N{MINUS SIGN}", "-").replace("\N{EN DASH}", "-")


def _is_blank(text: str) -> bool:
    return _normalise(text) in _BLANK_MARKS


def _fraction(value: object) -> Fraction:
    """An authored or written number as an exact rational; bools and non-finite refused."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ValueError(f"not a number: {value!r}")
    text = _ascii_sign(repr(value) if isinstance(value, float) else str(value).strip())
    if isinstance(value, str) and re.fullmatch(r"[+\-]?\d{1,3}(?: \d{3})+(?:\.\d*)?", text):
        text = text.replace(" ", "")
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"not a finite number: {value!r}") from exc


def _sym(value: Fraction) -> sympy.Expr:
    return sympy.Rational(value.numerator, value.denominator)


def _display(value: object) -> str:
    return repr(value) if isinstance(value, float) else str(value).strip()


def _half_unit(value: object) -> Fraction:
    """Half a unit in the last written decimal place of an authored value."""
    try:
        exponent = Decimal(_display(value)).as_tuple().exponent
    except InvalidOperation:
        return Fraction(0)
    return Fraction(1, 2) * Fraction(10) ** exponent if isinstance(exponent, int) else Fraction(0)


@dataclass(frozen=True)
class _Parsed:
    value: Fraction
    text: str
    rest: str
    unsimplified: bool = False
    """Written as ``a/b`` that is not in lowest terms (or not over whole numbers)."""
    currency: str | None = None
    """The currency symbol written before the number (``$27.80``), if any."""
    places: int | None = None
    """Decimal places the number is written to (standard form: mantissa places less the power);
    None for an exact fraction or mixed number, which is written to any precision."""


def _parse_mixed(text: str) -> _Parsed | None:
    match = _MIXED.match(text)
    if match is None:
        return None
    whole, numerator, divisor = (int(match[name]) for name in ("w", "n", "d"))
    rest = _normalise(match["rest"])
    if not 0 < numerator < divisor or _NOT_A_UNIT.search(rest):
        return None
    value = Fraction(whole * divisor + numerator, divisor)
    if match["sign"] is not None and _ascii_sign(match["sign"]) == "-":
        value = -value
    return _Parsed(value, match["number"], rest, math.gcd(numerator, divisor) != 1)


def _parse_value(text: str) -> _Parsed | None:
    text = _normalise(text)
    if (mixed := _parse_mixed(text)) is not None:
        return mixed
    match = _VALUE.match(text)
    if match is None:
        return None
    value = _fraction(match["a"])
    unsimplified = False
    places = None if match["b"] is not None else len(match["a"].partition(".")[2])
    if match["b"] is not None:
        divisor = _fraction(match["b"])
        if divisor == 0:
            return None
        whole = value.denominator == 1 and divisor.denominator == 1
        unsimplified = not whole or divisor <= 1 or Fraction(value, divisor).denominator != divisor
        value /= divisor
    exponent = match["e"] or match["c"] or (match["s"] and match["s"].translate(_SUPERSCRIPT))
    if exponent:
        power = int(_ascii_sign(exponent))
        if abs(power) > _MAX_EXPONENT:  # no answer is that big, and the power would be enormous
            return None
        value *= Fraction(10) ** power
        places = None if places is None else places - power
    rest = _normalise(match["rest"])
    if _NOT_A_UNIT.search(rest):  # an expression such as ``2/x - 1`` is never its leading number
        return None
    return _Parsed(value, match["number"].strip(), rest, unsimplified, match["cur"], places)


_MAGNIFIED = (
    re.compile(r"^[\N{MULTIPLICATION SIGN}xX]\s*(?P<number>[\d.].*)$"),
    re.compile(r"^(?P<number>.+?)\s*(?:[\N{MULTIPLICATION SIGN}xX]|times)$", re.IGNORECASE),
)
MAGNIFICATION = "\N{MULTIPLICATION SIGN}"
"""The ``unit`` of a magnification target (biology, 0610 paper 4 and 6): ``x12`` is 12 times."""


def _magnified(text: str) -> _Parsed | None:
    """``x12``, ``X 12``, ``12 x`` or ``12 times`` (or with the multiplication sign): 12 times."""
    text = _normalise(text)
    for pattern in _MAGNIFIED:
        match = pattern.match(text)
        parsed = None if match is None else _parse_value(match["number"])
        if parsed is not None and not parsed.rest:
            return replace(parsed, rest=MAGNIFICATION)
    return None


def _answer_value(text: str, target: Target) -> _Parsed | None:
    """What a final-answer line states for ``target``; a magnification target also reads ``x12``."""
    if target.unit == MAGNIFICATION and (magnified := _magnified(text)) is not None:
        return magnified
    return _parse_value(text)


def _line_value(text: str) -> Fraction | None:
    """The value of a working line that states one (``= 24 N``), else None."""
    parsed = _parse_value(text)
    return None if parsed is None else parsed.value


# --------------------------------------------------------------------------- expressions


def _parse_expression(source: str) -> ast.expr:
    if len(source) > _MAX_EXPRESSION:
        raise ValueError(f"unsupported expression (longer than {_MAX_EXPRESSION} characters)")
    try:
        return ast.parse(source, mode="eval").body
    except SyntaxError as exc:
        raise ValueError(f"unsupported expression {source!r}") from exc


def _as_number(value: object) -> sympy.Expr:
    if isinstance(value, bool) or not isinstance(value, sympy.Expr):
        raise ValueError("unsupported expression: a number was expected")
    return value


def _as_bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("unsupported expression: a comparison was expected")
    return value


def _compare(op: ast.cmpop, left: sympy.Expr, right: sympy.Expr) -> bool:
    diff = sympy.simplify(left - right)
    decided: bool | None
    if isinstance(op, ast.Eq):
        decided = diff.is_zero
    elif isinstance(op, ast.NotEq):
        decided = None if diff.is_zero is None else not diff.is_zero
    elif isinstance(op, ast.Lt):
        decided = diff.is_negative
    elif isinstance(op, ast.LtE):
        decided = diff.is_nonpositive
    elif isinstance(op, ast.Gt):
        decided = diff.is_positive
    elif isinstance(op, ast.GtE):
        decided = diff.is_nonnegative
    else:
        raise ValueError(f"unsupported expression operator {type(op).__name__}")
    if decided is None:
        raise ValueError("expression comparison cannot be decided")
    return bool(decided)


def _evaluate(node: ast.expr, names: Mapping[str, sympy.Expr]) -> sympy.Expr | bool:
    """Whitelisted arithmetic and comparisons over exact sympy numbers."""
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return _sym(_fraction(node.value))
    if isinstance(node, ast.Name):
        if node.id in names:
            return names[node.id]
        if node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        raise ValueError(f"unknown name {node.id!r} in expression")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _as_bool(_evaluate(node.operand, names))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd | ast.USub):
        operand = _as_number(_evaluate(node.operand, names))
        return -operand if isinstance(node.op, ast.USub) else operand
    if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
        left = _as_number(_evaluate(node.left, names))
        right = _as_number(_evaluate(node.right, names))
        return _ARITHMETIC[type(node.op)](left, right)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
        base = _as_number(_evaluate(node.left, names))
        exponent = _as_number(_evaluate(node.right, names))
        if not (exponent.is_Rational and abs(exponent) <= _MAX_EXPONENT):
            raise ValueError(
                f"unsupported expression: exponent must be a rational within ±{_MAX_EXPONENT}"
            )
        return base**exponent
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCTIONS
        and len(node.args) == 1
        and not node.keywords
    ):
        return _FUNCTIONS[node.func.id](_as_number(_evaluate(node.args[0], names)))
    if isinstance(node, ast.Compare):
        values = [_as_number(_evaluate(item, names)) for item in (node.left, *node.comparators)]
        return all(
            _compare(op, left, right)
            for op, left, right in zip(node.ops, values[:-1], values[1:], strict=True)
        )
    if isinstance(node, ast.BoolOp):
        results = (_as_bool(_evaluate(item, names)) for item in node.values)
        return all(results) if isinstance(node.op, ast.And) else any(results)
    raise ValueError(f"unsupported expression element {type(node).__name__}")


def _number(source: str, names: Mapping[str, sympy.Expr]) -> sympy.Expr:
    result = _as_number(_evaluate(_parse_expression(source), names))
    if result.is_real is not True or result.is_finite is not True:
        raise ValueError(f"expression {source!r} is not a finite real number")
    if not result.is_Rational:  # comparisons with a tolerance must always be decidable
        result = sympy.Float(result.evalf(_PRECISION), _PRECISION)
    return result


def _truth(source: str, names: Mapping[str, sympy.Expr]) -> bool:
    return _as_bool(_evaluate(_parse_expression(source), names))


def _names(inputs: Mapping[str, object]) -> dict[str, sympy.Expr]:
    return {name: _sym(_fraction(value)) for name, value in inputs.items()}


# --------------------------------------------------------------------------- rubric DSL


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Target(_Model):
    quantity: str | None = None
    value: Number | None = None
    range: tuple[Number, Number] | None = None
    tol_abs: Number | None = None
    unit: str | None = None
    unit_required: StrictBool = False
    unit_aliases: list[str] = Field(default_factory=list)
    compute: str | None = None
    """Point-level expression overriding the rubric ``compute`` for this value."""
    awrt: StrictStr | None = None
    """"Answers which round to" (Pearson 4MA1, Cambridge physics): a decimal string whose trailing
    zeros count (``"0.520"``). It accepts a value ``c`` with ``a - h <= c < a + h`` for
    ``h = 0.5 * 10**-d`` (mirrored below zero) written to at least ``d`` decimal places."""

    @model_validator(mode="after")
    def _shape(self) -> Target:
        if sum(item is not None for item in (self.value, self.range, self.awrt)) != 1:
            raise ValueError("a target needs exactly one of value, range or awrt")
        if self.awrt is not None:
            if _AWRT.fullmatch(self.awrt) is None:
                raise ValueError(f"awrt must be a decimal string such as '2.35', not {self.awrt!r}")
            if self.tol_abs is not None or self.compute is not None:
                raise ValueError("an awrt target takes no tol_abs or compute")
        for number in (self.value, self.tol_abs, *(self.range or ())):
            if number is not None:
                _fraction(number)
        if self.range is not None:
            if _fraction(self.range[0]) > _fraction(self.range[1]):
                raise ValueError("a target range must run low to high")
            if self.tol_abs is not None or self.compute is not None:
                raise ValueError("a range target takes no tol_abs or compute")
        if self.tol_abs is not None and _fraction(self.tol_abs) < 0:
            raise ValueError("tol_abs must not be negative")
        if (self.unit_required or self.unit_aliases) and self.unit is None:
            raise ValueError("unit_required and unit_aliases need a unit")
        return self


class Criterion(_Model):
    """A drawing, graph, chart or table criterion over one renderer-measured quantity."""

    measure: str = Field(min_length=1)
    label: str | None = None
    """Only blocks with this ``label`` are measured; ``None`` reads every drawing block."""
    min: Number | None = None
    max: Number | None = None

    @model_validator(mode="after")
    def _shape(self) -> Criterion:
        if self.min is None and self.max is None:
            raise ValueError(f"criterion {self.measure!r} needs a min or max bound")
        if (
            self.min is not None
            and self.max is not None
            and _fraction(self.min) > _fraction(self.max)
        ):
            raise ValueError(f"criterion {self.measure!r} bounds must run low to high")
        return self

    def describe(self) -> str:
        low = "-inf" if self.min is None else _display(self.min)
        high = "inf" if self.max is None else _display(self.max)
        return f"{self.measure} in [{low}, {high}]"


class Point(_Model):
    id: str = Field(min_length=1)
    kind: Kind
    value: StrictInt = Field(ge=0)
    evidence_any: list[str] = Field(default_factory=list)
    contradicts_any: list[str] = Field(default_factory=list)
    criteria: list[Criterion] = Field(default_factory=list)
    """Every criterion must hold on the drawn geometry (plan section 6)."""
    target: Target | None = None
    depends_on: list[str] = Field(default_factory=list)
    implies: list[str] = Field(default_factory=list)
    standalone: StrictBool = False
    slot: StrictInt | None = Field(default=None, ge=0)
    """Read only the k-th ``answer``/``unit_line`` block (0-based, spec order), not every answer."""
    cell: tuple[StrictInt, StrictInt] | None = None
    """Read only the table cell ``(row, col)``: the evidence must be written there."""
    after_zero: StrictBool = False
    """Awarded only when the leaf's other points earned no mark: "if 0 scored, SC1 for ..."."""
    chem: ChemSpec | None = None
    """Compare this point's evidence lines as chemical formulae or equations (see :mod:`chem`)."""
    cso: StrictBool = False
    """"Correct solution only", an A point: kept only when every other positive, non-SC mark of the
    leaf is awarded and no ``wrong_work_any`` line is written, whatever ``isw`` says."""

    @model_validator(mode="after")
    def _shape(self) -> Point:
        name = f"point {self.id!r}"
        if self.cso:
            if self.kind != "A":
                raise ValueError(f"{name}: only A points take cso")
            if self.standalone or self.implies:
                raise ValueError(f"{name}: a cso point cannot be standalone or imply points")
        if self.chem is not None:
            if self.kind not in ("B", "M", "C", "dep"):
                raise ValueError(f"{name}: only B, M, C and dep points take chem")
            if self.slot is not None or self.target is not None or self.criteria:
                raise ValueError(f"{name}: a chem point takes no slot, target or criteria")
            if not self.evidence_any:
                raise ValueError(f"{name}: a chem point needs evidence_any")
        if self.after_zero and self.kind in ("A", "SC"):
            raise ValueError(
                f"{name}: only B, M, C and dep points take after_zero (SC already does)"
            )
        if self.cell is not None:
            if min(self.cell) < 0:
                raise ValueError(f"{name}: cell {self.cell} must be a non-negative (row, col)")
            if self.slot is not None or self.target is not None or self.criteria:
                raise ValueError(f"{name}: a cell point takes no slot, target or criteria")
            if not self.evidence_any:
                raise ValueError(f"{name}: a cell point needs evidence_any")
        if self.slot is not None and not (self.evidence_any or self.target is not None):
            raise ValueError(f"{name}: a slot needs evidence_any or a target")
        if any(not _normalise(text) for text in (*self.evidence_any, *self.contradicts_any)):
            raise ValueError(f"{name}: empty evidence text")
        if self.target is not None and self.kind not in ("A", "B"):
            raise ValueError(f"{name}: only A and B points take a target")
        if self.contradicts_any and self.kind != "B":
            raise ValueError(f"{name}: only B points take contradicts_any")
        if (self.implies or self.standalone) and self.kind != "A":
            raise ValueError(f"{name}: only A points take implies or standalone")
        if self.depends_on and self.kind == "B":
            raise ValueError(f"{name}: a B point is independent and cannot depend on points")
        if self.contradicts_any and not self.evidence_any:
            raise ValueError(f"{name}: contradicts_any needs evidence_any")
        sources = sum(map(bool, (self.evidence_any, self.criteria, self.target is not None)))
        if self.kind == "A":
            if self.target is None or self.evidence_any or self.criteria:
                raise ValueError(f"{name}: an A point needs a target and no evidence or criteria")
            if self.standalone and self.depends_on:
                raise ValueError(f"{name}: a standalone A point cannot also depend on points")
        elif self.kind == "B":
            if sources != 1:
                raise ValueError(
                    f"{name}: a B point needs exactly one of evidence_any, criteria or target"
                )
        elif self.kind == "dep":
            if not self.depends_on or sources > 1:
                raise ValueError(
                    f"{name}: a dep point needs depends_on and at most one of evidence or criteria"
                )
        elif sources != 1:
            raise ValueError(
                f"{name}: a {self.kind} point needs exactly one of evidence or criteria"
            )
        return self


class Group(_Model):
    id: str = Field(min_length=1)
    kind: Literal["either_or", "any_n", "first_n"]
    """``any_n`` takes the best ``select_count`` members anywhere in the response (an "explain"
    cap); ``first_n`` is Cambridge's list rule for a true "state n" list: only the first
    ``select_count`` responses are read."""
    members: list[str] = Field(min_length=2)
    select_count: StrictInt | None = Field(default=None, ge=1)
    ignore_any: list[str] = Field(default_factory=list)
    """``first_n`` only: whole answer lines the scheme says to ignore, which are no response."""

    @model_validator(mode="after")
    def _shape(self) -> Group:
        if len(set(self.members)) != len(self.members):
            raise ValueError(f"group {self.id!r}: duplicate member")
        if self.ignore_any and self.kind != "first_n":
            raise ValueError(f"group {self.id!r}: ignore_any needs a first_n group")
        if any(not _normalise(text) for text in self.ignore_any):
            raise ValueError(f"group {self.id!r}: empty ignore text")
        if self.kind == "either_or" and self.select_count not in (None, 1):
            raise ValueError(f"group {self.id!r}: an either_or group selects exactly 1")
        if self.kind in ("any_n", "first_n") and (
            self.select_count is None or self.select_count > len(self.members)
        ):
            name = "an any_n" if self.kind == "any_n" else "a first_n"
            raise ValueError(f"group {self.id!r}: {name} group needs select_count <= members")
        return self

    @property
    def count(self) -> int:
        return self.select_count or 1


class FtFrom(_Model):
    leaf: str = Field(min_length=1)
    symbol: str = Field(min_length=1)


class Flags(_Model):
    cao: StrictBool = False
    nfww: StrictBool = False
    isw: StrictBool = False


class CommonError(_Model):
    """Authoring hint for the response sampler; the engine never reads ``awards``."""

    id: str = Field(min_length=1)
    desc: str
    compute: str | None = None
    awards: dict[str, StrictInt] = Field(default_factory=dict)


class ParsedScheme(_Model):
    marks: StrictInt = Field(ge=0)
    select_count: StrictInt | None = None
    answer_points: list[AnswerPoint]
    scoring_rule: ScoringRule | None = None
    """The corpus question's rule: production scores the leaf by it alone, flags ignored."""


class Rubric(_Model):
    leaf_id: str = Field(min_length=1)
    tariff: StrictInt = Field(ge=1)
    points: list[Point] = Field(min_length=1)
    cap: StrictInt | None = Field(default=None, ge=1)
    groups: list[Group] = Field(default_factory=list)
    inputs: dict[str, Number] = Field(default_factory=dict)
    compute: str | None = None
    ft_from: FtFrom | None = None
    ft_guard: str | None = None
    flags: Flags = Field(default_factory=Flags)
    wrong_work_any: list[str] = Field(default_factory=list)
    common_errors: list[CommonError] = Field(default_factory=list)
    paraphrases: list[str] = Field(default_factory=list)
    answer_type: str | None = None
    ambiguous: StrictBool = False
    show_that: StrictBool = False
    """A "show that" leaf: the last working line is its one final answer (slot 0)."""
    parsed_scheme: ParsedScheme | None = None
    scheme_fidelity: Literal["clean", "mismatch", "unverified"] = "unverified"
    fidelity_note: str | None = None
    scoring_rule: ScoringRule | None = None
    """The main scheme's arithmetic when groups cannot say it (caps inside caps, routes, sections).

    Point ids are this rubric's point ids. It replaces ``either_or`` and ``any_n`` groups, covers
    every positive non-SC point once and names no SC point (those stay beside it).
    """
    _compiled: _Compiled | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _consistent(self) -> Rubric:
        _check_references(self)
        _check_graph(self)
        _check_rule(self)
        _check_tariff(self)
        _check_expressions(self)
        _check_chem(self)
        _check_show_that(self)
        _check_fidelity(self)
        return self


def _check_references(rubric: Rubric) -> None:
    ids = [point.id for point in rubric.points]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate point id in leaf {rubric.leaf_id!r}")
    known = set(ids)
    by_id = {point.id: point for point in rubric.points}
    referenced = [
        *(ref for point in rubric.points for ref in (*point.depends_on, *point.implies)),
        *(member for group in rubric.groups for member in group.members),
        *(ref for error in rubric.common_errors for ref in error.awards),
    ]
    for ref in referenced:
        if ref not in known:
            raise ValueError(f"unknown point {ref!r} referenced in leaf {rubric.leaf_id!r}")
    members = [member for group in rubric.groups for member in group.members]
    if len(members) != len(set(members)):
        raise ValueError("a point belongs to at most one group")
    for group in rubric.groups:
        if group.kind == "first_n":
            _check_first_n(group, by_id)
    guarded = {point.id for point in rubric.points if point.after_zero}
    for point in rubric.points:
        needed = guarded & {*point.depends_on, *point.implies}
        if needed:
            raise ValueError(
                f"point {point.id!r} cannot build on after_zero point {sorted(needed)}"
            )
    final = {point.id for point in rubric.points if point.cso}
    for point in rubric.points:
        needed = final & set(point.depends_on)
        if needed:
            raise ValueError(f"point {point.id!r} cannot depend on cso point {sorted(needed)}")
    special = _special(rubric)
    if special & set(members):
        raise ValueError("special case (SC) points cannot join a group")
    for point in rubric.points:
        if point.kind != "SC" and special & set(point.depends_on):
            raise ValueError(f"point {point.id!r}: only special case points may depend on SC")
    for point in rubric.points:
        for implied in point.implies:
            target = by_id[implied]
            if target.kind not in ("C", "M") or implied in point.depends_on:
                raise ValueError(
                    f"point {point.id!r} may only imply C or M points it does not need"
                )
            if target.kind == "M" and not point.standalone:
                raise ValueError(f"point {point.id!r} implies an M point, so it must be standalone")


def _check_first_n(group: Group, by_id: Mapping[str, Point]) -> None:
    """A ``first_n`` member is a line-matched B point, and an ignore form is never one of theirs."""
    for member in group.members:
        point = by_id[member]
        if (
            point.kind != "B"
            or not point.evidence_any
            or point.slot is not None
            or point.cell is not None
        ):
            raise ValueError(
                f"first_n group member {member!r} must be a B point with evidence_any "
                "and no slot or cell"
            )
    owned = [
        (by_id[member], text)
        for member in group.members
        for text in (*by_id[member].evidence_any, *by_id[member].contradicts_any)
    ]
    for text in group.ignore_any:
        # a chem member owns every respelling of its forms: compare an ignore form as chemistry
        if any(
            _normalise(text) == _normalise(form)
            or (point.chem is not None and chem.matches(text, form, point.chem))
            for point, form in owned
        ):
            raise ValueError(
                f"group {group.id!r}: ignore_any form {text!r} is also evidence or a "
                "contradiction of a member"
            )


def _check_graph(rubric: Rubric) -> None:
    needs: dict[str, set[str]] = {point.id: set(point.depends_on) for point in rubric.points}
    for point in rubric.points:
        for implied in point.implies:
            needs[implied].add(point.id)
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        if state.get(node) == 1:
            raise ValueError(f"dependency cycle through point {node!r}")
        if state.get(node) == 2:
            return
        state[node] = 1
        for nxt in sorted(needs[node]):
            visit(nxt)
        state[node] = 2

    for node in needs:
        visit(node)
    for point in rubric.points:
        gated = point.depends_on or point.standalone or point.implies or rubric.flags.cao
        if point.kind == "A" and not gated:
            raise ValueError(
                f"point {point.id!r}: an A point needs depends_on, standalone, implies or cao"
            )


@dataclass(frozen=True)
class _Compiled:
    """A rubric's arithmetic as production ``ScoringRule`` trees, built once per rubric."""

    rule: ScoringRule
    main: ScoringRule | None
    special: ScoringRule | None
    values: dict[str, int]
    maximum: int
    """``cap`` or ``tariff``: what :func:`_official` clamps to."""


def _group_node(group: Group, values: Mapping[str, int]) -> ScoringNode | None:
    """One group as a tree node over its positive-mark members, or ``None`` if none remain."""
    members = [m for m in group.members if values[m] > 0]
    if not members:
        return None
    nodes: list[ScoringNode] = [ScoringPoint(kind="point", point_id=m) for m in members]
    if group.kind == "either_or":
        return nodes[0] if len(nodes) == 1 else ScoringBest(kind="best", children=nodes)
    # any_n and first_n: validated to carry one mark each, so "n members" is "n marks"
    return ScoringSum(kind="sum", children=nodes, cap=group.count * values[members[0]])


def _compile(rubric: Rubric) -> _Compiled:
    values = {point.id: point.value for point in rubric.points}
    special = _special(rubric)
    grouped = {member for group in rubric.groups for member in group.members}
    main_root: ScoringNode | None
    if rubric.scoring_rule is not None:
        main_root = rubric.scoring_rule.root
    else:
        nodes: list[ScoringNode] = [
            ScoringPoint(kind="point", point_id=point.id)
            for point in rubric.points
            if values[point.id] > 0 and point.id not in special and point.id not in grouped
        ]
        nodes += [node for group in rubric.groups if (node := _group_node(group, values))]
        main_root = ScoringSum(kind="sum", children=nodes) if nodes else None
    cases: list[ScoringNode] = [
        ScoringPoint(kind="point", point_id=point.id)
        for point in rubric.points
        if values[point.id] > 0 and point.id in special
    ]
    case_root = ScoringSum(kind="sum", children=cases) if cases else None
    maximum = rubric.cap or rubric.tariff
    inner: ScoringNode
    if main_root is not None and case_root is not None:
        inner = ScoringBest(kind="best", children=[main_root, case_root])
    elif main_root is not None:
        inner = main_root
    elif case_root is not None:
        inner = case_root
    else:
        raise ValueError(f"leaf {rubric.leaf_id!r} has no point worth a mark")
    rule = ScoringRule(version=1, root=ScoringSum(kind="sum", children=[inner], cap=maximum))
    return _Compiled(
        rule=rule,
        main=None if main_root is None else ScoringRule(version=1, root=main_root),
        special=None if case_root is None else ScoringRule(version=1, root=case_root),
        values=values,
        maximum=maximum,
    )


def _compiled(rubric: Rubric) -> _Compiled:
    if rubric._compiled is None:
        rubric._compiled = _compile(rubric)
    return rubric._compiled


def compile_rule(rubric: Rubric) -> ScoringRule:
    """The rubric's official arithmetic as one production ``ScoringRule``.

    Ungrouped points add; an ``either_or`` group is a ``best``; an ``any_n`` or ``first_n`` group
    is a sum capped at ``select_count`` marks; special-case points sit beside the main scheme in
    a ``best``; the root caps at ``cap`` (default ``tariff``). An authored ``scoring_rule`` stands
    in for the main scheme.
    """
    return _compiled(rubric).rule


def _rule_points(node: ScoringNode) -> Iterable[str]:
    if isinstance(node, ScoringPoint):
        yield node.point_id
    elif isinstance(node, ScoringPenalty):
        yield from _rule_points(node.base)
        for extra in node.extras:
            yield extra.point_id
    else:
        for child in node.children:
            yield from _rule_points(child)


def _sum_nodes(node: ScoringNode) -> Iterable[ScoringSum]:
    if isinstance(node, ScoringSum):
        yield node
    if isinstance(node, ScoringPenalty):
        yield from _sum_nodes(node.base)
    elif not isinstance(node, ScoringPoint):
        for child in node.children:
            yield from _sum_nodes(child)


def _check_rule(rubric: Rubric) -> None:
    """Counted groups carry one mark each; an authored rule stands for the groups it replaces."""
    values = {point.id: point.value for point in rubric.points}
    authored = rubric.scoring_rule
    for group in rubric.groups:
        if group.kind != "either_or" and len({values[m] for m in group.members}) != 1:
            raise ValueError(
                f"group {group.id!r} ({group.kind}): every member must carry the same mark; "
                "'best n by value' over mixed marks is not supported"
            )
        if authored is not None and group.kind != "first_n":
            raise ValueError(
                f"group {group.id!r}: an authored scoring_rule replaces either_or and any_n groups"
            )
    if authored is not None:
        special = _special(rubric)
        for pid in _rule_points(authored.root):
            if pid in special:
                raise ValueError(
                    f"scoring_rule names special case point {pid!r}: SC points stay beside the rule"
                )
        validate_scoring_rule(
            authored,
            {
                point.id: point.value
                for point in rubric.points
                if point.id not in special and point.value > 0
            },
            maximum_marks=0,
        )
        for group in rubric.groups:
            members, mark = set(group.members), values[group.members[0]]
            if not any(
                {c.point_id for c in node.children if isinstance(c, ScoringPoint)} == members
                and node.cap == group.count * mark
                for node in _sum_nodes(authored.root)
            ):
                raise ValueError(
                    f"first_n group {group.id!r} needs a sum node in scoring_rule over exactly "
                    f"its members, capped at {group.count * mark}"
                )
    rubric._compiled = _compile(rubric)


def _special(rubric: Rubric) -> set[str]:
    return {point.id for point in rubric.points if point.kind == "SC"}


def _sides(rubric: Rubric, awarded: Iterable[str]) -> tuple[int, int]:
    """``(main scheme, special case)`` subtotals; an SC replaces the main scheme.

    Cambridge mark schemes write special cases as an alternative route to the main
    scheme ("B2 for 3.5, or SC1 for 7"; "If 0 scored, SC1 for ..."), so SC marks never
    add to marks the main scheme earned: the leaf takes the better of the two. Each side is
    scored unclamped, by the same production evaluator as the whole.
    """
    built = _compiled(rubric)
    earned, special = set(awarded), _special(rubric)
    everything = sum(value for value in built.values.values() if value > 0)

    def side(rule: ScoringRule | None, ids: set[str]) -> int:
        if rule is None:
            return 0
        return evaluate_scoring_rule(rule, built.values, ids, maximum_marks=everything)

    return side(built.main, earned - special), side(built.special, earned & special)


def _official(rubric: Rubric, awarded: Iterable[str]) -> int:
    built = _compiled(rubric)
    return evaluate_scoring_rule(
        built.rule, built.values, set(awarded), maximum_marks=built.maximum
    )


def _check_tariff(rubric: Rubric) -> None:
    if rubric.cap is not None and rubric.cap > rubric.tariff:
        raise ValueError(f"cap {rubric.cap} exceeds tariff {rubric.tariff}")
    reachable = _official(rubric, (point.id for point in rubric.points))
    if reachable < rubric.tariff:
        raise ValueError(f"tariff {rubric.tariff} is unreachable: the points reach {reachable}")
    built = _compiled(rubric)
    validate_scoring_rule(built.rule, built.values, maximum_marks=rubric.tariff)


def _binding(rubric: Rubric, point: Point) -> str | None:
    """The expression a value target is computed from, if any."""
    target = point.target
    if target is None or target.value is None:
        return None
    if target.compute is not None:
        return target.compute
    return rubric.compute if point.kind == "A" else None


def _check_expressions(rubric: Rubric) -> None:
    for name in rubric.inputs:
        if not name.isidentifier() or name in _FUNCTIONS or name in _CONSTANTS:
            raise ValueError(f"input name {name!r} is not usable in an expression")
    names = _names(rubric.inputs)
    if rubric.ft_from is not None:
        if rubric.ft_guard is None:
            raise ValueError("ft_from needs an ft_guard (the chain's triviality guard)")
        if rubric.compute is None or rubric.ft_from.symbol not in rubric.inputs:
            raise ValueError("ft_from needs compute and its symbol in inputs")
        if any(p.kind == "A" and p.target and p.target.range for p in rubric.points):
            raise ValueError("ft_from cannot recompute a range target")
        if any(p.target is not None and p.target.awrt is not None for p in rubric.points):
            raise ValueError("ft_from cannot use an awrt target")
        if not _truth(rubric.ft_guard, names):
            raise ValueError("ft_guard is false for the rubric's own inputs")
    elif rubric.ft_guard is not None:
        raise ValueError("ft_guard without ft_from")
    if rubric.compute is not None:
        _number(rubric.compute, names)
    for error in rubric.common_errors:
        if error.compute is not None:
            _number(error.compute, names)
    for point in rubric.points:
        expression = _binding(rubric, point)
        if expression is not None and point.target is not None:
            computed = _number(expression, names)
            typed = point.target.value
            slack = _half_unit(typed)
            if sympy.Abs(_sym(_fraction(typed)) - computed) > _sym(slack):
                raise ValueError(
                    f"point {point.id!r}: value {typed} does not match computed {computed}"
                )
        for template in (*point.evidence_any, *point.contradicts_any):
            for placeholder in _PLACEHOLDER.findall(template):
                if placeholder not in rubric.inputs:
                    raise ValueError(f"point {point.id!r}: unknown placeholder {{{placeholder}}}")
    for group in rubric.groups:
        for template in group.ignore_any:
            for placeholder in _PLACEHOLDER.findall(template):
                if placeholder not in rubric.inputs:
                    raise ValueError(f"group {group.id!r}: unknown placeholder {{{placeholder}}}")


def _check_chem(rubric: Rubric) -> None:
    """A chem point's evidence must be forms the chemistry matcher can read, so each can match."""
    display = {name: _display(value) for name, value in rubric.inputs.items()}
    for point in rubric.points:
        if point.chem is None:
            continue
        for text in (*point.evidence_any, *point.contradicts_any):
            if (why := chem.evidence_problem(_fill(text, display), point.chem)) is not None:
                raise ValueError(f"point {point.id!r}: chem evidence {text!r}: {why}")


def _check_show_that(rubric: Rubric) -> None:
    if rubric.show_that and any(point.slot not in (None, 0) for point in rubric.points):
        raise ValueError(f"leaf {rubric.leaf_id!r}: show_that has one final answer, so slot is 0")


def _check_fidelity(rubric: Rubric) -> None:
    if rubric.scheme_fidelity == "mismatch" and not (rubric.fidelity_note or "").strip():
        raise ValueError("scheme_fidelity 'mismatch' needs a fidelity_note")
    if rubric.scheme_fidelity != "unverified" and rubric.parsed_scheme is None:
        raise ValueError(f"scheme_fidelity {rubric.scheme_fidelity!r} needs a parsed scheme")
    if rubric.scheme_fidelity == "clean" and rubric.parsed_scheme is not None:
        parsed = {point.id for point in rubric.parsed_scheme.answer_points}
        missing = sorted(point.id for point in rubric.points if point.id not in parsed)
        if missing:
            raise ValueError(f"scheme_fidelity 'clean' but parsed scheme lacks {missing}")
        _check_clean_everywhere(rubric, rubric.parsed_scheme)


def _reachable_award_sets(rubric: Rubric) -> Iterable[set[str]]:
    """Every point set :func:`_branch` can award: what some response can earn.

    A chosen point has its ``depends_on`` chosen or is implied by a chosen point, and a
    chosen point's ``implies`` are chosen too (the fixpoint's two rules).
    """
    ids = [point.id for point in rubric.points]
    if len(ids) > _MAX_CLEAN_POINTS:
        raise ValueError(
            f"scheme_fidelity 'clean' cannot be verified over more than {_MAX_CLEAN_POINTS} points"
        )
    implied_by: dict[str, set[str]] = {pid: set() for pid in ids}
    for point in rubric.points:
        for implied in point.implies:
            implied_by[implied].add(point.id)
    needs = [(point.id, {*point.depends_on}, {*point.implies}) for point in rubric.points]
    for mask in range(1 << len(ids)):
        chosen = {pid for bit, pid in enumerate(ids) if mask >> bit & 1}
        if all(
            (deps <= chosen or implied_by[pid] & chosen) and implied <= chosen
            for pid, deps, implied in needs
            if pid in chosen
        ):
            yield chosen


def _unclamped(root: ScoringNode, maximum: int) -> ScoringNode:
    """A root sum whose cap is the leaf's maximum, which the evaluator's own clamp already is."""
    if isinstance(root, ScoringSum) and root.cap == maximum:
        return ScoringSum(kind="sum", children=root.children)
    return root


def _same_rule(rubric: Rubric, parsed: ParsedScheme) -> bool:
    """The parsed leaf's rule and the rubric's main scheme are one tree: same ids, marks, caps.

    Equal trees score every point set alike, so ``clean`` holds without enumerating them. Only
    a leaf with no special case qualifies: the parsed rule would have to name SC points too.
    """
    built = _compiled(rubric)
    if parsed.scoring_rule is None or built.main is None or _special(rubric):
        return False
    if built.maximum != parsed.marks:
        return False
    theirs = {point.id: point.marks for point in parsed.answer_points if point.marks > 0}
    ours = rule_signature(
        _unclamped(built.main.root, built.maximum), with_ids=True, marks=built.values
    )
    return ours == rule_signature(
        _unclamped(parsed.scoring_rule.root, parsed.marks), with_ids=True, marks=theirs
    )


def _check_clean_everywhere(rubric: Rubric, parsed: ParsedScheme) -> None:
    if _same_rule(rubric, parsed):
        return
    for chosen in _reachable_award_sets(rubric):
        awards = {point.id: point.id in chosen for point in rubric.points}
        settled, _ = _settle_special(rubric, awards, dict.fromkeys(awards, ""))
        official, scheme = _official(rubric, chosen), _scheme_marks(parsed, settled)
        if official != scheme:
            raise ValueError(
                f"scheme_fidelity 'clean' is false: earning {sorted(chosen)} gives official "
                f"{official} but parsed scheme {scheme}"
            )


# --------------------------------------------------------------------------- response spec


class _Ref(_Model):
    block: StrictInt = Field(ge=0)
    line: StrictInt = Field(ge=0)


class Strike(_Ref):
    replaced_by: _Ref | None = None


_ANSWER_REGIONS = frozenset({"answer", "unit_line"})
_DRAWING_REGIONS = frozenset({"grid", "diagram"})
_DRAWN = "\x00drawn"
"""Row 0 of a grid or diagram block, so a strike can name the drawing itself."""


class CellEntry(BaseModel):
    """The text written in one table cell, by the cell's place in the table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    row: StrictInt = Field(ge=0)
    col: StrictInt = Field(ge=0)
    text: str


class Block(BaseModel):
    """One region the renderer fills: text lines, a table, or a measured drawing."""

    model_config = ConfigDict(extra="allow", frozen=True)

    region: Literal["working", "answer", "unit_line", "table", "grid", "diagram"]
    lines: list[str] | None = None
    text: str | None = None
    printed_unit: str | None = None
    label: str | None = None
    measures: dict[str, StrictInt | StrictFloat] | None = None
    """Criterion measurements from the renderer's own geometry (never from pixels)."""
    cells: list[CellEntry] | None = None
    """A table's filled cells, each at its ``(row, col)``; ``lines`` are then their texts."""

    @model_validator(mode="before")
    @classmethod
    def _lines_from_cells(cls, data: object) -> object:
        """A table given by its cells needs no ``lines``: they are the cells' texts, in order."""
        if isinstance(data, dict) and data.get("cells") is not None and data.get("lines") is None:
            cells = data["cells"]
            if isinstance(cells, list) and all(isinstance(c, dict) and "text" in c for c in cells):
                return {**data, "lines": [c["text"] for c in cells]}
        return data

    @model_validator(mode="after")
    def _shape(self) -> Block:
        region = self.region
        if self.cells is not None:
            if region != "table":
                raise ValueError(f"a {region} block takes no cells")
            places = [(cell.row, cell.col) for cell in self.cells]
            twice = next((p for p in places if places.count(p) > 1), None)
            if twice is not None:
                raise ValueError(f"cell {twice} is written twice")
            if self.lines != [cell.text for cell in self.cells]:
                raise ValueError("a table block's lines must be its cells' texts, in order")
        if any(not math.isfinite(v) for v in (self.measures or {}).values()):
            raise ValueError(f"a {region} block has a non-finite measure")
        drawn = region in _DRAWING_REGIONS or region == "table"
        if not drawn and (self.measures is not None or self.label is not None):
            raise ValueError(f"a {region} block takes no measures or label")
        if region in ("working", "table"):
            if self.lines is None or self.text is not None or self.printed_unit is not None:
                raise ValueError(f"a {region} block holds lines only")
        elif region in _DRAWING_REGIONS:
            if not self.measures or self.text is not None:
                raise ValueError(f"a {region} block holds measures and optional label lines")
            if self.printed_unit is not None:
                raise ValueError(f"a {region} block takes no printed_unit")
        elif self.text is None or self.lines is not None:
            raise ValueError(f"a {region} block holds text only")
        return self

    def rows(self) -> list[str]:
        if self.region in _DRAWING_REGIONS:  # row 0 is the drawing, then text written on it
            return [_DRAWN, *(self.lines or [])]
        return list(self.lines) if self.lines is not None else (self.text or "").split("\n")


class ResponseSpec(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True, populate_by_name=True)

    leaf_id: str
    response_class: str = Field(alias="class")
    blocks: list[Block] = Field(default_factory=list)
    strikes: list[Strike] = Field(default_factory=list)
    ambiguous: StrictBool = False
    source: str | None = None
    llm: dict[str, Any] | None = None


@dataclass(frozen=True)
class _Line:
    region: str
    text: str
    raw: str
    printed_unit: str | None
    order: int
    """Position in spec order (blocks, then lines), so "later working" is decidable."""
    block: int
    cell: tuple[int, int] | None = None
    """The table cell this line was written in, for a line of a block with ``cells``."""


def _counted_lines(spec: ResponseSpec, *, per_slot: bool) -> tuple[list[_Line], bool]:
    """The lines that still count, and whether any strike was a correction (was replaced).

    A struck answer line replaced by a working line hands that line its place: it becomes
    a line of the struck answer block, so ``28`` struck and corrected to ``= 24`` in the
    working reads as the final answer ``= 24``. With ``per_slot`` each answer block is its
    own answer: a struck line is superseded only by another line written in its own block.
    """
    rows = [block.rows() for block in spec.blocks]

    def where(ref: _Ref) -> tuple[int, int]:
        if ref.block >= len(rows) or ref.line >= len(rows[ref.block]):
            raise ValueError(f"strike reference block {ref.block} line {ref.line} names no line")
        return ref.block, ref.line

    struck: dict[tuple[int, int], Strike] = {where(strike): strike for strike in spec.strikes}
    moved: dict[tuple[int, int], int] = {}  # working line -> the answer block it now belongs to
    for key, strike in struck.items():
        if strike.replaced_by is not None:
            replacement = where(strike.replaced_by)
            if replacement == key or replacement in struck:
                raise ValueError("strike replaced_by must name a different, unstruck line")
            if _is_blank(rows[replacement[0]][replacement[1]]):
                raise ValueError("strike replaced_by names a blank line")
            if (
                spec.blocks[key[0]].region in _ANSWER_REGIONS
                and spec.blocks[replacement[0]].region == "working"
            ):
                moved.setdefault(replacement, key[0])
    written_in = {
        b: any(not _is_blank(text) and (b, i) not in struck for i, text in enumerate(rows[b]))
        for b, block in enumerate(spec.blocks)
        if block.region in _ANSWER_REGIONS
    }
    answer_written = any(written_in.values())
    counted: list[_Line] = []
    corrected = False
    for b, block in enumerate(spec.blocks):
        for i, raw in enumerate(rows[b]):
            strike = struck.get((b, i))
            superseded = written_in.get(b, False) if per_slot else answer_written
            replaced = strike is not None and (
                strike.replaced_by is not None or (block.region in _ANSWER_REGIONS and superseded)
            )
            if replaced:
                corrected = True
                continue
            home = moved.get((b, i), b)
            role = spec.blocks[home]
            at = None if block.cells is None else (block.cells[i].row, block.cells[i].col)
            counted.append(
                _Line(role.region, _normalise(raw), raw, role.printed_unit, len(counted), home, at)
            )
    return counted, corrected


@dataclass(frozen=True)
class _Content:
    """What the response shows once strikes are settled: text by role, and drawings."""

    answers: list[_Line]
    slots: list[list[_Line]]
    """``answers`` split by answer block, in spec order; a blank block is an empty slot."""
    working: list[_Line]
    tables: list[_Line]
    """Evidence-only text: table cells and labels written on a drawing (never final answers)."""
    cells: dict[tuple[int, int], list[_Line]]
    """The counted text of each table cell that was written in, by ``(row, col)``."""
    drawn: list[Block]
    """Counted grid and diagram blocks."""
    measured: list[Block]
    """Every counted block that carries measures: drawings plus measured tables."""
    corrected: bool
    """Some strike was replaced: crossed out and then corrected."""


def _cells_of(text: Sequence[_Line]) -> dict[tuple[int, int], list[_Line]]:
    cells: dict[tuple[int, int], list[_Line]] = {}
    for line in text:
        if line.cell is not None:
            cells.setdefault(line.cell, []).append(line)
    return cells


def _content(spec: ResponseSpec, *, per_slot: bool = False, show_that: bool = False) -> _Content:
    counted, corrected = _counted_lines(spec, per_slot=per_slot)
    text = [line for line in counted if line.raw != _DRAWN and not _is_blank(line.text)]
    slot_of = {
        b: k
        for k, b in enumerate(
            b for b, block in enumerate(spec.blocks) if block.region in _ANSWER_REGIONS
        )
    }
    slots: list[list[_Line]] = [[] for _ in slot_of]
    for line in text:
        if line.region in _ANSWER_REGIONS:
            slots[slot_of[line.block]].append(line)
    drawn = [spec.blocks[line.block] for line in counted if line.raw == _DRAWN]
    tables = [block for block in spec.blocks if block.region == "table" and block.measures]
    answers = [line for line in text if line.region in _ANSWER_REGIONS]
    working = [line for line in text if line.region == "working"]
    if not answers and working and (show_that or _line_value(working[-1].text) is not None):
        # The answer line is blank or absent: the last working line is the final answer (slot 0).
        home = next(
            (b for b, block in enumerate(spec.blocks) if block.region in _ANSWER_REGIONS), None
        )
        last = working[-1]
        role = None if home is None else spec.blocks[home]
        promoted = _Line(
            "answer" if role is None else role.region,
            last.text,
            last.raw,
            None if role is None else role.printed_unit,
            last.order,
            last.block if home is None else home,
        )
        answers = [promoted]
        slots = [[promoted], *slots[1:]]
    return _Content(
        answers=answers,
        slots=slots,
        working=working,
        tables=[line for line in text if line.region == "table" or line.region in _DRAWING_REGIONS],
        cells=_cells_of(text),
        drawn=drawn,
        measured=[*drawn, *tables],
        corrected=corrected,
    )


# --------------------------------------------------------------------------- evaluation


@dataclass(frozen=True)
class AwardResult:
    leaf_id: str
    awards: dict[str, bool]
    reasons: dict[str, str]
    official_marks: int
    scheme_marks: int | None
    scheme_fidelity: str
    blank: bool
    crossed_out: bool
    """Some strike was replaced (crossed out then corrected); an unreplaced strike is not one."""
    canonical_answer: str
    canonical_working: str
    final_value: Fraction | None
    """The single numeric final answer, or None when blank, non-numeric or conflicting."""
    final_text: str | None
    ft_from: str | None
    ft_value: Fraction | None
    ft_text: str | None


@dataclass(frozen=True)
class _Goal:
    value: Any = None
    low: Fraction | None = None
    high: Fraction | None = None
    tol: Fraction = Fraction(0)
    blocked: str | None = None
    low_open: bool = False
    high_open: bool = False
    awrt: str | None = None
    """The authored "answers which round to" figure, when this goal is one."""
    places: int = 0
    """Decimal places an awrt answer must show."""

    def accepts(self, candidate: Fraction) -> bool:
        if self.blocked is not None:
            return False
        if self.low is not None and self.high is not None:
            above = candidate > self.low if self.low_open else candidate >= self.low
            below = candidate < self.high if self.high_open else candidate <= self.high
            return above and below
        return bool(sympy.Abs(_sym(candidate) - self.value) <= _sym(self.tol))

    def describe(self) -> str:
        if self.awrt is not None:
            return f"awrt {self.awrt}"
        if self.low is not None:
            return f"[{self.low}, {self.high}]"
        return f"{self.value}±{self.tol}" if self.tol else f"exactly {self.value}"


def _typed_goal(target: Target, *, cao: bool) -> _Goal:
    if target.awrt is not None:
        centre = _fraction(target.awrt)
        places = len(target.awrt.partition(".")[2])
        half = Fraction(1, 2) / 10**places
        below = centre < 0  # the half-open interval mirrors below zero
        return _Goal(
            low=centre - half,
            high=centre + half,
            low_open=below,
            high_open=not below,
            awrt=target.awrt,
            places=places,
        )
    if target.range is not None:
        return _Goal(low=_fraction(target.range[0]), high=_fraction(target.range[1]))
    tol = Fraction(0) if cao or target.tol_abs is None else _fraction(target.tol_abs)
    return _Goal(value=_sym(_fraction(target.value)), tol=tol)


def _currency_ok(symbol: str, units: set[str]) -> bool:
    """A currency symbol suits only a target whose unit names that currency.

    A stray unit is refused whatever it is (``24 cm`` against a unit-less target), so the
    symbol is too; an author who wants money accepted lists a currency ``unit``.
    """
    words = _CURRENCIES[symbol]
    return any(word in unit.lower() for unit in units for word in words)


_ASSIGNMENT = re.compile(r"(?<![<>!])=")
"""An ``=`` that states equality, not part of ``<=``, ``>=`` or ``!=``."""


def _worked_line(parsed: _Parsed, working: Sequence[_Line]) -> _Parsed | None:
    """The last working line whose final ``= value unit`` segment states the answer's value.

    ``a = 17 / 3 = 5.7 m/s²`` is read as ``5.7 m/s²``; a line with no ``=`` is read whole.
    """
    for line in reversed(working):
        worked = _parse_value(_ASSIGNMENT.split(line.text)[-1])
        if worked is not None and worked.value == parsed.value:
            return worked
    return None


_SI_PREFIXES = frozenset(
    {"Y", "Z", "E", "P", "T", "G", "M", "k", "h", "da", "d", "c", "m"}
    | {"\N{MICRO SIGN}", "\N{GREEK SMALL LETTER MU}", "u", "n", "p", "f", "a", "z", "y"}
)
_SI_BASES = frozenset(
    {"m", "g", "s", "A", "K", "mol", "cd", "Hz", "N", "Pa", "J", "W", "C", "V", "F", "S"}
    | {"\N{OHM SIGN}", "\N{GREEK CAPITAL LETTER OMEGA}", "Wb", "T", "H", "lm", "lx", "Bq", "Gy"}
    | {"Sv", "eV", "L", "l", "min", "h", "\N{DEGREE SIGN}C", "%"}
)
_UNIT_WORD = re.compile(r"[A-Za-z\N{MICRO SIGN}\N{GREEK SMALL LETTER MU}\N{OHM SIGN}Ω°]+")


def _scaled(token: str) -> set[tuple[str | None, str]]:
    """Every way a unit symbol reads as an SI ``(prefix, base)``; case-sensitive."""
    found: set[tuple[str | None, str]] = {(None, token)} if token in _SI_BASES else set()
    found |= {
        (prefix, token[len(prefix) :])
        for prefix in _SI_PREFIXES
        if token.startswith(prefix) and token[len(prefix) :] in _SI_BASES
    }
    return found


def _rescales(written: str, accepted: str) -> bool:
    """Two symbols that differ only in case are one base under different SI prefixes.

    ``mW`` and ``MW``, ``mm`` and ``Mm``, ``pF`` and ``PF`` are different units, so a student
    who writes one for the other is wrong, not careless with the case.
    """
    return any(
        base == other and prefix != scale
        for prefix, base in _scaled(written)
        for scale, other in _scaled(accepted)
    )


def _casefold_pairs(written: str, accepted: str) -> bool:
    """Equal but for case, and no symbol changes an SI prefix (``mW`` is not ``MW``)."""
    if written.casefold() != accepted.casefold():
        return False
    pairs = list(zip(_UNIT_WORD.findall(written), _UNIT_WORD.findall(accepted), strict=False))
    return not any(a != b and _rescales(a, b) for a, b in pairs)


def _by_casefold(key: units.UnitKey) -> units.UnitKey:
    return tuple(sorted(key, key=lambda factor: (factor[0].casefold(), factor[0])))


def _same_structure(written: str, accepted: str) -> bool:
    """Both units parse (:func:`units.unit_key`) and have the same factors, case aside.

    ``mol dm⁻³`` is ``mol/dm³``; ``MOL/DM3`` too (case only), but ``MW/m²`` is not ``mW/m²``.
    """
    first, second = units.unit_key(written), units.unit_key(accepted)
    if first is None or second is None:
        return False
    if first == second:
        return True
    first, second = _by_casefold(first), _by_casefold(second)
    return len(first) == len(second) and all(
        power == other_power
        and symbol.casefold() == other.casefold()
        and (symbol == other or not _rescales(symbol, other))
        for (symbol, power), (other, other_power) in zip(first, second, strict=True)
    )


def _same_unit(written: str, accepted: str) -> bool:
    """The written unit is the accepted one, or differs from it only by a harmless case error.

    The 0625 schemes accept "incorrect use of upper-case and lower-case symbols, e.g. pA for Pa",
    but not a changed SI prefix (``MW`` for ``mW``), which is another unit. A unit written in a
    form nobody listed (``mol dm⁻³`` for ``mol/dm³``) is the accepted one when both read as the
    same symbols and exponents; no conversion is made between different units.
    """
    return (
        written == accepted
        or _casefold_pairs(written, accepted)
        or _same_structure(written, accepted)
    )


def _in_units(unit: str, units: Iterable[str]) -> bool:
    """A written unit is one of the accepted units, allowing a case error that changes no prefix."""
    return any(_same_unit(unit, accepted) for accepted in units)


def _unit_ok(
    target: Target,
    rest: str,
    printed: str | None,
    currency: str | None = None,
    worked: _Parsed | None = None,
) -> tuple[bool, str]:
    """Whether the unit written with a value suits the target.

    A bare value with no printed unit is also accepted when ``worked`` (the last working line
    stating the same value) carries a suitable unit. A unit on the answer line, right or wrong,
    is never replaced by one from the working. A case error in the unit symbols is forgiven
    (``M/S`` for ``m/s``): the 0625 schemes accept "incorrect use of upper-case and lower-case
    symbols", unless the case changes an SI prefix (``MW`` for ``mW``).
    """
    units = {_normalise(unit) for unit in (target.unit, *target.unit_aliases) if unit}
    if currency is not None and not _currency_ok(currency, units):
        return False, f"currency {currency!r} not accepted"
    if rest:
        return (True, "") if _in_units(rest, units) else (False, f"unit {rest!r} not accepted")
    if currency is not None:  # the symbol supplies the unit
        return True, ""
    if target.unit is None or not target.unit_required:
        return True, ""
    if printed is not None and _normalise(printed):
        ok = _in_units(_normalise(printed), units)
        return (True, "") if ok else (False, "required unit missing")
    if worked is not None and (
        _currency_ok(worked.currency, units)
        if worked.currency is not None
        else bool(worked.rest) and _in_units(worked.rest, units)
    ):
        return True, ""
    return False, "required unit missing"


def _nfww(rubric: Rubric, goal: _Goal, working: list[_Line]) -> str | None:
    wrong = {_normalise(text) for text in rubric.wrong_work_any}
    hits = [i for i, line in enumerate(working) if line.text in wrong]
    if not hits:
        return None
    if rubric.flags.isw:
        first_right = next(
            (
                i
                for i, line in enumerate(working)
                if (value := _line_value(line.text)) is not None and goal.accepts(value)
            ),
            None,
        )
        if first_right is not None and min(hits) > first_right:
            return None
    return f"nfww: wrong working {working[hits[0]].raw.strip()!r}"


def _spoiled(goal: _Goal, answers: list[_Line], working: list[_Line]) -> str | None:
    """Without isw, a wrong value stated in working after the answer spoils it."""
    first = min(line.order for line in answers)
    for line in working:
        value = _line_value(line.text) if line.order > first else None
        if value is not None and not goal.accepts(value):
            return f"no isw: later working {line.raw.strip()!r} spoils the answer"
    return None


def _value_status(
    rubric: Rubric, point: Point, goal: _Goal, answers: list[_Line], working: list[_Line]
) -> tuple[bool, str]:
    if goal.blocked is not None:
        return False, goal.blocked
    if point.target is None:
        raise ValueError(f"point {point.id!r} has no target")
    numeric = [
        (line, parsed) for line in answers if (parsed := _answer_value(line.text, point.target))
    ]
    if not numeric:
        return False, "no numeric final answer"
    verdicts = {goal.accepts(parsed.value) for _, parsed in numeric}
    if verdicts == {True, False}:  # a right and a wrong value offered together
        shown = ", ".join(parsed.text for _, parsed in numeric)
        return False, f"contradiction: answers {shown} offered together"
    for line, parsed in numeric:
        if not goal.accepts(parsed.value):
            return False, f"value {parsed.text} outside {goal.describe()}"
        if goal.awrt is not None and parsed.places is not None and parsed.places < goal.places:
            return False, f"awrt: {parsed.text} shows fewer than {goal.places} decimal places"
        if rubric.flags.cao and parsed.unsimplified:
            return False, f"cao: {parsed.text} is not in its simplest form"
        ok, why = _unit_ok(
            point.target,
            parsed.rest,
            line.printed_unit,
            parsed.currency,
            _worked_line(parsed, working),
        )
        if not ok:
            return False, why
    if rubric.flags.nfww and (why := _nfww(rubric, goal, working)):
        return False, why
    if not rubric.flags.isw and (why := _spoiled(goal, answers, working)):
        return False, why
    return True, f"value {numeric[0][1].text} within {goal.describe()}"


def _fill(template: str, display: Mapping[str, str]) -> str:
    return _normalise(_PLACEHOLDER.sub(lambda match: display[match[1]], template))


def _criteria_status(point: Point, measured: Sequence[Block]) -> tuple[bool, str]:
    """Every criterion holds on every counted drawing that measured it (and one did)."""
    for criterion in point.criteria:
        values = [
            block.measures[criterion.measure]
            for block in measured
            if block.measures is not None
            and criterion.measure in block.measures
            and (criterion.label is None or block.label == criterion.label)
        ]
        if not values:
            return False, f"{criterion.measure} not drawn"
        low = None if criterion.min is None else _fraction(criterion.min)
        high = None if criterion.max is None else _fraction(criterion.max)
        for value in values:
            exact = _fraction(value)
            if (low is not None and exact < low) or (high is not None and exact > high):
                return False, f"{criterion.measure} = {value} outside {criterion.describe()}"
    return True, "criteria met: " + "; ".join(c.describe() for c in point.criteria)


def _cell_status(
    point: Point,
    cell: tuple[int, int],
    cells: Mapping[tuple[int, int], list[_Line]],
    display: Mapping[str, str],
) -> tuple[bool, str]:
    """The point's evidence must be what is written in its own table cell, and nowhere else.

    A chem point reads the cell's lines as chemistry (a respelled formula or equation counts).
    """
    where = f"cell ({cell[0]}, {cell[1]})"
    lines = cells.get(cell, [])
    if not lines:
        return False, f"nothing written in {where}"
    texts = {line.text for line in lines}
    found = next((e for e in point.evidence_any if _seen(point, e, display, texts)), None)
    if found is None:
        return False, f"evidence not written in {where}"
    against = next((c for c in point.contradicts_any if _seen(point, c, display, texts)), None)
    if against is not None:
        return False, f"contradicted by {_fill(against, display)!r} in {where}"
    return True, f"evidence {_fill(found, display)!r} in {where}"


def _slot_evidence(
    point: Point, content: _Content, display: Mapping[str, str]
) -> tuple[str | None, str | None]:
    """``(matching form, None)`` when the point's answer block is exactly its evidence.

    Slotted evidence is the final answer in one block, so every non-blank line written there
    must be one of its forms: ``14x - 22`` then ``14x - 20`` in the block is a spoilt answer.
    """
    slot = point.slot
    if slot is None or slot >= len(content.slots) or not content.slots[slot]:
        return None, f"nothing written in answer slot {slot}"
    forms = {_fill(form, display): form for form in point.evidence_any}
    texts = [line.text for line in content.slots[slot]]
    found = next((forms[text] for text in texts if text in forms), None)
    if found is None:
        return None, f"evidence not written in answer slot {slot}"
    stray = next((text for text in texts if text not in forms), None)
    if stray is not None:
        return None, f"contradiction: {stray!r} also written in answer slot {slot}"
    return found, None


def _seen(point: Point, form: str, display: Mapping[str, str], written: set[str]) -> bool:
    """The evidence form is written as a whole line (a chem point reads it as chemistry)."""
    filled = _fill(form, display)
    if point.chem is None:
        return filled in written
    return any(chem.matches(line, filled, point.chem) for line in written)


def _first_right_order(
    point: Point, goal: _Goal, answers: Sequence[_Line], working: Sequence[_Line]
) -> int | None:
    """Where a line first states a value the point's goal accepts, in answers or working.

    The same cut-off ``_nfww`` uses for ``isw``, widened to the answer lines the point read.
    """
    target = point.target
    if target is None:
        return None
    orders = [
        line.order
        for line in answers
        if (parsed := _answer_value(line.text, target)) and goal.accepts(parsed.value)
    ]
    orders += [
        line.order
        for line in working
        if (value := _line_value(line.text)) is not None and goal.accepts(value)
    ]
    return min(orders, default=None)


def _point_answers(point: Point, content: _Content) -> list[_Line]:
    if point.slot is None:
        return content.answers
    return content.slots[point.slot] if point.slot < len(content.slots) else []


def _deny_cso(
    rubric: Rubric,
    awarded: dict[str, bool],
    why: dict[str, str],
    content: _Content,
    goals: Mapping[str, _Goal],
) -> None:
    """Take back every cso A that the leaf's working or its other marks do not support.

    A cso point stays only when every other positive, non-SC mark is awarded (an ``after_zero``
    point is a fallback, not part of the solution) and no ``wrong_work_any`` line is written.
    Under ``isw`` a wrong line written after the point's correct answer no longer counts; wrong
    working before it, or any wrong working without ``isw``, still does. It is decided on the
    fixpoint's result, so no cso point can deny another.
    """
    held = [point for point in rubric.points if point.cso and awarded[point.id]]
    if not held:
        return
    solution = {
        point.id
        for point in rubric.points
        if point.value > 0 and point.kind != "SC" and not point.after_zero
    }
    wrong = {_normalise(text) for text in rubric.wrong_work_any}
    wrong_lines = [line for line in content.working if line.text in wrong]
    settled = dict(awarded)
    for point in held:
        missing = sorted(pid for pid in solution - {point.id} if not settled[pid])
        counted = wrong_lines
        if rubric.flags.isw and counted:
            cutoff = _first_right_order(
                point, goals[point.id], _point_answers(point, content), content.working
            )
            if cutoff is not None:
                counted = [line for line in counted if line.order < cutoff]
        if missing:
            reason = f"cso: {', '.join(missing)} not awarded"
        elif counted:
            reason = f"cso: wrong working {counted[0].raw.strip()!r}"
        else:
            continue
        awarded[point.id] = False
        why[point.id] = f"{why[point.id]}; {reason}"


def _branch(
    rubric: Rubric,
    content: _Content,
    display: Mapping[str, str],
    goals: Mapping[str, _Goal],
) -> tuple[dict[str, bool], dict[str, str]]:
    answers, working = content.answers, content.working
    written = {line.text for line in (*working, *answers, *content.tables)}
    base: dict[str, bool] = {}
    why: dict[str, str] = {}
    for point in rubric.points:
        if point.target is not None:
            lines = answers
            if point.slot is not None:
                lines = content.slots[point.slot] if point.slot < len(content.slots) else []
                if not lines:
                    base[point.id] = False
                    why[point.id] = f"nothing written in answer slot {point.slot}"
                    continue
            base[point.id], why[point.id] = _value_status(
                rubric, point, goals[point.id], lines, working
            )
            continue
        if point.criteria:
            base[point.id], why[point.id] = _criteria_status(point, content.measured)
            continue
        if point.cell is not None:
            base[point.id], why[point.id] = _cell_status(point, point.cell, content.cells, display)
            continue
        slot_why = None
        if point.slot is not None and point.evidence_any:
            found, slot_why = _slot_evidence(point, content, display)
        else:
            found = next((e for e in point.evidence_any if _seen(point, e, display, written)), None)
        against = next(
            (c for c in point.contradicts_any if _seen(point, c, display, written)), None
        )
        if not point.evidence_any:
            base[point.id], why[point.id] = True, "no own evidence required"
        elif found is None:
            base[point.id], why[point.id] = False, slot_why or "evidence not written"
        elif against is not None:
            base[point.id], why[point.id] = False, f"contradicted by {_fill(against, display)!r}"
        else:
            base[point.id], why[point.id] = True, f"evidence {_fill(found, display)!r}"
    for pid, reason in _first_n_denied(rubric, answers, display).items():
        if base[pid]:
            base[pid], why[pid] = False, reason
    implied_by: dict[str, list[str]] = {}
    for point in rubric.points:
        for implied in point.implies:
            implied_by.setdefault(implied, []).append(point.id)
    awarded = dict.fromkeys(base, False)
    changed = True
    while changed:  # least fixpoint: every rule is monotone in the other awards
        changed = False
        for point in rubric.points:
            gate = all(awarded[need] for need in point.depends_on)
            via = next((src for src in implied_by.get(point.id, []) if awarded[src]), None)
            new = (base[point.id] and gate) or via is not None
            if new != awarded[point.id]:
                awarded[point.id], changed = new, True
                if via is not None and not (base[point.id] and gate):
                    why[point.id] = f"implied by {via}"
    for point in rubric.points:
        missing = [need for need in point.depends_on if not awarded[need]]
        if base[point.id] and missing and not awarded[point.id]:
            why[point.id] = f"{why[point.id]}; needs {', '.join(missing)} (not awarded)"
    _deny_cso(rubric, awarded, why, content, goals)
    return awarded, why


def _responses(count: int, joins: Sequence[Sequence[int]]) -> list[list[int]]:
    """Lines ``0..count-1`` as responses in order; the lines of each join are one response."""
    parent = list(range(count))

    def find(i: int) -> int:
        while parent[i] != i:
            i = parent[i]
        return i

    for join in joins:
        for i in join:
            low, high = sorted((find(i), find(join[0])))
            parent[high] = low  # the root is the earliest line
    found: dict[int, list[int]] = {}
    for i in range(count):
        found.setdefault(find(i), []).append(i)
    return [found[root] for root in sorted(found)]


def _is_form(point: Point, line: str, forms: Iterable[str]) -> bool:
    """The line is one of the point's filled forms; a chem point reads it as chemistry."""
    if point.chem is None:
        return line in forms
    return any(chem.matches(line, form, point.chem) for form in forms)


def _first_n_denied(
    rubric: Rubric, answers: Sequence[_Line], display: Mapping[str, str]
) -> dict[str, str]:
    """Per ``first_n`` group, the members with no evidence among its first n responses, and why.

    A chem member's evidence and contradiction lines are matched as formulae or equations, a plain
    member's as whole lines; ``ignore_any`` lines are always whole lines.
    The responses are the answer lines in order, minus the group's ``ignore_any`` lines. A
    member's evidence line and its ``contradicts_any`` lines merge into one incorrect response at
    the earliest of them (Cambridge: two contradicting responses are a single incorrect one,
    wherever they fall). Every other line is a response: a member's, or an incorrect one that
    still counts towards n. A member earns only through a response within the first n, so
    evidence in the working band, or after n, earns nothing.
    """
    by_id = {point.id: point for point in rubric.points}
    denied: dict[str, str] = {}
    for group in rubric.groups:
        if group.kind != "first_n":
            continue
        ignored = {_fill(text, display) for text in group.ignore_any}
        lines = [line.text for line in answers if line.text not in ignored]

        def written(texts: Iterable[str]) -> set[str]:
            return {_fill(text, display) for text in texts}

        forms = {m: written(by_id[m].evidence_any) for m in group.members}
        against = {m: written(by_id[m].contradicts_any) for m in group.members}
        owner = [
            next((m for m in group.members if _is_form(by_id[m], text, forms[m])), None)
            for text in lines
        ]
        joins = []
        for member in group.members:
            right = [i for i, who in enumerate(owner) if who == member]
            wrong = [
                i for i, text in enumerate(lines) if _is_form(by_id[member], text, against[member])
            ]
            if right and wrong:
                joins.append([*right, *wrong])
        responses = _responses(len(lines), joins)
        credited = {
            owner[response[0]] for response in responses[: group.count] if len(response) == 1
        }
        for member in group.members:
            if member in credited:
                continue
            rank = next(
                (k for k, r in enumerate(responses, 1) if any(owner[i] == member for i in r)), None
            )
            denied[member] = (
                "first_n: evidence is not among the answer lines"
                if rank is None
                else f"first_n: evidence is response {rank}, beyond the first "
                f"{group.count} responses"
            )
    return denied


def _follow_through(
    rubric: Rubric,
    prior_awards: Mapping[str, AwardResult] | None,
    own_display: Mapping[str, str],
    content: _Content,
) -> tuple[dict[str, bool], dict[str, str], AwardResult, dict[str, str]] | None:
    ft, guard = rubric.ft_from, rubric.ft_guard
    if ft is None or guard is None:
        return None
    if prior_awards is None or ft.leaf not in prior_awards:
        raise ValueError(f"ft_from leaf {ft.leaf!r} has no prior award result")
    prior = prior_awards[ft.leaf]
    earlier = prior.final_value
    if (
        earlier is None
        or prior.final_text is None
        or earlier == _fraction(rubric.inputs[ft.symbol])
    ):
        return None
    names = {**_names(rubric.inputs), ft.symbol: _sym(earlier)}
    goals: dict[str, _Goal] = {}
    try:
        if not _truth(guard, names):
            return None
        for point in rubric.points:
            if point.target is None:
                continue
            expression = _binding(rubric, point)
            if expression is None:
                goals[point.id] = _typed_goal(point.target, cao=rubric.flags.cao)
            elif rubric.flags.cao:
                goals[point.id] = _Goal(blocked="cao: no follow-through on the value")
            else:
                tol = (
                    _fraction(point.target.tol_abs)
                    if point.target.tol_abs is not None
                    else Fraction(0)
                )
                goals[point.id] = _Goal(value=_number(expression, names), tol=tol)
    except ValueError:
        return None
    display = {**own_display, ft.symbol: prior.final_text}
    awarded, why = _branch(rubric, content, display, goals)
    return awarded, why, prior, display


def _final_value(answers: list[_Line]) -> tuple[Fraction | None, str | None]:
    numeric = [parsed for line in answers if (parsed := _parse_value(line.text))]
    if len({parsed.value for parsed in numeric}) != 1:
        return None, None
    return numeric[0].value, numeric[0].text


type Signature = tuple[Any, ...]


def _sum_parts(node: ScoringSum, with_ids: bool, marks: Mapping[str, int]) -> list[Signature]:
    parts: list[Signature] = []
    for child in node.children:
        if isinstance(child, ScoringSum) and child.cap is None:
            parts += _sum_parts(child, with_ids, marks)
        else:
            parts.append(_signature(child, with_ids, marks))
    return parts


def _signature(node: ScoringNode, with_ids: bool, marks: Mapping[str, int]) -> Signature:
    def each(children: Iterable[ScoringNode]) -> tuple[Signature, ...]:
        return tuple(sorted((_signature(c, with_ids, marks) for c in children), key=repr))

    if isinstance(node, ScoringPoint):
        return ("point", node.point_id, marks.get(node.point_id)) if with_ids else ("point",)
    if isinstance(node, ScoringSum):
        parts = _sum_parts(node, with_ids, marks)
        if node.cap is None and len(parts) == 1:
            return parts[0]
        return ("sum", node.cap, tuple(sorted(parts, key=repr)))
    if isinstance(node, ScoringBest):
        return ("best", each(node.children))
    if isinstance(node, ScoringCover):
        return ("cover", node.each, node.extra, each(node.children))
    return (
        "penalty",
        node.allowed,
        node.per,
        _signature(node.base, with_ids, marks),
        each(node.extras),
    )


def rule_signature(
    rule: ScoringRule | ScoringNode, *, with_ids: bool, marks: Mapping[str, int] | None = None
) -> Signature:
    """A canonical form of a rule: two rules with one signature score every point set alike.

    A capless sum inside a sum is flattened, a capless sum of one child is its child, and the
    children of every node are sorted. With ``with_ids`` a point keeps its id and its mark from
    ``marks``; without, only the structure (shape and caps) remains.
    """
    node = rule.root if isinstance(rule, ScoringRule) else rule
    return _signature(node, with_ids, marks or {})


def _scheme_marks(parsed: ParsedScheme, awards: Mapping[str, bool]) -> int:
    """Production's arithmetic over the parsed scheme, for the truly earned point ids.

    A parsed leaf with a ``scoring_rule`` is scored by the rule alone, as production does; any
    other leaf by its flag-derived group cap.
    """
    if parsed.scoring_rule is not None:
        point_marks = {point.id: point.marks for point in parsed.answer_points if point.marks > 0}
        earned_ids = {pid for pid, ok in awards.items() if ok}
        return evaluate_scoring_rule(
            parsed.scoring_rule, point_marks, earned_ids, maximum_marks=parsed.marks
        )
    points: list[AnswerPoint] = []
    seen: set[str] = set()
    for point in parsed.answer_points:  # first occurrence wins, as production dedupes
        if point.id not in seen:
            seen.add(point.id)
            points.append(point)
    groups = group_points(points, total=parsed.marks, select_count=parsed.select_count)
    earned = [
        (point.marks, key, cap)
        for point, (key, cap) in zip(points, groups, strict=True)
        if awards.get(point.id, False)
    ]
    return group_capped_points_total(earned, total=parsed.marks)


def _as_rubric(rubric: Rubric | Mapping[str, Any]) -> Rubric:
    return rubric if isinstance(rubric, Rubric) else Rubric.model_validate(dict(rubric))


def _as_spec(spec: ResponseSpec | Mapping[str, Any]) -> ResponseSpec:
    return spec if isinstance(spec, ResponseSpec) else ResponseSpec.model_validate(dict(spec))


def evaluate(
    rubric: Rubric | Mapping[str, Any],
    response_spec: ResponseSpec | Mapping[str, Any],
    prior_awards: Mapping[str, AwardResult] | None = None,
) -> AwardResult:
    """Award every point of one leaf from what the response actually shows."""
    model = _as_rubric(rubric)
    spec = _as_spec(response_spec)
    if spec.leaf_id != model.leaf_id:
        raise ValueError(
            f"response leaf {spec.leaf_id!r} does not match rubric leaf {model.leaf_id!r}"
        )
    content = _content(
        spec,
        per_slot=any(point.slot is not None for point in model.points),
        show_that=model.show_that,
    )
    answers, working = content.answers, content.working
    blank = not (answers or working or content.tables or content.drawn)
    ft_prior: AwardResult | None = None
    if blank:
        awards = {point.id: False for point in model.points}
        reasons = {point.id: "blank response" for point in model.points}
    else:
        display = {name: _display(value) for name, value in model.inputs.items()}
        goals = {
            point.id: _typed_goal(point.target, cao=model.flags.cao)
            for point in model.points
            if point.target is not None
        }
        awards, reasons = _branch(model, content, display, goals)
        ft = _follow_through(model, prior_awards, display, content)
        if ft is not None and _official(model, _earned(ft[0])) > _official(model, _earned(awards)):
            awards, reasons, ft_prior, _ = ft
        awards, reasons = _settle_special(model, awards, reasons)
    official = _official(model, _earned(awards))
    scheme = None if model.parsed_scheme is None else _scheme_marks(model.parsed_scheme, awards)
    if model.scheme_fidelity == "clean" and scheme != official:
        raise ValueError(
            f"scheme_fidelity 'clean' is false here: parsed scheme gives {scheme}, "
            f"official {official}"
        )
    final_value, final_text = _final_value(answers)
    return AwardResult(
        leaf_id=model.leaf_id,
        awards=awards,
        reasons=reasons,
        official_marks=official,
        scheme_marks=scheme,
        scheme_fidelity=model.scheme_fidelity,
        blank=blank,
        crossed_out=content.corrected,
        canonical_answer="\n".join(line.raw.strip() for line in answers),
        canonical_working="\n".join(line.raw.strip() for line in (*working, *content.tables)),
        final_value=final_value,
        final_text=final_text,
        ft_from=model.ft_from.leaf if ft_prior is not None and model.ft_from else None,
        ft_value=ft_prior.final_value if ft_prior is not None else None,
        ft_text=ft_prior.final_text if ft_prior is not None else None,
    )


def _guard_after_zero(
    rubric: Rubric, awards: dict[str, bool], reasons: dict[str, str]
) -> tuple[dict[str, bool], dict[str, str]]:
    """Withhold every ``after_zero`` point unless the rest of the leaf earned no mark at all."""
    guarded = {point.id for point in rubric.points if point.after_zero}
    if not any(awards[pid] for pid in guarded):
        return awards, reasons
    others = [pid for pid in _earned(awards) if pid not in guarded]
    marks = _official(rubric, others)
    if marks == 0:
        return awards, reasons
    awards, reasons = dict(awards), dict(reasons)
    for pid in guarded:
        if awards[pid]:
            awards[pid] = False
            reasons[pid] = f"{reasons[pid]}; withheld: the leaf's other points earned {marks}"
    return awards, reasons


def _settle_special(
    rubric: Rubric, awards: dict[str, bool], reasons: dict[str, str]
) -> tuple[dict[str, bool], dict[str, str]]:
    """Keep only the side that counts: the main scheme, or the special case if it earns more."""
    awards, reasons = _guard_after_zero(rubric, awards, reasons)
    special = _special(rubric)
    if not any(awards[pid] for pid in special):
        return awards, reasons
    main, case = _sides(rubric, _earned(awards))
    if case > main:
        drop, why = (
            (pid for pid in awards if pid not in special),
            (f"main scheme not used: the special case earns {case} > {main}"),
        )
    else:
        drop, why = iter(special), f"special case not used: the main scheme earns {main}"
    awards, reasons = dict(awards), dict(reasons)
    for pid in drop:
        if awards[pid]:
            awards[pid], reasons[pid] = False, f"{reasons[pid]}; {why}"
    return awards, reasons


def _earned(awards: Mapping[str, bool]) -> list[str]:
    return [pid for pid, ok in awards.items() if ok]


def award(
    rubric: Rubric | Mapping[str, Any],
    response_spec: ResponseSpec | Mapping[str, Any],
    prior_awards: Mapping[str, AwardResult] | None = None,
) -> dict[str, bool]:
    """``{point_id: awarded}`` for one leaf (plan §3.2)."""
    return dict(evaluate(rubric, response_spec, prior_awards).awards)


def _sha256(data: object) -> str:
    text = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def truth_row(
    rubric: Rubric | Mapping[str, Any],
    response_spec: ResponseSpec | Mapping[str, Any],
    prior_awards: Mapping[str, AwardResult] | None = None,
    *,
    paper_id: str,
    page: int,
    render: Mapping[str, Any],
) -> dict[str, Any]:
    """One ``truth/<stem>.jsonl`` row (plan §7), written only from :func:`evaluate`."""
    model = _as_rubric(rubric)
    spec = _as_spec(response_spec)
    result = evaluate(model, spec, prior_awards)
    return {
        "schema": TRUTH_SCHEMA,
        "paper_id": paper_id,
        "leaf_id": model.leaf_id,
        "page": page,
        "tariff": model.tariff,
        "official_marks": result.official_marks,
        "scheme_marks": result.scheme_marks,
        "scheme_fidelity": model.scheme_fidelity,
        "fidelity_note": model.fidelity_note,
        "points": [
            {
                "point_id": point.id,
                "kind": point.kind,
                "awarded": result.awards[point.id],
                "why": result.reasons[point.id],
            }
            for point in model.points
        ],
        "class": spec.response_class,
        "source": spec.source,
        "answer_type": model.answer_type,
        "ft_from": result.ft_from,
        "ft_value": result.ft_text,
        "crossed_out": result.crossed_out,
        "blank": result.blank,
        "canonical_answer": result.canonical_answer,
        "canonical_working": result.canonical_working,
        "llm": spec.llm,
        "ambiguous": model.ambiguous or spec.ambiguous,
        "render": dict(render),
        "rubric_sha256": _sha256(model.model_dump(mode="json")),
        "spec_sha256": _sha256(spec.model_dump(mode="json", by_alias=True)),
    }
