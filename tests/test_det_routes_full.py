"""One attainable-marks walk for every node a scoring rule can hold.

``core.scoring_rules.attainable`` reads a node the way marking and validation do, so the
route builder's proof that two routes are worth the same, and the rule's own maximum,
honour a cap and a cover instead of summing them as plain sums.
"""

from __future__ import annotations

from lemely.core.loose_schemas import AnswerPoint
from lemely.core.scoring_rules import (
    ScoringBest,
    ScoringCover,
    ScoringPenalty,
    ScoringPoint,
    ScoringSum,
    attainable,
)
from lemely.io.det.routes import _attainable, _Unit


def _point(point_id: str) -> ScoringPoint:
    return ScoringPoint(kind="point", point_id=point_id)


def _points(*ids: str) -> list[AnswerPoint]:
    return [AnswerPoint(id=point_id, point=point_id, marks=1) for point_id in ids]


def _capped_sum() -> ScoringSum:
    return ScoringSum(kind="sum", children=[_point("p1"), _point("p2"), _point("p3")], cap=2)


def _cover() -> ScoringCover:
    sections = [
        ScoringSum(kind="sum", children=[_point("p1"), _point("p2")]),
        ScoringSum(kind="sum", children=[_point("p3"), _point("p4")]),
    ]
    return ScoringCover(kind="cover", children=sections, each=1, extra=1)


def test_a_penalty_node_is_worth_its_base_when_no_extra_answer_is_given() -> None:
    node = ScoringPenalty(
        kind="penalty",
        base=ScoringSum(kind="sum", children=[_point("p1"), _point("p2")]),
        extras=[_point("p3")],
        allowed=2,
    )

    assert attainable(node, {"p1": 1, "p2": 1, "p3": 0}) == 2


def test_a_capped_sum_is_worth_its_cap() -> None:
    assert attainable(_capped_sum(), {"p1": 1, "p2": 1, "p3": 1}) == 2


def test_a_cover_is_worth_each_mark_per_section_then_its_extras() -> None:
    # Sections of two marks each: 1 + 1 from the sections, then at most 1 more, never 4.
    assert attainable(_cover(), {"p1": 1, "p2": 1, "p3": 1, "p4": 1}) == 3


def test_a_best_is_worth_its_better_route() -> None:
    node = ScoringBest(kind="best", children=[_capped_sum(), _point("p4")])

    assert attainable(node, {"p1": 1, "p2": 1, "p3": 1, "p4": 3}) == 3


def test_the_route_builder_reads_a_capped_sum_and_a_cover_through_the_same_walk() -> None:
    points = _points("p1", "p2", "p3", "p4")

    assert _attainable(points, [_Unit(_capped_sum(), [0, 1, 2])]) == 2
    assert _attainable(points, [_Unit(_cover(), [0, 1, 2, 3])]) == 3
    assert _attainable(points, [_Unit(_capped_sum(), [0, 1, 2]), _Unit(_point("p4"), [3])]) == 3
