"""Scoring rules for compensation ladders and alternative routes.

A leaf's points are normally added up. Two printed shapes are not additive, and
adding them over-credits a candidate who earns parts of both sides:

* a compensation ladder, ``A3`` / ``(C2)`` / ``(C1)``: one answer, and the
  marks earned for getting part of the way there;
* an alternative route: a second method printed under "OR", "EITHER ... OR"
  or an "alternative route" heading, worth the same marks as what it replaces.

:func:`build_rule` returns the rule tree for such a leaf, built from the
node types of :mod:`lemely.core.scoring_rules`, or ``None`` when the leaf is plainly
additive or its alternatives are already expressed by the point flags. A route
is claimed only when the scheme proves it: it carries the same mark codes, in
the same order, as the marking points it replaces.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

from lemely.core.loose_schemas import MathMarkType
from lemely.core.scoring_rules import (
    ScoringBest,
    ScoringNode,
    ScoringPoint,
    ScoringSum,
    attainable,
)

if TYPE_CHECKING:
    from lemely.core.loose_schemas import AnswerPoint

Node = ScoringNode

PLAIN = ""
BRACKETED = "bracketed"  # the mark is printed in brackets: (C1)
COMPENSATION = "compensation"  # an unbracketed C mark printed after an A mark worth more

_HEADING_RE = re.compile(
    r"^(?:or\s*)?\(?\s*alternative\s+(?:approach|method|route|answer)\b[^\n]{0,60}$",
    re.IGNORECASE,
)
_SCOPE_RE = re.compile(
    r"\b(first|1st|last)\s+(\d+|two|three|four)\s*m\.?\s?p\.?\s?s?\b", re.IGNORECASE
)
_NUMBER_WORDS = {"two": 2, "three": 3, "four": 4}


class UnprovenRouteError(ValueError):
    """A printed alternative route does not match the marking points it replaces."""


@dataclass(frozen=True)
class RouteStart:
    """Where a route begins among a leaf's points.

    ``scope`` is ``("first" | "last", n)`` when the heading says the route
    replaces that many marking points, ``None`` when it replaces the method.
    """

    index: int
    kind: str  # "either", "or" or "heading"
    scope: tuple[str, int] | None = None


def _is_ladder(head: AnswerPoint, lower: list[AnswerPoint]) -> bool:
    """Whether *lower* are the compensation levels of the answer mark *head*.

    Two or more C rows, each worth less than the one above and the first less than the
    answer, that would add up to the whole answer: with the answer withheld that is the
    full mark, which a compensation mark can never be. So they are levels (``C2``
    substitution, ``C1`` formula), not steps. Fewer rows leave nothing to choose between,
    equal tariffs (``C1`` + ``C1``) may be separate steps that add, and levels that add up
    to less than the answer may be too; none of those is claimed here.
    """
    if head.math_mark_type != MathMarkType.A or head.marks <= 1 or head.is_optional:
        return False
    if len(lower) < 2 or any(p.math_mark_type != MathMarkType.C or p.is_optional for p in lower):
        return False
    tariffs = [p.marks for p in lower]
    descending = all(a > b for a, b in pairwise(tariffs))
    return descending and tariffs[0] < head.marks and sum(tariffs) >= head.marks


def exclusive_ladder_rows(points: list[AnswerPoint]) -> list[int]:
    """Indexes of the rows that are the lower levels of a printed compensation ladder.

    A group is a point and the ``is_alternative`` rows after it, as the engine reads one
    (:func:`lemely.core.point_groups.group_points`). The rows returned take ``exclusive``,
    so the group pays its best awarded row instead of their sum.
    """
    rows: list[int] = []
    head = 0
    while head < len(points):
        end = head + 1
        while end < len(points) and points[end].is_alternative:
            end += 1
        if _is_ladder(points[head], points[head + 1 : end]):
            rows.extend(range(head + 1, end))
        head = end
    return rows


def is_route_heading(line: str) -> bool:
    return _HEADING_RE.match(line.strip()) is not None


def heading_scope(line: str) -> tuple[str, int] | None:
    """What a route heading says it replaces; ``None`` for the whole method."""
    scope = _SCOPE_RE.search(line)
    if scope is None:
        if re.search(r"\bfor\b", line, re.IGNORECASE):
            raise UnprovenRouteError(f"cannot tell what {line.strip()!r} replaces")
        return None
    count = scope.group(2).lower()
    side = "last" if scope.group(1).lower() == "last" else "first"
    return side, _NUMBER_WORDS.get(count) or int(count)


@dataclass
class _Unit:
    node: Node
    replaces: list[int]  # the main-method points this unit stands for
    routes: bool = False  # already a ``best`` over routes for ``replaces``


def _point(points: list[AnswerPoint], index: int) -> Node:
    return ScoringPoint(kind="point", point_id=points[index].id)


def _sum(nodes: list[Node]) -> Node:
    return nodes[0] if len(nodes) == 1 else ScoringSum(kind="sum", children=nodes)


def _bracketed_route_kinds(points: list[AnswerPoint], indexes: list[int]) -> dict[int, str]:
    """Kinds inside a route printed wholly in brackets, where brackets mean "route".

    Its marks are read as an unbracketed method's are: a C mark after an answer
    mark worth more than one is that answer's compensation mark.
    """
    kinds: dict[int, str] = {}
    answer_open = False
    for index in indexes:
        mark_type = str(points[index].math_mark_type or "")
        kinds[index] = COMPENSATION if mark_type == "C" and answer_open else PLAIN
        if mark_type == "A":
            answer_open = points[index].marks > 1
        elif mark_type != "C":
            answer_open = False
    return kinds


def _units(
    points: list[AnswerPoint],
    printed_kinds: list[str],
    indexes: list[int],
    *,
    bracketed_route: bool = False,
) -> list[_Unit] | None:
    """One unit per independent step; an answer mark takes its compensation marks."""
    kinds: dict[int, str] | list[str] = printed_kinds
    if bracketed_route:
        kinds = _bracketed_route_kinds(points, indexes)
    units: list[_Unit] = []
    position = 0
    while position < len(indexes):
        head = indexes[position]
        position += 1
        if kinds[head] != PLAIN:
            return None
        follow: list[int] = []
        while position < len(indexes) and kinds[indexes[position]] != PLAIN:
            follow.append(indexes[position])
            position += 1
        if not follow:
            units.append(_Unit(_point(points, head), [head]))
            continue
        marks = [points[i].marks for i in follow]
        if {kinds[i] for i in follow} == {BRACKETED}:
            # (C2) then (C1): each is the total for reaching that step.
            descending = all(
                a > b for a, b in zip([points[head].marks, *marks], marks, strict=False)
            )
            if not descending:
                return None
            children: list[Node] = [_point(points, head), *(_point(points, i) for i in follow)]
        elif {kinds[i] for i in follow} == {COMPENSATION} and sum(marks) < points[head].marks:
            # C1, C1, C1 under A4: working marks that add up, short of the answer.
            children = [_point(points, head), _sum([_point(points, i) for i in follow])]
        else:
            return None
        units.append(_Unit(ScoringBest(kind="best", children=children), [head, *follow]))
    return units


def _attainable(points: list[AnswerPoint], units: list[_Unit]) -> int:
    marks = {point.id: point.marks for point in points}
    return sum(attainable(unit.node, marks) for unit in units)


def _ends_on_answer(points: list[AnswerPoint], indexes: list[int]) -> bool:
    return points[indexes[-1]].math_mark_type == MathMarkType.A


def _signature(points: list[AnswerPoint], indexes: list[int]) -> list[tuple[object, int]]:
    return [(points[i].math_mark_type, points[i].marks) for i in indexes]


def _replace(
    points: list[AnswerPoint],
    main: list[_Unit],
    route: list[_Unit],
    route_points: list[int],
    scope: tuple[str, int] | None,
    *,
    headed: bool,
    either: bool,
) -> list[_Unit] | None:
    """Put *route* beside the main-method units it replaces, or ``None`` if unproven."""
    if scope is None:
        chosen = main
    else:
        side, count = scope
        ordered = main if side == "first" else list(reversed(main))
        chosen, covered = [], 0
        for unit in ordered:
            if covered >= count:
                break
            chosen.append(unit)
            covered += len(unit.replaces)
        if covered != count:
            return None
        if side == "last":
            chosen.reverse()
    replaces = [index for unit in chosen for index in unit.replaces]
    if not chosen:
        return None
    if headed:
        # The heading says "alternative": the same marks in total are enough.
        if _attainable(points, chosen) != _attainable(points, route):
            return None
    else:
        # A bare OR may govern one row or the rest of the method. It is a route
        # only when it repeats the method's mark codes and both end on an
        # answer mark, or the method was opened by EITHER.
        same = _signature(points, replaces) == _signature(points, route_points)
        if not same or not (either or _ends_on_answer(points, replaces)):
            return None
    alternative = _sum([unit.node for unit in route])
    first = chosen[0].node
    if len(chosen) == 1 and chosen[0].routes and isinstance(first, ScoringBest):
        sides = [*first.children, alternative]
    else:
        sides = [_sum([unit.node for unit in chosen]), alternative]
    merged = _Unit(ScoringBest(kind="best", children=sides), replaces, routes=True)
    at = main.index(chosen[0])
    return [*main[:at], merged, *main[at + len(chosen) :]]


def build_rule(
    points: list[AnswerPoint], kinds: list[str], starts: list[RouteStart]
) -> Node | None:
    """The rule tree for a leaf's points, or ``None`` when no rule is needed.

    Raises :class:`UnprovenRouteError` when a route *heading* is printed and
    the route under it cannot be matched to the marks it replaces: the heading
    says the points are not additive, so adding them would be wrong.
    """
    headed = any(start.kind == "heading" for start in starts)

    def unproven(reason: str) -> None:
        if headed:
            raise UnprovenRouteError(reason)

    if any(point.marks <= 0 or point.marks_defaulted for point in points):
        unproven("an alternative route beside a point with no printed mark")
        return None

    everything = list(range(len(points)))
    routes = sorted((s for s in starts if s.kind != "either"), key=lambda s: s.index)
    if not routes:
        units = _units(points, kinds, everything)
        if units is None:
            return None
        ladder = any(len(unit.replaces) > 2 for unit in units)
        bracketed = any(kinds[i] == BRACKETED for i in everything)
        return _sum([unit.node for unit in units]) if ladder and bracketed else None

    eithers = [s.index for s in starts if s.kind == "either" and s.index <= routes[0].index]
    begin = eithers[-1] if eithers else 0
    prefix = _units(points, kinds, everything[:begin])
    main = _units(points, kinds, everything[begin : routes[0].index])
    if prefix is None or not main:
        unproven("an alternative route with no method before it")
        return None

    worthwhile = headed
    for number, start in enumerate(routes):
        end = routes[number + 1].index if number + 1 < len(routes) else len(points)
        span = everything[start.index : end]
        if not span:
            unproven("an alternative route heading with no marks under it")
            return None
        tail: list[int] = []
        all_bracketed = kinds[span[0]] == BRACKETED
        if all_bracketed:
            run = next((n for n, i in enumerate(span) if kinds[i] != BRACKETED), len(span))
            span, tail = span[:run], span[run:]
        route = _units(points, kinds, span, bracketed_route=all_bracketed)
        replaced = (
            None
            if route is None
            else _replace(
                points,
                main,
                route,
                span,
                start.scope,
                headed=start.kind == "heading",
                either=bool(eithers),
            )
        )
        if replaced is None:
            unproven("an alternative route does not carry the marks of what it replaces")
            return None
        main = replaced
        worthwhile = worthwhile or len(span) > 1
        if tail:
            rest = _units(points, kinds, tail)
            if rest is None:
                unproven("marks after an alternative route cannot be placed")
                return None
            main += rest
    if not worthwhile:
        return None  # one point either side: the point flags already say so
    return _sum([unit.node for unit in [*prefix, *main]])
