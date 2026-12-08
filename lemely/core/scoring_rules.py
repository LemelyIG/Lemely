"""Explicit arithmetic for point-based mark schemes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The deepest tree a rule may be: a point counts 1, each ``sum`` / ``best`` /
#: ``cover`` around it one more. Printed schemes nest three or four levels; the bound keeps
#: a malformed tree a validation error instead of a ``RecursionError``.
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


ScoringNode = ScoringPoint | ScoringSum | ScoringBest | ScoringCover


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
            level = below
        return data


def _evaluate_node(
    node: ScoringNode, point_score: Callable[[str], int], *, validate_caps: bool = False
) -> int:
    if isinstance(node, ScoringPoint):
        return point_score(node.point_id)
    scores = [
        _evaluate_node(child, point_score, validate_caps=validate_caps) for child in node.children
    ]
    if isinstance(node, ScoringBest):
        return max(scores)
    if isinstance(node, ScoringCover):
        if validate_caps and min(scores) < node.each:
            raise ValueError("cover section cannot reach its required marks")
        spare = sum(max(0, score - node.each) for score in scores)
        return sum(min(score, node.each) for score in scores) + min(node.extra, spare)
    total = sum(scores)
    if node.cap is None:
        return total
    if validate_caps and node.cap > total:
        raise ValueError(f"scoring rule cap exceeds the attainable subtotal ({node.cap} > {total})")
    return min(node.cap, total)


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
    return min(
        maximum_marks,
        _evaluate_node(
            rule.root, lambda point_id: point_marks[point_id] if point_id in awarded_ids else 0
        ),
    )


def validate_scoring_rule(
    rule: ScoringRule, point_marks: Mapping[str, int], *, maximum_marks: int
) -> None:
    """Require one reference per positive-tariff point and an attainable maximum.

    ``point_marks`` holds every point of the question, zero-mark ones included;
    those stay outside the tree.
    """
    seen: set[str] = set()

    def visit(point_id: str) -> int:
        if point_id not in point_marks:
            raise ValueError(f"scoring rule references unknown point {point_id!r}")
        if point_marks[point_id] <= 0:
            raise ValueError(f"scoring rule references zero-mark point {point_id!r}")
        if point_id in seen:
            raise ValueError(f"scoring rule repeats point {point_id!r}")
        seen.add(point_id)
        return point_marks[point_id]

    full_score = _evaluate_node(rule.root, visit, validate_caps=True)
    if missing := {pid for pid, marks in point_marks.items() if marks > 0} - seen:
        raise ValueError(f"scoring rule is missing point(s) {', '.join(sorted(missing))}")
    if full_score < maximum_marks:
        raise ValueError(
            f"scoring rule has attainable maximum {full_score} below question marks {maximum_marks}"
        )
