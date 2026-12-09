"""The marker scores a rule-scored question by its rule, from the per-point verdicts."""

from unittest.mock import MagicMock

import pytest

from lemely.core.loose_schemas import Question
from lemely.core.schemas import AIMarkResponse, PointVerdict
from lemely.io.correction_ai import AICorrector, _build_ai_corrected
from lemely.io.prompts.correction_ai import build_marker_user_prompt
from tests.scoring_rule_data import best, cover, penalty, point, question_data, subtotal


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


def test_marker_uses_verdicts_and_exclusive_arithmetic_with_gate_off(methods):
    earned = {"b1", "i1", "independent"}
    reply = AIMarkResponse(
        awarded_marks=3,
        matched_point_ids=["b1", "b2", "independent"],
        confidence=0.99,
        feedback="Three marks claimed.",
        point_verdicts=[
            PointVerdict(
                point_id=p.id,
                verdict="awarded" if p.id in earned else "withheld",
                evidence_span="evidence" if p.id in earned else "",
            )
            for p in methods.answer_points
        ],
    )
    corrected = _build_ai_corrected(methods, "evidence", reply, None, None)
    assert corrected.awarded_marks == 2
    assert set(corrected.matched_point_ids) == earned
    assert len(corrected.point_verdicts) == 5


def test_missing_verdicts_fall_back_to_rule_score_and_require_review(methods):
    reply = AIMarkResponse(
        awarded_marks=3,
        matched_point_ids=["b1", "i1", "independent"],
        confidence=0.99,
        feedback="Three marks claimed.",
    )
    corrected = _build_ai_corrected(methods, "evidence", reply, None, None)
    assert corrected.awarded_marks == 2
    assert corrected.review_reason and "verdict" in corrected.review_reason


def test_missing_point_verdict_requires_review_even_if_total_reconciles(methods):
    reply = AIMarkResponse(
        awarded_marks=1,
        matched_point_ids=["b1"],
        confidence=0.99,
        feedback="One mark.",
        point_verdicts=[PointVerdict(point_id="b1", verdict="awarded", evidence_span="evidence")],
    )
    corrected = _build_ai_corrected(methods, "evidence", reply, None, None)
    assert corrected.awarded_marks == 1
    assert corrected.review_reason and "verdict" in corrected.review_reason


def test_marker_prompt_requests_verdicts_and_explains_exclusive_branches(methods):
    prompt = build_marker_user_prompt(methods, "evidence")
    assert '"scoring_rule"' in prompt
    assert "one entry per AnswerPoint id" in prompt
    assert "highest child score" in prompt
    assert 'sum the marks of every "awarded" point' not in prompt


def verdicts(question, earned, extra=()):
    return [
        PointVerdict(
            point_id=pid,
            verdict="awarded" if pid in earned else "withheld",
            evidence_span="evidence" if pid in earned else "",
        )
        for pid in [*(p.id for p in question.answer_points), *extra]
    ]


def test_unknown_withheld_verdict_requires_review(methods):
    reply = AIMarkResponse(
        awarded_marks=1,
        matched_point_ids=["b1"],
        confidence=0.99,
        feedback="One mark.",
        point_verdicts=verdicts(methods, {"b1"}, extra=["ghost"]),
    )
    corrected = _build_ai_corrected(methods, "evidence", reply, None, None)
    assert corrected.awarded_marks == 1
    assert corrected.needs_teacher_review
    assert "unknown point id(s) ghost" in corrected.review_reason


def test_complete_agreeing_verdicts_need_no_review(methods):
    reply = AIMarkResponse(
        awarded_marks=2,
        matched_point_ids=["b1", "i1", "independent"],
        confidence=0.99,
        feedback="Two marks.",
        point_verdicts=verdicts(methods, {"b1", "i1", "independent"}),
    )
    corrected = _build_ai_corrected(methods, "evidence", reply, None, None)
    assert corrected.awarded_marks == 2
    assert not corrected.needs_teacher_review


def test_rejected_calculated_point_is_rescored_by_the_rule():
    data = question_data(
        ["b1", "b2", "i1", "i2"],
        2,
        best(subtotal(point("b1"), point("b2")), subtotal(point("i1"), point("i2"))),
    )
    data["answer_points"][1]["calculated_answer"] = {"value": 42.0}
    question = Question.model_validate(data)
    earned = {"b1", "b2", "i1"}
    reply = AIMarkResponse(
        awarded_marks=2,
        matched_point_ids=sorted(earned),
        confidence=0.99,
        feedback="Two marks.",
        point_verdicts=verdicts(question, earned),
    )
    corrected = _build_ai_corrected(question, "evidence", reply, None, None)
    # b2's value is nowhere in the answer: the Benedict's route drops to 1, level with iodine.
    assert corrected.awarded_marks == 1
    assert "b2" not in corrected.matched_point_ids
    assert corrected.needs_teacher_review


