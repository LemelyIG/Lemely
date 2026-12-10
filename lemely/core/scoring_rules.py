"""Explicit arithmetic for point-based mark schemes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The deepest tree a rule may be: a point counts 1, each ``sum`` / ``best`` /
#: ``cover`` / ``penalty`` around it one more. Printed schemes nest three or four levels; the
#: bound keeps a malformed tree a validation error instead of a ``RecursionError``.
MAX_RULE_DEPTH = 8

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from collections.abc import Set as AbstractSet


class _RuleModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScoringPoint(_RuleModel):
    kind: Literal["point"]
    point_id: str = Field(min_length=1)


class ScoringSum(_RuleModel):
    kind: Literal["sum"]
    children: list[ScoringNode] = Field(min_length=1)
    cap: int | None = Field(default=None, gt=0, strict=True)


class ScoringBest(_RuleModel):
    kind: Literal["best"]
    children: list[ScoringNode] = Field(min_length=2)


class ScoringCover(_RuleModel):
    """``each`` marks required from every child (a section), then any ``extra`` more.

    "One mark from each section and any other two marks": the sections score
    ``s_i``, and the node scores ``sum(min(s_i, each)) + min(extra, sum(s_i - each))``
    over the marks past the first ``each`` of each section. Nested capped sums cannot
    say this: a section with nothing earned must not lend its share to the extras.
    """

    kind: Literal["cover"]
    children: list[ScoringNode] = Field(min_length=2)
    each: int = Field(default=1, gt=0, strict=True)
    extra: int = Field(ge=0, strict=True)


class ScoringPenalty(_RuleModel):
    """``base``, less ``per`` marks for each answer given beyond ``allowed``, never below 0.

    "-1 per extra tick beyond 2": ``base`` scores the correct ticks, each of ``extras`` is a
    wrong tick (a zero-mark point, awarded when the candidate gave it) and ``allowed`` is 2.
    The answers given are the awarded points under ``base`` (on the route that scored, under
    a ``best``) plus the awarded ``extras``; one right and one wrong tick are two answers.
    """

    kind: Literal["penalty"]
    base: ScoringNode
    extras: list[ScoringPoint] = Field(min_length=1)
    allowed: int = Field(gt=0, strict=True)
    per: int = Field(default=1, gt=0, strict=True)


ScoringNode = ScoringPoint | ScoringSum | ScoringBest | ScoringCover | ScoringPenalty


class ScoringRule(_RuleModel):
    version: Literal[1]
    root: ScoringNode

    @model_validator(mode="before")
    @classmethod
    def _bound_depth(cls, data: object) -> object:
        """Refuse a tree deeper than :data:`MAX_RULE_DEPTH` before it is walked."""
        level = [data.get("root") if isinstance(data, dict) else getattr(data, "root", None)]
        depth = 0
        while level:
            depth += 1
            if depth > MAX_RULE_DEPTH:
                raise ValueError(f"scoring rule is nested deeper than {MAX_RULE_DEPTH} levels")
            below: list[object] = []
            for node in level:
                children = (
                    node.get("children")
                    if isinstance(node, dict)
                    else getattr(node, "children", None)
                )
                if isinstance(children, (list, tuple)):
                    below.extend(children)
                base = node.get("base") if isinstance(node, dict) else getattr(node, "base", None)
                if base is not None:
                    below.append(base)
                extras = (
                    node.get("extras") if isinstance(node, dict) else getattr(node, "extras", None)
                )
                if isinstance(extras, (list, tuple)):
                    below.extend(extras)
            level = below
        return data


def _read_node(
    node: ScoringNode,
    point_score: Callable[[str], int],
    extra_given: Callable[[str], bool],
    *,
    validate_caps: bool = False,
) -> tuple[int, int]:
    """The node's score and how many points under it were awarded (its answers given).

    ``point_score`` gives a tree point its marks when awarded and 0 otherwise; every tree
    point has a positive tariff, so a positive score means awarded. ``extra_given`` says
    whether the candidate gave a penalty extra.
    """
    if isinstance(node, ScoringPoint):
        marks = point_score(node.point_id)
        return marks, int(marks > 0)
    if isinstance(node, ScoringPenalty):
        base, answers = _read_node(node.base, point_score, extra_given, validate_caps=validate_caps)
        answers += sum(extra_given(extra.point_id) for extra in node.extras)
        return max(0, base - node.per * max(0, answers - node.allowed)), answers
    reads = [
        _read_node(child, point_score, extra_given, validate_caps=validate_caps)
        for child in node.children
    ]
    scores = [score for score, _ in reads]
    if isinstance(node, ScoringBest):
        # The route that scored; of equal routes, the one needing the fewest answers.
        return min(reads, key=lambda read: (-read[0], read[1]))
    answers = sum(count for _, count in reads)
    if isinstance(node, ScoringCover):
        if validate_caps and min(scores) < node.each:
            raise ValueError("cover section cannot reach its required marks")
        spare = sum(max(0, score - node.each) for score in scores)
        return sum(min(score, node.each) for score in scores) + min(node.extra, spare), answers
    total = sum(scores)
    if node.cap is None:
        return total, answers
    if validate_caps and node.cap > total:
        raise ValueError(f"scoring rule cap exceeds the attainable subtotal ({node.cap} > {total})")
    return min(node.cap, total), answers


def attainable(node: ScoringNode, point_marks: Mapping[str, int]) -> int:
    """The most *node* can score: every point under it awarded, no penalty extra given.

    The same walk marking and :func:`validate_scoring_rule` use, so a cap, a cover and a
    penalty are honoured; the question maximum is not applied. Every point under *node* must
    be in *point_marks*.
    """
    score, _ = _read_node(node, point_marks.__getitem__, lambda _: False)
    return score


def evaluate_scoring_rule(
    rule: ScoringRule,
    point_marks: Mapping[str, int],
    awarded_ids: AbstractSet[str],
    *,
    maximum_marks: int,
) -> int:
    """Score earned IDs against a validated rule, including the question maximum.

    ``rule`` must have been validated against these same ``point_marks``
    (:func:`validate_scoring_rule`, which ``Question`` runs): a rule point absent
    from ``point_marks`` raises ``KeyError`` when awarded and scores 0 otherwise.
    """
    score, _ = _read_node(
        rule.root,
        lambda point_id: point_marks[point_id] if point_id in awarded_ids else 0,
        lambda point_id: point_id in awarded_ids,
    )
    return min(maximum_marks, score)


def validate_scoring_rule(
    rule: ScoringRule, point_marks: Mapping[str, int], *, maximum_marks: int
) -> None:
    """Require one reference per positive-tariff point and an attainable maximum.

    ``point_marks`` holds every point of the question, zero-mark ones included;
    those stay outside the tree, except the zero-mark ``extras`` of a ``penalty``, which
    are named there and nowhere else.
    """
    seen: set[str] = set()

    def note(point_id: str) -> None:
        if point_id not in point_marks:
            raise ValueError(f"scoring rule references unknown point {point_id!r}")
        if point_id in seen:
            raise ValueError(f"scoring rule repeats point {point_id!r}")
        seen.add(point_id)

    def extra(point_id: str) -> bool:
        """A penalty extra is a known zero-mark point; the best case gives none of them."""
        note(point_id)
        if point_marks[point_id] != 0:
            raise ValueError(f"scoring rule penalty extra {point_id!r} must be a zero-mark point")
        return False

    def visit(point_id: str) -> int:
        if point_id in point_marks and point_marks[point_id] <= 0:
            raise ValueError(f"scoring rule references zero-mark point {point_id!r}")
        note(point_id)
        return point_marks[point_id]

    full_score, _ = _read_node(rule.root, visit, extra, validate_caps=True)
    if missing := {pid for pid, marks in point_marks.items() if marks > 0} - seen:
        raise ValueError(f"scoring rule is missing point(s) {', '.join(sorted(missing))}")
    if full_score < maximum_marks:
        raise ValueError(
            f"scoring rule has attainable maximum {full_score} below question marks {maximum_marks}"
        )
