"""The route builder's attainable-marks walk covers every node a scoring rule can hold."""

from __future__ import annotations

from lemely.core.scoring_rules import ScoringPenalty, ScoringPoint, ScoringSum
from lemely.io.det.routes import _full


def _point(point_id: str) -> ScoringPoint:
    return ScoringPoint(kind="point", point_id=point_id)


def test_a_penalty_node_is_worth_its_base_when_no_extra_answer_is_given() -> None:
    node = ScoringPenalty(
        kind="penalty",
        base=ScoringSum(kind="sum", children=[_point("p1"), _point("p2")]),
        extras=[_point("p3")],
        allowed=2,
    )

    assert _full(node, {"p1": 1, "p2": 1, "p3": 0}) == 2
