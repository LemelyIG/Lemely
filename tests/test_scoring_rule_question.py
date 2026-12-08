"""``Question.scoring_rule``: validation against the question's points and its dump."""

import json

import pytest
from pydantic import ValidationError

from lemely.core.loose_schemas import Question
from tests.scoring_rule_data import best, point, question_data, score, subtotal


def test_capped_siblings_cannot_replace_each_others_missing_marks():
    data = question_data(
        ["s1", "s2", "s3", "d1", "d2", "d3"],
        4,
        subtotal(
            subtotal(point("s1"), point("s2"), point("s3"), cap=2),
            subtotal(point("d1"), point("d2"), point("d3"), cap=2),
        ),
    )
    question = Question.model_validate(data)
    assert score(question, ["s1", "s2", "s3", "d1"]) == 3
    restored = Question.model_validate_json(question.model_dump_json())
    assert score(restored, ["s1", "s2", "s3", "d1", "d2"]) == 4


def test_root_cap_binds_after_iron_subcap():
    question = Question.model_validate(
        question_data(
            ["i1", "i2", "i3", "d1", "d2"],
            3,
            subtotal(
                subtotal(point("i1"), point("i2"), point("i3"), cap=2),
                point("d1"),
                point("d2"),
                cap=3,
            ),
        )
    )
    assert score(question, ["i1", "i2", "i3"]) == 2
    assert score(question, ["i1", "i2", "i3", "d1", "d2"]) == 3


@pytest.fixture
def methods():
    return Question.model_validate(
        question_data(
            ["b1", "b2", "i1", "i2", "independent"],
            3,
            subtotal(
                best(subtotal(point("b1"), point("b2")), subtotal(point("i1"), point("i2"))),
                point("independent"),
            ),
        )
    )


def test_exclusive_methods_evaluate_whole_branches(methods):
    assert score(methods, ["b1", "i1", "independent"]) == 2
    assert score(methods, ["b1", "i1", "i2", "independent"]) == 3


@pytest.mark.parametrize(
    ("root", "error"),
    [
        (subtotal(point("a"), point("ghost")), "unknown"),
        (subtotal(point("a"), best(point("b"), point("a"))), "repeats"),
        (point("a"), "missing"),
        (best(point("a"), point("b")), "attainable"),
        (subtotal(point("a"), point("b"), cap=0), "greater than"),
        (subtotal(point("a"), point("b"), cap=3), "cap exceeds"),
        (best(point("a")), "at least 2"),
    ],
)
def test_invalid_explicit_rules_are_rejected(root, error):
    with pytest.raises(ValidationError, match=error):
        Question.model_validate(question_data(["a", "b"], 2, root))


def test_a_flat_question_dumps_exactly_as_it_did_before_the_rule_existed():
    data = question_data(["a", "b"], 2, None)
    del data["scoring_rule"]
    question = Question.model_validate_json(json.dumps(data))
    assert "scoring_rule" not in json.loads(question.model_dump_json())
    assert "scoring_rule" not in question.model_dump()
    parent = Question.model_validate({**data, "id": "1", "answer_points": [], "parts": [data]})
    assert "scoring_rule" not in parent.model_dump()["parts"][0]


def test_the_scheme_parse_schema_does_not_offer_the_rule_to_a_model():
    from lemely.core.loose_schemas import MarkScheme

    schema = json.dumps(MarkScheme.model_json_schema())
    assert "scoring_rule" not in schema
    assert "Scoring" not in schema


def test_gemini_2x_accepts_the_scheme_parse_request_schema():
    from google.genai import types

    from lemely.core.loose_schemas import MarkScheme
    from lemely.io.gemini import _strip_schema

    types.Schema.model_validate(_strip_schema(MarkScheme.model_json_schema(), is_3x=False))


def test_select_count_cannot_sit_beside_a_rule():
    data = question_data(["a", "b"], 2, subtotal(point("a"), point("b")))
    with pytest.raises(ValidationError, match="select_count"):
        Question.model_validate({**data, "select_count": 2})


def test_a_zero_mark_point_in_the_rule_is_named_as_such():
    data = question_data(["a", "b", "note"], 2, subtotal(point("a"), point("b"), point("note")))
    data["answer_points"][2]["marks"] = 0
    with pytest.raises(ValidationError, match="zero-mark point 'note'"):
        Question.model_validate(data)


def _nested(depth):
    node = subtotal(point("a"), point("b"))
    for _ in range(depth - 2):
        node = subtotal(node)
    return node


def test_rule_depth_is_bounded_with_a_validation_error():
    from lemely.core.scoring_rules import MAX_RULE_DEPTH

    Question.model_validate(question_data(["a", "b"], 2, _nested(MAX_RULE_DEPTH)))
    with pytest.raises(ValidationError, match="deeper than"):
        Question.model_validate(question_data(["a", "b"], 2, _nested(MAX_RULE_DEPTH + 1)))
    with pytest.raises(ValidationError, match="deeper than"):
        Question.model_validate(question_data(["a", "b"], 2, _nested(5000)))