def test_samples_are_compared_on_the_rule_score_without_reason_first(methods):
    corrector = AICorrector(MagicMock())  # every lever off: a mock attribute is never True
    reply = AIMarkResponse(
        awarded_marks=3,
        matched_point_ids=["b1", "i1", "independent"],
        confidence=0.99,
        feedback="Three marks claimed.",
        point_verdicts=verdicts(methods, {"b1", "i1", "independent"}),
    )
    assert corrector._checked(methods, reply).awarded_marks == 2


def test_flat_question_keeps_the_markers_number_without_verdict_dispatch():
    data = question_data(["a", "b"], 2, None)
    del data["scoring_rule"]
    question = Question.model_validate(data)
    reply = AIMarkResponse(
        awarded_marks=1,
        matched_point_ids=["a"],
        confidence=0.99,
        feedback="One mark.",
        point_verdicts=verdicts(question, {"a", "b"}),
    )
    corrected = _build_ai_corrected(question, "evidence", reply, None, None)
    assert corrected.awarded_marks == 1
    assert corrected.point_verdicts == []
    assert not corrected.needs_teacher_review
    assert '"scoring_rule"' not in build_marker_user_prompt(question, "evidence")


@pytest.fixture
def each_section():
    """5070_s24_ms_41 Q4: one mark from each section and any other two marks (6 marks)."""
    ids = [f"m{n}" for n in range(1, 9)]
    sections = (
        point("m1"),
        subtotal(*(point(f"m{n}") for n in range(2, 6))),
        subtotal(point("m6"), point("m7")),
        point("m8"),
    )
    return Question.model_validate(question_data(ids, 6, cover(*sections, extra=2)))


def test_marker_scores_one_mark_from_each_section_and_any_other_two(each_section):
    earned = {"m1", "m2", "m3", "m4", "m6", "m7"}  # nothing from the calculation section
    reply = AIMarkResponse(
        awarded_marks=6,
        matched_point_ids=sorted(earned),
        confidence=0.99,
        feedback="Six points claimed.",
        point_verdicts=verdicts(each_section, earned),
    )
    corrected = _build_ai_corrected(each_section, "evidence", reply, None, None)
    # 1 + 1 + 1 + 0 from the sections, then min(2, 0 + 2 + 1 + 0) = 2 more; a plain
    # nest of capped sums would give min(6, 1 + 3 + 2 + 0) = 6.
    assert corrected.awarded_marks == 5
    assert set(corrected.matched_point_ids) == earned


def test_marker_prompt_explains_the_cover_node(each_section):
    prompt = build_marker_user_prompt(each_section, "evidence")
    assert '"cover"' in prompt
    assert "from every child" in prompt


@pytest.fixture
def ticks():
    """4MA1_1f_202111 Q1a: two correct ticks and three wrong ones, -1 per tick beyond 2."""
    rule = penalty(subtotal(point("p1"), point("p2")), ["x1", "x2", "x3"], allowed=2)
    return Question.model_validate(question_data(["p1", "p2"], 2, rule, zero=["x1", "x2", "x3"]))


def _marked(question, earned):
    reply = AIMarkResponse(
        awarded_marks=2,
        matched_point_ids=sorted(earned),
        confidence=0.99,
        feedback="Two marks claimed.",
        point_verdicts=verdicts(question, earned),
    )
    return _build_ai_corrected(question, "evidence", reply, None, None)


def test_marker_takes_a_mark_off_for_a_tick_beyond_the_two_asked_for(ticks):
    corrected = _marked(ticks, {"p1", "p2", "x1"})
    assert corrected.awarded_marks == 1
    assert set(corrected.matched_point_ids) == {"p1", "p2", "x1"}
    assert _marked(ticks, {"p1", "p2"}).awarded_marks == 2
    assert _marked(ticks, {"p1", "x1"}).awarded_marks == 1


def test_marker_prompt_explains_the_penalty_node(ticks):
    prompt = build_marker_user_prompt(ticks, "evidence")
    assert '"penalty"' in prompt
    assert "beyond `allowed`" in prompt
