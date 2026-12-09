"""The det parser runs ``Question``'s own validators over the rules it emits.

``rows.py`` sets a leaf's marks, points and ``scoring_rule`` after construction, and
pydantic does not revalidate a built ``Question``, so a rule that disagrees with its leaf
parsed fine and then failed on load from storage. ``DeterministicMarkSchemeParser.__call__``
round-trips each ruled leaf, so that disagreement is a ``ParseError`` at parse time.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from lemely.core.loose_schemas import MarkScheme, Question
from lemely.io.det import DeterministicMarkSchemeParser
from lemely.runtime.errors import ParseError
from tests.test_bio_chem_schemes import (
    BIO_PLAN,
    BIO_SECTIONED_CAPS,
    PHYSICS_LADDER,
    PHYSICS_WHOLE_ROUTE,
    Table,
    _cell,
    _leaves,
    _meta,
)

if TYPE_CHECKING:
    from collections.abc import Callable

LADDER_AND_STEP = _cell(
    "2(a)",
    "all readings correct (2)\n1 row or one column incorrect (1)\nall volumes correct (1)",
    "3",
)

# Each rule kind the parser emits: capped sections, whole routes, graded ladders.
SHAPES: dict[str, tuple[list[Table], set[str]]] = {
    "capped sections": ([BIO_SECTIONED_CAPS], {"sum", "point"}),
    "numbered planning scheme": ([_cell("2", BIO_PLAN, "6")], {"sum", "point"}),
    "whole routes": ([PHYSICS_WHOLE_ROUTE], {"best", "sum", "point"}),
    "compensation ladders": ([PHYSICS_LADDER], {"best", "sum", "point"}),
    "graded ladder beside a mark": ([LADDER_AND_STEP], {"best", "sum", "point"}),
}


def _kinds(node: dict[str, object]) -> set[str]:
    kinds = {str(node["kind"])}
    for child in node.get("children", []):  # type: ignore[attr-defined]
        kinds |= _kinds(child)
    return kinds


def _parse_call(
    monkeypatch: pytest.MonkeyPatch,
    tables: list[Table],
    corrupt: Callable[[Question], None] | None = None,
) -> MarkScheme:
    """Run ``__call__`` on the questions *tables* parse to; *corrupt* edits the first ruled leaf."""
    parser = DeterministicMarkSchemeParser()
    questions = parser._parse_theory_tables(tables)
    if corrupt is not None:
        corrupt(next(q for q in _leaves(questions).values() if q.scoring_rule is not None))
    metadata = _meta(sum(q.marks for q in _leaves(questions).values()))
    monkeypatch.setattr(parser, "_read", lambda pdf_path, refusals=None: (metadata, questions))
    return parser(Path("5070_s21_ms_31.pdf"))


@pytest.mark.parametrize("shape", SHAPES)
def test_every_rule_kind_the_parser_emits_round_trips_through_the_question_validators(
    shape: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables, expected_kinds = SHAPES[shape]
    scheme = _parse_call(monkeypatch, tables)

    ruled = [q for q in _leaves(scheme.questions).values() if q.scoring_rule is not None]
    assert ruled, shape
    kinds: set[str] = set()
    for question in ruled:
        assert question.scoring_rule is not None
        kinds |= _kinds(question.scoring_rule.model_dump()["root"])
    assert expected_kinds <= kinds
    reloaded = MarkScheme.model_validate(scheme.model_dump(mode="json"))
    assert reloaded.model_dump() == scheme.model_dump()


def _raise_marks(question: Question) -> None:
    question.marks += 1


def _set_select_count(question: Question) -> None:
    question.select_count = 1


def _repeat_a_point_id(question: Question) -> None:
    question.answer_points[1].id = question.answer_points[0].id


@pytest.mark.parametrize(
    ("corrupt", "message"),
    [
        (_raise_marks, "attainable maximum"),
        (_set_select_count, "select_count cannot be set beside a scoring rule"),
        (_repeat_a_point_id, "unique point IDs"),
    ],
)
def test_a_rule_that_disagrees_with_its_leaf_is_a_parse_error(
    corrupt: Callable[[Question], None], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ParseError, match=message):
        _parse_call(monkeypatch, [PHYSICS_LADDER], corrupt)


def test_a_leaf_without_a_rule_keeps_its_unrevalidated_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flat leaves are untouched: ``escalate_on_primary_sum_breach`` stays what governs them."""
    scheme = _parse_call(monkeypatch, [_cell("1", "one idea ;\nanother idea ;", "2")])
    assert [q.scoring_rule for q in _leaves(scheme.questions).values()] == [None]
