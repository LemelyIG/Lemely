"""The offline AI read: reply checks, triggers, signatures, splice, ledger, scorer (fakes only).

No test here reaches a network, a database or a model. The fake client returns scripted replies.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from lemely.core.loose_schemas import (
    AnswerPoint,
    MarkScheme,
    MarkSchemeMetadata,
    PaperType,
    Question,
    QuestionType,
    SchemeFormat,
)
from lemely.core.loose_schemas import SessionMonth as LooseSessionMonth
from lemely.core.scoring_rules import ScoringPoint, ScoringRule, evaluate_scoring_rule
from lemely.io import ai_read
from lemely.io.ai_read import (
    ACCEPTED,
    DISAGREE,
    REJECTED,
    AiReadCell,
    AiReadRejected,
    AiReadStopped,
    Blocked,
    agree,
    check_reply,
    read_cell,
    require_claude_scheme_model,
    splice,
    structure_signature,
)
from lemely.io.det.refusals import StructureRefusal
from lemely.io.llm.provider import ProviderReply
from lemely.io.prompts.ai_read import AI_READ_EXAMPLES, example_stems_in_split
from lemely.io.scheme_parse_post import SchemeNormalizationError, without_untrusted_fields

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_ai_read.py"


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("run_ai_read", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_ai_read"] = module
    spec.loader.exec_module(module)
    return module


# --- builders ---------------------------------------------------------------------------------

#: Question 4 of 5070 s24 paper 41, as the parser extracted it (its refusal text).
SECTION_TEXT = """\
One mark from each section and any other two marks:
apparatus
M1 uses a suitable named container (to heat the solid)
method & measurements
M2 weigh / measures the mass of container / places beaker on balance and uses tare / sets to zero
M3 adds a sample of B and reweigh / adds 1 g of sample
M4 heats the sample of B in the container
M5 reweighs / measures the mass of the beaker and sample
accuracy
M6 reheats and reweighs until constant mass or no further change in mass is obtained
M7 repeat and take an average (of the mass) / repeat to test for reliability / reproducibility
calculation
M8 (initial mass of sample - final mass of sample) \u00f7 initial mass sample \u00d7 100"""

SECTION_POINTS = [
    "uses a suitable named container (to heat the solid)",
    "weigh / measures the mass of container / places beaker on balance "
    "and uses tare / sets to zero",
    "adds a sample of B and reweigh / adds 1 g of sample",
    "heats the sample of B in the container",
    "reweighs / measures the mass of the beaker and sample",
    "reheats and reweighs until constant mass or no further change in mass is obtained",
    "repeat and take an average (of the mass) / repeat to test for reliability / reproducibility",
    "(initial mass of sample - final mass of sample) \u00f7 initial mass sample \u00d7 100",
]


def pt(number: int) -> dict[str, Any]:
    return {"kind": "point", "point_id": f"p{number}"}


def sm(*children: dict[str, Any], cap: int | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {"kind": "sum", "children": list(children)}
    if cap is not None:
        node["cap"] = cap
    return node


def best(*children: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "best", "children": list(children)}


def cover(*children: dict[str, Any], extra: int, each: int = 1) -> dict[str, Any]:
    return {"kind": "cover", "children": list(children), "each": each, "extra": extra}


def reply(
    question_id: str,
    marks: int,
    texts: list[str],
    root: dict[str, Any],
    *,
    point_marks: dict[int, int] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    point_marks = point_marks or {}
    return {
        "question_id": question_id,
        "marks": marks,
        "points": [
            {
                "id": f"p{i}",
                "text": text,
                "marks": point_marks.get(i, 1),
                "accept": [],
                "underlined": [],
                "owtte": False,
            }
            for i, text in enumerate(texts, start=1)
        ],
        "rule": {"version": 1, "root": root},
        **extra,
    }


def section_root() -> dict[str, Any]:
    return cover(sm(pt(1)), sm(pt(2), pt(3), pt(4), pt(5)), sm(pt(6), pt(7)), sm(pt(8)), extra=2)


def section_reply(**kwargs: Any) -> dict[str, Any]:
    return reply("4", 6, SECTION_POINTS, kwargs.pop("root", section_root()), **kwargs)


def refusal(
    text: str,
    *,
    qid: str = "4",
    marks: int = 6,
    reason: str = "section_coverage",
    parent: str | None = None,
    qtype: QuestionType = QuestionType.RECALL,
    guidance: str | None = None,
    pages: tuple[int, ...] = (8,),
) -> StructureRefusal:
    return StructureRefusal(
        question_id=qid,
        parent_id=parent,
        marks=marks,
        question_type=qtype,
        text=text,
        guidance=guidance,
        reason=reason,
        pages=pages,
    )


@dataclass(frozen=True)
class FakePage:
    number: int
    text: str = "page text"
    png: bytes | None = b"png"


def cell_of(r: StructureRefusal, stem: str = "5070_s24_41") -> AiReadCell:
    return AiReadCell(stem=stem, refusal=r, pages=tuple(FakePage(n) for n in r.pages))


def section_cell() -> AiReadCell:
    return cell_of(refusal(SECTION_TEXT))


def rejected_code(cell: AiReadCell, payload: dict[str, Any] | str) -> str:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    with pytest.raises(AiReadRejected) as caught:
        check_reply(cell, text)
    return caught.value.code


class FakeClient:
    """Returns scripted replies (a dict is dumped to JSON; an exception is raised)."""

    def __init__(self, replies: list[Any], *, bound: float = 0.05, reply_usd: float = 0.01) -> None:
        self.replies = list(replies)
        self.requests: list[Any] = []
        self.bound = bound
        self.reply_usd = reply_usd

    def complete_mark_scheme(self, request: Any, *, deadline: float) -> ProviderReply:
        self.requests.append(request)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item)
        return ProviderReply(
            text=text, usage_response=None, stop_reason="end_turn", stop_detail="", latency_ms=1
        )

    def mark_scheme_call_bound_usd(self, request: Any) -> float:
        return self.bound

    def mark_scheme_reply_usd(self, reply: ProviderReply) -> float:
        return self.reply_usd


# --- 1-4: an invalid rule is rejected ----------------------------------------------------------


def test_a_rule_that_names_an_unknown_point_is_rejected() -> None:
    root = cover(sm(pt(1)), sm(pt(2), pt(3), pt(4), pt(5)), sm(pt(6), pt(7)), sm(pt(9)), extra=2)
    assert rejected_code(section_cell(), section_reply(root=root)) == "rule_invalid"


def test_a_rule_that_repeats_a_point_is_rejected() -> None:
    root = cover(
        sm(pt(1)), sm(pt(2), pt(3), pt(4), pt(5)), sm(pt(6), pt(7)), sm(pt(8), pt(1)), extra=2
    )
    assert rejected_code(section_cell(), section_reply(root=root)) == "rule_invalid"


def test_a_rule_that_omits_a_point_with_marks_is_rejected() -> None:
    short = cover(sm(pt(1)), sm(pt(2), pt(3), pt(4), pt(5)), sm(pt(6)), sm(pt(8)), extra=2)
    assert rejected_code(section_cell(), section_reply(root=short)) == "rule_invalid"


def test_a_rule_that_cannot_reach_the_tariff_is_rejected() -> None:
    root = cover(sm(pt(1)), sm(pt(2), pt(3), pt(4), pt(5)), sm(pt(6), pt(7)), sm(pt(8)), extra=1)
    assert rejected_code(section_cell(), section_reply(root=root)) == "rule_invalid"


_THREE = "idea A ;\nidea B ;\nidea C ;"
_THREE_TEXTS = ["idea A", "idea B", "idea C"]


def _three_cell() -> AiReadCell:
    return cell_of(refusal(_THREE, qid="1", marks=3, reason="other"))


@pytest.mark.parametrize(
    "root",
    [
        sm(pt(1), pt(2), pt(9)),  # an unknown point
        sm(pt(1), pt(2), pt(3), pt(1)),  # a repeated point
        sm(pt(1), pt(2)),  # a point with marks left out
        sm(pt(1), pt(2), pt(3), cap=2),  # cannot reach the tariff
    ],
)
def test_a_bad_rule_is_rejected_by_the_rule_check_not_by_the_points_total(
    root: dict[str, Any],
) -> None:
    # the points add up to the tariff, so only the rule can be what rejects the reply
    assert rejected_code(_three_cell(), reply("1", 3, _THREE_TEXTS, root)) == "rule_invalid"
    good = check_reply(
        _three_cell(), json.dumps(reply("1", 3, _THREE_TEXTS, sm(pt(1), pt(2), pt(3))))
    )
    assert good.scoring_rule is not None


def test_the_section_reply_is_accepted() -> None:
    question = check_reply(section_cell(), json.dumps(section_reply()))
    assert question.id == "4"
    assert question.marks == 6
    assert question.scoring_rule is not None
    assert question.scoring_rule.root.kind == "cover"


# --- 5: identity -------------------------------------------------------------------------------


def test_a_reply_for_another_tariff_or_question_is_rejected() -> None:
    assert rejected_code(section_cell(), section_reply() | {"marks": 5}) == "identity"
    assert rejected_code(section_cell(), section_reply() | {"question_id": "5"}) == "identity"


# --- 6: the text must be the printed text ------------------------------------------------------

_MAX_TEXT = (
    "photo-\nsynthesis occurs ;\nstarch  is stored ;\nwater is lost ;\nany two from the above"
)


def _max_cell(text: str = _MAX_TEXT, marks: int = 2) -> AiReadCell:
    return cell_of(refusal(text, qid="2h", marks=marks, reason="local_max"))


def test_a_point_text_that_is_not_in_the_cell_is_rejected() -> None:
    texts = ["photosynthesis occurs", "starch is stored", "oxygen is released"]
    payload = reply("2h", 2, texts, sm(pt(1), pt(2), pt(3), cap=2))
    assert rejected_code(_max_cell(), payload) == "text_not_in_source"


def test_a_hyphenated_line_break_and_extra_spaces_still_match() -> None:
    texts = ["photosynthesis   occurs", "starch is stored", "water is lost"]
    payload = reply("2h", 2, texts, sm(pt(1), pt(2), pt(3), cap=2))
    assert check_reply(_max_cell(), json.dumps(payload)).id == "2h"


def test_a_blank_point_text_is_rejected() -> None:
    texts = ["photosynthesis occurs", "starch is stored", " ;"]
    payload = reply("2h", 2, texts, sm(pt(1), pt(2), pt(3), cap=2))
    assert rejected_code(_max_cell(), payload) == "text_not_in_source"


# --- 7: fewer points than printed marks --------------------------------------------------------


def test_fewer_points_than_printed_markers_are_rejected() -> None:
    text = (
        "volume of gas ;\nrate is faster ;\ncollisions more often ;\nparticles have more energy ;"
    )
    cell = cell_of(refusal(text, qid="3", marks=4, reason="other"))
    short = reply(
        "3",
        4,
        ["volume of gas", "rate is faster", "collisions more often"],
        sm(pt(1), pt(2), pt(3)),
        point_marks={3: 2},
    )
    assert rejected_code(cell, short) == "points_missing"
    full = reply(
        "3",
        4,
        ["volume of gas", "rate is faster", "collisions more often", "particles have more energy"],
        sm(pt(1), pt(2), pt(3), pt(4)),
    )
    assert check_reply(cell, json.dumps(full)).marks == 4


def test_a_dash_the_minus_sign_and_slash_spacing_do_not_change_a_text() -> None:
    printed = (
        "energy for bond breaking = 436 + 193 (1)\n"
        "(enthalpy change = 629 \u2013 732) = -103 (kJ/mol)"
    )
    cell = cell_of(refusal(printed, qid="6b", marks=2, reason="other"))
    texts = [
        "energy for bond breaking = 436 + 193",
        "(enthalpy change = 629 \u2013 732) = \u2212103 (kJ / mol)",
    ]
    assert check_reply(cell, json.dumps(reply("6b", 2, texts, sm(pt(1), pt(2))))).id == "6b"
    invented = [texts[0], "(enthalpy change = 629 \u2013 732) = \u2212104 (kJ / mol)"]
    assert rejected_code(cell, reply("6b", 2, invented, sm(pt(1), pt(2)))) == "text_not_in_source"


def test_table_rows_joined_with_a_slash_still_match_but_an_invented_value_does_not() -> None:
    printed = "1 2 3\n26.8 38.4 39.1\n0.0 12.4 12.3\n(3)\naverage = 26.8 (cm3) (1)"
    cell = cell_of(refusal(printed, qid="4f", marks=4, reason="other"))
    texts = ["26.8 38.4 39.1 / 0.0 12.4 12.3", "average = 26.8 (cm3)"]
    root = sm(pt(1), pt(2))
    # The slash-joined rows pass the printed-text check (V4); what stops the read is the one block
    # total "(3)" with no mark per row (ai-read-5), a later check, so the code is not the V4 code.
    assert rejected_code(cell, reply("4f", 4, texts, root, point_marks={1: 3})) == "block_mark"
    invented = ["26.8 38.4 39.1 / 0.0 12.4 12.5", "average = 26.8 (cm3)"]
    assert (
        rejected_code(cell, reply("4f", 4, invented, root, point_marks={1: 3}))
        == "text_not_in_source"
    )


_AVP_TEXT = "any two from:\n1 idea A ;\n2 idea B ;\n3&4 AVP ;;"


def test_avp_may_repeat_as_a_point_but_another_idea_may_not_pad_the_count() -> None:
    cell = cell_of(refusal(_AVP_TEXT, qid="1", marks=2, reason="multi_mark_pool"))
    root = sm(pt(1), pt(2), pt(3), pt(4), cap=2)
    twice = reply("1", 2, ["idea A", "idea B", "AVP", "AVP"], root)
    assert check_reply(cell, json.dumps(twice)).id == "1"
    padded = reply("1", 2, ["idea A", "idea B", "idea A", "idea A"], root)
    assert rejected_code(cell, padded) == "points_missing"


def test_a_point_repeated_in_another_route_is_not_a_padding_duplicate() -> None:
    text = (
        "either \u2013 method one\nadd the acid ;\nstir ;\n"
        "OR \u2013 method two\nadd the acid ;\nfilter ;"
    )
    cell = cell_of(refusal(text, qid="2", marks=2, reason="planning_routes"))
    payload = reply(
        "2",
        2,
        ["add the acid", "stir", "add the acid", "filter"],
        best(sm(pt(1), pt(2)), sm(pt(3), pt(4))),
    )
    assert check_reply(cell, json.dumps(payload)).id == "2"


# --- 8: printed phrases must appear as nodes ---------------------------------------------------


def test_each_section_without_a_cover_is_trigger_1() -> None:
    flat = sm(sm(pt(1)), sm(pt(2), pt(3), pt(4), pt(5)), sm(pt(6), pt(7)), sm(pt(8)), cap=6)
    assert rejected_code(section_cell(), section_reply(root=flat)) == "trigger_1"
    wrong_extra = cover(
        sm(pt(1)), sm(pt(2), pt(3), pt(4), pt(5)), sm(pt(6), pt(7)), sm(pt(8)), extra=3
    )
    assert rejected_code(section_cell(), section_reply(root=wrong_extra)) == "trigger_1"
    assert check_reply(section_cell(), json.dumps(section_reply())).id == "4"


def test_a_stated_maximum_without_a_capped_sum_is_trigger_2() -> None:
    text = "idea A ;\nidea B ;\nidea C ;\nmaximum of two"
    cell = cell_of(refusal(text, qid="1", marks=2, reason="local_max"))
    texts = ["idea A", "idea B", "idea C"]
    assert rejected_code(cell, reply("1", 2, texts, sm(pt(1), pt(2), pt(3)))) == "trigger_2"
    capped = reply("1", 2, texts, sm(pt(1), pt(2), pt(3), cap=2))
    assert check_reply(cell, json.dumps(capped)).id == "1"


def test_either_and_or_without_a_best_of_sums_is_trigger_3() -> None:
    text = (
        "either \u2013 reducing sugar method\nadd Benedict's solution ;\nheat ;\n"
        "OR \u2013 iodine method\nadd iodine solution ;\nobserve the colour change ;"
    )
    cell = cell_of(refusal(text, qid="2", marks=2, reason="planning_routes"))
    texts = ["add Benedict's solution", "heat", "add iodine solution", "observe the colour change"]
    flat = reply("2", 2, texts, sm(pt(1), pt(2), pt(3), pt(4)))
    assert rejected_code(cell, flat) == "trigger_3"
    routes = reply("2", 2, texts, best(sm(pt(1), pt(2)), sm(pt(3), pt(4))))
    assert check_reply(cell, json.dumps(routes)).id == "2"


def test_numbered_slots_without_a_cap_of_their_count_are_trigger_4() -> None:
    text = "3, 4 and 5 variables kept constant: volume, temperature, time, mass ;;;"
    cell = cell_of(refusal(text, qid="2", marks=3, reason="other"))
    texts = ["volume", "temperature", "time", "mass"]
    assert rejected_code(cell, reply("2", 3, texts, sm(pt(1), pt(2), pt(3), pt(4)))) == "trigger_4"
    capped = reply("2", 3, texts, sm(pt(1), pt(2), pt(3), pt(4), cap=3))
    assert check_reply(cell, json.dumps(capped)).id == "2"


def test_the_reason_decides_which_node_must_exist() -> None:
    text = "idea A ;\nidea B ;"
    texts = ["idea A", "idea B"]
    capless = reply("1", 2, texts, sm(pt(1), pt(2)))
    for reason in ("section_coverage", "planning_routes", "local_max"):
        cell = cell_of(refusal(text, qid="1", marks=2, reason=reason))
        assert rejected_code(cell, capless) == "reason_shape"
    other = cell_of(refusal(text, qid="1", marks=2, reason="other"))
    assert check_reply(other, json.dumps(capless)).id == "1"


def test_a_multi_mark_planning_heading_may_be_a_capped_pool_not_routes() -> None:
    text = "method ;;;\n1 idea A\n2 idea B\n3 idea C\n4 idea D"
    cell = cell_of(refusal(text, qid="1", marks=3, reason="planning_routes"))
    texts = ["idea A", "idea B", "idea C", "idea D"]
    pool = reply("1", 3, texts, sm(pt(1), pt(2), pt(3), pt(4), cap=3))
    assert check_reply(cell, json.dumps(pool)).id == "1"
    routes = reply("1", 3, texts, best(sm(pt(1), pt(2), pt(3)), sm(pt(4))))
    assert check_reply(cell, json.dumps(routes)).id == "1"
    flat = reply("1", 3, texts[:3], sm(pt(1), pt(2), pt(3)))
    assert rejected_code(cell, flat) == "reason_shape"


def test_a_single_avp_point_may_carry_the_marks_of_several_printed_marks() -> None:
    cell = cell_of(refusal(_AVP_TEXT, qid="1", marks=2, reason="multi_mark_pool"))
    root = sm(pt(1), pt(2), pt(3), cap=2)
    one_point = reply("1", 2, ["idea A", "idea B", "AVP"], root, point_marks={3: 2})
    assert check_reply(cell, json.dumps(one_point)).id == "1"
    other_idea = reply("1", 2, ["idea A", "idea B", "idea B"], root, point_marks={3: 3})
    assert rejected_code(cell, other_idea) == "points_missing"


def test_the_leaf_type_must_be_point_based() -> None:
    for qtype in (QuestionType.LIST, QuestionType.TICKBOX, QuestionType.MCQ):
        cell = cell_of(refusal(SECTION_TEXT, qtype=qtype))
        assert rejected_code(cell, section_reply()) == "type"


# --- 9: no extra keys, anywhere ----------------------------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(select_count=2),
        lambda r: r.update(paper_selection={"rubric": 3}),
        lambda r: r.update(parts=[]),
        lambda r: r["points"][0].update(select_count=1),
        lambda r: r["rule"].update(paper_selection=1),
        lambda r: r["rule"]["root"].update(select_count=2),
        lambda r: r["rule"]["root"]["children"][0].update(label="apparatus"),
    ],
)
def test_an_extra_key_anywhere_is_an_invalid_reply(mutate: Any) -> None:
    payload = section_reply()
    mutate(payload)
    assert rejected_code(section_cell(), payload) == "invalid_reply"


# --- 10: depth ---------------------------------------------------------------------------------


def _nested(levels: int) -> dict[str, Any]:
    node: dict[str, Any] = pt(1)
    for _ in range(levels - 1):
        node = sm(node)
    return node


def test_a_rule_nested_nine_deep_is_rejected_and_eight_is_not() -> None:
    cell = cell_of(refusal("one idea ;", qid="1", marks=1, reason="other"))
    assert rejected_code(cell, reply("1", 1, ["one idea"], _nested(9))) == "rule_invalid"
    assert check_reply(cell, json.dumps(reply("1", 1, ["one idea"], _nested(8)))).id == "1"


# --- 11: fences and the one retry --------------------------------------------------------------


def test_fenced_json_is_accepted() -> None:
    fenced = "```json\n" + json.dumps(section_reply()) + "\n```"
    assert check_reply(section_cell(), fenced).id == "4"


def test_prose_then_valid_json_is_accepted_after_one_corrective_retry() -> None:
    client = FakeClient(["Here is the answer: it is a cover rule.", section_reply()])
    outcome = read_cell(client, section_cell())
    assert outcome.status == ACCEPTED
    assert outcome.calls == 2
    assert "Your last reply was not valid" in client.requests[1].user
    assert "Your last reply was not valid" not in client.requests[0].user
    assert client.requests[0].with_images is True


def test_prose_twice_is_an_invalid_reply_after_exactly_two_calls() -> None:
    client = FakeClient(["no json here", "still no json", section_reply()])
    outcome = read_cell(client, section_cell())
    assert (outcome.status, outcome.reason, outcome.calls) == (REJECTED, "invalid_reply", 2)
    assert len(client.requests) == 2


def test_a_failure_after_v1_is_never_retried() -> None:
    client = FakeClient([section_reply() | {"marks": 5}, section_reply()])
    outcome = read_cell(client, section_cell())
    assert (outcome.status, outcome.reason, outcome.calls) == (REJECTED, "identity", 1)
    assert len(client.requests) == 1


def test_the_last_reply_is_kept_on_the_outcome_and_written_to_the_run_folder(
    tmp_path: Path,
) -> None:
    good = read_cell(FakeClient([section_reply()]), section_cell())
    assert good.reply_text == json.dumps(section_reply())
    wrong = json.dumps(section_reply() | {"marks": 5})
    bad = read_cell(FakeClient([wrong]), section_cell(), repeat=2)
    assert bad.status == REJECTED
    assert bad.reply_text == wrong
    script = _load_script()
    assert script.write_replies(tmp_path, [good, bad]) == 2
    folder = tmp_path / "replies"
    assert (folder / "5070_s24_41__4__r1.txt").read_text() == good.reply_text
    assert (folder / "5070_s24_41__4__r2.txt").read_text() == wrong


def test_a_transport_failure_is_an_outcome_and_a_run_stop_is_raised() -> None:
    from lemely.io.providers import ProviderTransientError
    from lemely.runtime.errors import RunStopError

    outcome = read_cell(FakeClient([ProviderTransientError("429")]), section_cell())
    assert (outcome.status, outcome.reason, outcome.calls) == (REJECTED, "call_failed", 0)
    with pytest.raises(RunStopError):
        read_cell(FakeClient([RunStopError("stop")]), section_cell())


# --- 12: repeats -------------------------------------------------------------------------------

_FOUR = "idea A ;\nidea B ;\nidea C ;\nidea D ;"
_FOUR_TEXTS = ["idea A", "idea B", "idea C", "idea D"]


def _four_cell() -> AiReadCell:
    return cell_of(refusal(_FOUR, qid="1", marks=2, reason="other"))


def _verdict(first: dict[str, Any], second: dict[str, Any]) -> Any:
    cell = _four_cell()
    outcomes = [
        read_cell(FakeClient([first]), cell, repeat=1),
        read_cell(FakeClient([second]), cell, repeat=2),
    ]
    return agree(cell, outcomes)


def test_two_repeats_with_different_caps_disagree() -> None:
    capped_2 = reply("1", 2, _FOUR_TEXTS, sm(pt(1), pt(2), pt(3), pt(4), cap=2))
    capped_3 = reply("1", 2, _FOUR_TEXTS, sm(pt(1), pt(2), pt(3), pt(4), cap=3))
    verdict = _verdict(capped_2, capped_3)
    assert verdict.status == DISAGREE
    assert verdict.question is None


def test_two_repeats_with_only_children_permuted_are_accepted() -> None:
    first = reply("1", 2, _FOUR_TEXTS, sm(pt(1), pt(2), pt(3), pt(4), cap=2))
    second = reply("1", 2, _FOUR_TEXTS, sm(pt(4), pt(2), pt(3), pt(1), cap=2))
    verdict = _verdict(first, second)
    assert verdict.status == ACCEPTED
    assert verdict.question is not None


def test_one_repeat_rejected_disagrees_and_both_rejected_is_rejected() -> None:
    good = reply("1", 2, _FOUR_TEXTS, sm(pt(1), pt(2), pt(3), pt(4), cap=2))
    bad = good | {"marks": 9}
    assert _verdict(good, bad).status == DISAGREE
    assert _verdict(good, bad).reason == "repeat_rejected"
    assert _verdict(bad, good).reason == "repeat_rejected"
    assert _verdict(bad, bad).status == REJECTED


# --- 13: signature -----------------------------------------------------------------------------


def _signature(root: dict[str, Any]) -> str:
    return structure_signature(check_reply(_four_cell(), json.dumps(_four_reply(root))))


def _four_reply(root: dict[str, Any]) -> dict[str, Any]:
    return reply("1", 2, _FOUR_TEXTS, root)


def test_signature_ignores_child_order_and_capless_nesting_but_not_a_cap() -> None:
    flat = _signature(sm(pt(1), pt(2), pt(3), pt(4), cap=2))
    assert _signature(sm(pt(4), pt(3), pt(2), pt(1), cap=2)) == flat
    assert _signature(sm(sm(pt(1), pt(2)), sm(pt(3), pt(4)), cap=2)) == flat
    assert _signature(sm(pt(1), pt(2), pt(3), pt(4), cap=3)) != flat
    nested = _signature(sm(sm(pt(1), pt(2)), pt(3), pt(4)))
    assert nested == _signature(sm(pt(1), pt(2), pt(3), pt(4)))
    assert _signature(sm(sm(pt(1), pt(2), pt(3), pt(4)))) == nested


def test_signature_drops_a_cap_equal_to_the_total_and_sees_routes_and_covers() -> None:
    assert _signature(sm(pt(1), pt(2), pt(3), pt(4), cap=4)) == _signature(
        sm(pt(1), pt(2), pt(3), pt(4))
    )
    routes = _signature(best(sm(pt(1), pt(2)), sm(pt(3), pt(4))))
    assert routes == _signature(best(sm(pt(3), pt(4)), sm(pt(2), pt(1))))
    assert routes != _signature(sm(sm(pt(1), pt(2)), sm(pt(3), pt(4))))
    covered = _signature(cover(sm(pt(1), pt(2)), sm(pt(3), pt(4)), extra=0))
    assert covered != _signature(cover(sm(pt(1), pt(2)), sm(pt(3), pt(4)), extra=1))


def test_signature_ignores_the_order_of_children_that_differ_in_shape() -> None:
    # children of different shape (a point beside a capped sum), so a sort that is skipped shows
    mixed = _signature(sm(sm(pt(1), pt(2), cap=1), pt(3), pt(4), cap=2))
    assert _signature(sm(pt(3), sm(pt(2), pt(1), cap=1), pt(4), cap=2)) == mixed
    routes = _signature(best(sm(pt(1), pt(2)), sm(pt(3), pt(4), cap=1)))
    assert _signature(best(sm(pt(4), pt(3), cap=1), sm(pt(2), pt(1)))) == routes


# --- 14: the penalty node -------------------------------------------------------------------

#: A leaf worth two marks with two wrong ticks that cost a mark each beyond two answers.
PENALTY_TEXT = """\
two correct statements ;;
X is a metal
Y conducts electricity
incorrect statements (no marks):
Z is a gas
W is a liquid
-1 for each extra answer beyond 2 (minimum 0)"""

PENALTY_POINTS = ["X is a metal", "Y conducts electricity", "Z is a gas", "W is a liquid"]


def penalty_node(
    base: dict[str, Any], *extras: int, allowed: int = 2, per: int = 1
) -> dict[str, Any]:
    return {
        "kind": "penalty",
        "base": base,
        "extras": [pt(number) for number in extras],
        "allowed": allowed,
        "per": per,
    }


def penalty_reply(root: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    root = root or penalty_node(sm(pt(1), pt(2)), 3, 4)
    return reply("1", 2, PENALTY_POINTS, root, point_marks={3: 0, 4: 0}, **kwargs)


def penalty_cell() -> AiReadCell:
    return cell_of(refusal(PENALTY_TEXT, qid="1", marks=2, reason="other"))


def test_a_penalty_rule_is_accepted_and_scores_the_printed_minus_one() -> None:
    question = check_reply(penalty_cell(), json.dumps(penalty_reply()))
    assert question.scoring_rule is not None
    assert question.scoring_rule.root.kind == "penalty"
    marks = {point.id: point.marks for point in question.answer_points}
    rule = question.scoring_rule
    assert evaluate_scoring_rule(rule, marks, {"p1", "p2"}, maximum_marks=2) == 2
    assert evaluate_scoring_rule(rule, marks, {"p1", "p2", "p3"}, maximum_marks=2) == 1
    assert evaluate_scoring_rule(rule, marks, {"p1", "p2", "p3", "p4"}, maximum_marks=2) == 0


def test_a_penalty_signature_sees_allowed_and_per_and_ignores_the_extras_ids() -> None:
    def sig(root: dict[str, Any]) -> str:
        return structure_signature(check_reply(penalty_cell(), json.dumps(penalty_reply(root))))

    base = sig(penalty_node(sm(pt(1), pt(2)), 3, 4))
    assert sig(penalty_node(sm(pt(2), pt(1)), 4, 3)) == base
    assert sig(penalty_node(sm(pt(1), pt(2)), 3, 4, allowed=3)) != base
    assert sig(penalty_node(sm(pt(1), pt(2)), 3, 4, per=2)) != base
    # a flat sum drops the "-1 for each extra answer" the cell prints: refused, not a signature
    flat = penalty_reply(sm(pt(1), pt(2)))
    assert rejected_code(penalty_cell(), flat) == "extra_answer_rule_no_penalty"


def test_a_penalty_node_with_a_stray_key_is_an_invalid_reply() -> None:
    payload = penalty_reply()
    payload["rule"]["root"]["label"] = "extra ticks"
    assert rejected_code(penalty_cell(), payload) == "invalid_reply"
    payload = penalty_reply()
    payload["rule"]["root"]["extras"][0]["label"] = "wrong"
    assert rejected_code(penalty_cell(), payload) == "invalid_reply"


def test_a_stray_key_under_a_penalty_base_is_an_invalid_reply() -> None:
    payload = penalty_reply()
    payload["rule"]["root"]["base"]["children"][0]["label"] = "right"
    assert rejected_code(penalty_cell(), payload) == "invalid_reply"


def test_a_penalty_extra_with_marks_is_a_rule_error_not_a_crash() -> None:
    payload = penalty_reply()
    payload["points"][2]["marks"] = 1
    assert rejected_code(penalty_cell(), payload) == "rule_invalid"


def test_a_penalty_rule_counts_its_points_on_each_route() -> None:
    two_routes = best(penalty_node(sm(pt(1), pt(2)), 3, 4), sm(pt(1), pt(2)))
    # pt(1) and pt(2) twice in one rule is a repeated point, a rule error, never a crash
    assert rejected_code(penalty_cell(), penalty_reply(two_routes)) == "rule_invalid"


def test_a_penalty_node_puts_its_extras_on_its_own_route() -> None:
    root = best(penalty_node(sm(pt(1), pt(2)), 3, 4), sm(pt(5), pt(6)))
    rule = ScoringRule.model_validate({"version": 1, "root": root})
    assert ai_read._route_paths(rule) == {
        "p1": (0,),
        "p2": (0,),
        "p3": (0,),
        "p4": (0,),
        "p5": (1,),
        "p6": (1,),
    }
    seen = {n.point_id for n in ai_read._walk(rule.root) if isinstance(n, ScoringPoint)}
    assert seen == {"p1", "p2", "p3", "p4", "p5", "p6"}


def test_the_precheck_tree_names_a_penalty_node() -> None:
    script = _load_script()
    question = check_reply(penalty_cell(), json.dumps(penalty_reply()))
    tree = script.render_tree(question)
    assert "penalty: lose 1 per answer beyond 2" in tree
    assert "wrong answers: p3, p4" in tree
    assert "- p1 [1] X is a metal" in tree


# --- 15: the examples ---------------------------------------------------------------------------


def test_every_worked_example_passes_the_checker_it_teaches() -> None:
    for example in AI_READ_EXAMPLES:
        cell = cell_of(
            refusal(
                example.text, qid=example.question_id, marks=example.marks, reason=example.reason
            )
        )
        assert check_reply(cell, json.dumps(example.reply)).marks == example.marks


def test_example_stems_in_the_measured_split_are_found() -> None:
    assert example_stems_in_split({"5070_s24_ms_41"}) == []
    from lemely.io.prompts import ai_read as prompt

    leaked = prompt.AiReadExample(
        stem="5070_s24_ms_41", question_id="4", marks=1, reason="other", text="x", reply={}
    )
    original = prompt.AI_READ_EXAMPLES
    try:
        prompt.AI_READ_EXAMPLES = (*original, leaked)
        assert prompt.example_stems_in_split({"5070_s24_ms_41"}) == ["5070_s24_ms_41"]
    finally:
        prompt.AI_READ_EXAMPLES = original


def test_no_worked_example_comes_from_the_measured_split() -> None:
    path = Path(
        os.environ.get(
            "LEMELY_LAUNCH_SPLITS",
            "/home/sico/.cache/lemely-synth/scratch/launch-keys/splits.json",
        )
    )
    if not path.exists():
        pytest.skip(f"the launch-acc-v1 split file is not here ({path}); the runner re-checks it")
    subjects = json.loads(path.read_text())["subjects"]
    stems = {
        row["stem"] for rows in subjects.values() for key in ("dev", "holdout") for row in rows[key]
    }
    assert stems
    assert example_stems_in_split(stems) == []


# --- 16, 20, 21: splice, the rule is kept, the award set --------------------------------------


def _metadata(maximum: int = 8) -> MarkSchemeMetadata:
    return MarkSchemeMetadata(
        subject="Chemistry",
        subject_code="5070",
        paper_number=4,
        paper_variant=1,
        session_month=LooseSessionMonth.MAY_JUNE,
        session_year=2024,
        paper_type=PaperType.THEORY_EXTENDED,
        maximum_mark=maximum,
        source_document="5070_s24_ms_41.pdf",
        scheme_format=SchemeFormat.POINT_BASED,
    )


def _flat(qid: str, marks: int = 1) -> Question:
    return Question(
        id=qid,
        marks=marks,
        type=QuestionType.RECALL,
        answer_points=[AnswerPoint(id="p1", point=f"idea {qid}", marks=marks)],
    )


def _verdict_for(cell: AiReadCell, payload: dict[str, Any]) -> Any:
    return agree(cell, [read_cell(FakeClient([payload]), cell)])


def test_splice_puts_every_accepted_leaf_back_and_the_total_is_the_maximum() -> None:
    refused = refusal(SECTION_TEXT)
    cell = cell_of(refused)
    verdict = _verdict_for(cell, section_reply())
    result = splice(
        "5070_s24_41", _metadata(8), [_flat("1"), _flat("2")], [refused], {"4": verdict}
    )
    assert isinstance(result, MarkScheme)
    assert [q.id for q in result.questions] == ["1", "2", "4"]
    assert sum(q.marks for q in result.all_questions_flat()) == 8
    assert result.get_question_by_id("4") is not None


def test_splice_goes_under_its_parent_in_source_order() -> None:
    refused = refusal("idea A ;\nidea B ;", qid="3b", marks=2, reason="other", parent="3")
    cell = cell_of(refused)
    payload = reply("3b", 2, ["idea A", "idea B"], sm(pt(1), pt(2)))
    payload["question_id"] = "3b"
    verdict = _verdict_for(cell, payload)
    container = Question(
        id="3",
        marks=0,
        type=QuestionType.RECALL,
        parts=[_flat("3a"), _flat("3c")],
    )
    result = splice("s", _metadata(4), [container], [refused], {"3b": verdict})
    assert isinstance(result, MarkScheme)
    assert [q.id for q in result.questions[0].parts] == ["3a", "3b", "3c"]


def test_splice_is_blocked_when_one_cell_is_not_accepted() -> None:
    refused = refusal(SECTION_TEXT)
    cell = cell_of(refused)
    bad = _verdict_for(cell, section_reply() | {"marks": 5})
    result = splice("5070_s24_41", _metadata(8), [_flat("1"), _flat("2")], [refused], {"4": bad})
    assert isinstance(result, Blocked)
    assert result.cells[0]["question_id"] == "4"
    assert result.cells[0]["status"] == REJECTED
    missing = splice("5070_s24_41", _metadata(8), [_flat("1"), _flat("2")], [refused], {})
    assert isinstance(missing, Blocked)
    assert missing.cells[0]["status"] == "not_read"


def test_splice_is_blocked_when_the_total_does_not_reconcile() -> None:
    refused = refusal(SECTION_TEXT)
    verdict = _verdict_for(cell_of(refused), section_reply())
    result = splice("s", _metadata(9), [_flat("1"), _flat("2")], [refused], {"4": verdict})
    assert isinstance(result, Blocked)
    assert result.reason == "reconcile_failed"


def test_the_spliced_leaf_keeps_its_scoring_rule_the_shared_ai_strip_would_remove() -> None:
    refused = refusal(SECTION_TEXT)
    verdict = _verdict_for(cell_of(refused), section_reply())
    result = splice("s", _metadata(8), [_flat("1"), _flat("2")], [refused], {"4": verdict})
    assert isinstance(result, MarkScheme)
    leaf = result.get_question_by_id("4")
    assert leaf is not None
    assert leaf.scoring_rule is not None
    assert (
        json.loads(result.model_dump_json())["questions"][2]["scoring_rule"]["root"]["kind"]
        == "cover"
    )
    # the hazard: the shared AI-parse strip refuses such a scheme, so this path never meets it
    with pytest.raises(SchemeNormalizationError):
        without_untrusted_fields(result)
    source = Path(ai_read.__file__).read_text()
    assert "scheme_parse_post" not in source
    assert "without_untrusted_fields" not in source


def test_the_award_set_of_5070_s24_q4_scores_five_through_the_accepted_rule() -> None:
    question = check_reply(section_cell(), json.dumps(section_reply()))
    assert question.scoring_rule is not None
    marks = {p.id: p.marks for p in question.answer_points}
    earned = {"p1", "p2", "p3", "p4", "p6", "p7"}  # M1, M2-M4, M6-M7, not M8
    assert evaluate_scoring_rule(question.scoring_rule, marks, earned, maximum_marks=6) == 5
    full = set(marks)
    assert evaluate_scoring_rule(question.scoring_rule, marks, full, maximum_marks=6) == 6
    # the best nested-cap tree the old grammar had says 6: why a cover node exists
    old = ScoringRule.model_validate(
        {
            "version": 1,
            "root": sm(
                sm(pt(1), cap=1),
                sm(pt(2), pt(3), pt(4), pt(5), cap=3),
                sm(pt(6), pt(7), cap=2),
                sm(pt(8), cap=1),
                cap=6,
            ),
        }
    )
    assert evaluate_scoring_rule(old, marks, earned, maximum_marks=6) == 6


# --- the admin flag and the Opus pre-check -----------------------------------------------------


def test_the_admin_flag_carries_the_precheck_and_only_a_matching_reply_counts() -> None:
    cell = section_cell()
    verdict = _verdict_for(cell, section_reply())
    flags = ai_read.admin_flags("5070_s24_41", [verdict])
    [row] = flags["cells"]  # type: ignore[misc]
    assert (row["ai_read"], row["precheck"], row["needs_review"]) == (True, "pending", True)
    sha = verdict.reply_sha256
    ok = ai_read.merge_prechecks(
        flags, [{"question_id": "4", "reply_sha256": sha, "verdict": "ok"}]
    )
    assert (ok["cells"][0]["precheck"], ok["cells"][0]["needs_review"]) == ("ok", False)
    wrong = ai_read.merge_prechecks(
        flags, [{"question_id": "4", "reply_sha256": sha, "verdict": "wrong(3): a cap is missing"}]
    )
    assert (wrong["cells"][0]["precheck"], wrong["cells"][0]["needs_review"]) == ("wrong", True)
    stale = ai_read.merge_prechecks(
        flags, [{"question_id": "4", "reply_sha256": "other", "verdict": "ok"}]
    )
    assert stale["cells"][0]["precheck"] == "pending"


# --- 17: the ledger ----------------------------------------------------------------------------


def _ledger_lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def test_the_ledger_reserves_before_the_call_and_settles_after(tmp_path: Path) -> None:
    script = _load_script()
    path = tmp_path / "ledger.jsonl"
    seen: list[int] = []

    class Spy(FakeClient):
        def complete_mark_scheme(self, request: Any, *, deadline: float) -> ProviderReply:
            seen.append(len(_ledger_lines(path)))
            return super().complete_mark_scheme(request, deadline=deadline)

    ledger = script.SpendLedger(path, lane="l6", max_usd=1.0)
    client = script.LedgeredClient(Spy([section_reply()], bound=0.2, reply_usd=0.03), ledger)
    outcome = read_cell(client, section_cell())
    assert outcome.status == ACCEPTED
    assert seen == [1]  # the reserve line was already written when the call went out
    reserve, settle = _ledger_lines(path)
    assert (reserve["kind"], reserve["lane"], reserve["usd"]) == ("reserve", "l6", 0.2)
    assert (reserve["stem"], reserve["cell"], reserve["call"]) == ("5070_s24_41", "4", 1)
    assert (settle["kind"], settle["usd"], settle["reserved"]) == ("settle", 0.03, 0.2)
    assert settle["id"] == reserve["id"]
    assert ledger.spent_usd == pytest.approx(0.03)


def test_a_call_with_an_unknown_outcome_keeps_its_reservation(tmp_path: Path) -> None:
    from lemely.io.providers import ProviderTransientError

    script = _load_script()
    path = tmp_path / "ledger.jsonl"
    ledger = script.SpendLedger(path, lane="l6", max_usd=1.0)

    # a 502 from the gateway may follow an upstream call that ran and billed, so the outcome is
    # unknown (a timeout is booked at an allowance, see tests/test_ai_read_v5.py, section E)
    class _Status(Exception):
        status_code = 502

    down = ProviderTransientError("down")
    down.__cause__ = _Status("bad gateway")
    client = script.LedgeredClient(FakeClient([down], bound=0.2), ledger)
    outcome = read_cell(client, section_cell())
    assert outcome.reason == "call_failed"
    assert [line["kind"] for line in _ledger_lines(path)] == ["reserve"]
    assert ledger.spent_usd == pytest.approx(0.2)


def test_the_call_that_would_pass_max_usd_is_not_sent(tmp_path: Path) -> None:
    script = _load_script()
    path = tmp_path / "ledger.jsonl"
    ledger = script.SpendLedger(path, lane="l6", max_usd=0.25)
    inner = FakeClient([section_reply(), section_reply()], bound=0.2, reply_usd=0.2)
    client = script.LedgeredClient(inner, ledger)
    assert read_cell(client, section_cell()).status == ACCEPTED  # 0.2 spent
    with pytest.raises(AiReadStopped):
        read_cell(client, section_cell())  # 0.2 + 0.2 > 0.25
    assert len(inner.requests) == 1
    assert [line["kind"] for line in _ledger_lines(path)] == ["reserve", "settle"]


# --- 18: the model guard -----------------------------------------------------------------------


@dataclass
class _Gemini:
    model: str

    def model_for(self, task_tag: str) -> str:
        return self.model


@dataclass
class _Settings:
    gemini: _Gemini
    anthropic_base_url: str | None = "http://127.0.0.1:3425"


def test_a_gemini_scheme_model_stops_the_run_before_any_call(tmp_path: Path) -> None:
    script = _load_script()
    client = FakeClient([section_reply()])
    settings = _Settings(_Gemini("gemini-3.8-flash"))
    with pytest.raises(AiReadStopped):
        require_claude_scheme_model(settings)  # type: ignore[arg-type]
    with pytest.raises(AiReadStopped):
        script.execute(
            settings, client, [section_cell()], ledger_path=tmp_path / "l.jsonl", max_usd=1.0
        )
    assert client.requests == []
    assert not (tmp_path / "l.jsonl").exists()


def test_a_gateway_that_is_not_loopback_stops_the_run(tmp_path: Path) -> None:
    script = _load_script()
    client = FakeClient([section_reply()])
    settings = _Settings(_Gemini("claude-haiku-5-5"), "https://api.example.com")
    with pytest.raises(AiReadStopped):
        script.execute(
            settings, client, [section_cell()], ledger_path=tmp_path / "l.jsonl", max_usd=1.0
        )
    assert client.requests == []


def test_execute_reads_every_cell_and_repeat_through_the_ledger(tmp_path: Path) -> None:
    script = _load_script()
    client = FakeClient([section_reply(), section_reply()])
    settings = _Settings(_Gemini("claude-haiku-5-5"))
    verdicts = script.execute(
        settings,
        client,
        [section_cell()],
        ledger_path=tmp_path / "l.jsonl",
        max_usd=1.0,
        repeats=2,
        workers=1,
    )
    [verdict] = verdicts
    assert verdict.status == ACCEPTED
    assert len(client.requests) == 2
    assert [line["kind"] for line in _ledger_lines(tmp_path / "l.jsonl")] == [
        "reserve",
        "settle",
        "reserve",
        "settle",
    ]


# --- 19: the scorer ----------------------------------------------------------------------------


def _key(**leaves: dict[str, Any]) -> dict[str, Any]:
    return {"stem": "0610_s21_ms_41", "subject": "0610", "leaves": leaves}


def test_the_key_grammar_is_compared_by_signature() -> None:
    script = _load_script()
    sig = script.key_signature
    pool = {"kind": "pool", "cap": 2, "points": 4}
    expected = structure_signature(
        check_reply(_four_cell(), json.dumps(_four_reply(sm(pt(1), pt(2), pt(3), pt(4), cap=2))))
    )
    assert sig(pool) == expected
    assert sig({"kind": "flat"}) == structure_signature(_flat("9"))
    assert sig({"kind": "banded", "items": 6, "bands": {}}) is None
    assert sig({"kind": "unspecified", "items": 5}) is None
    each_plus_any = {
        "kind": "each_plus_any",
        "sections": [
            {"label": "a", "points": 1},
            {"label": "b", "points": 4},
            {"label": "c", "points": 2},
            {"label": "d", "points": 1},
        ],
        "each": 1,
        "any_other": 2,
        "cap": 6,
    }
    section = structure_signature(check_reply(section_cell(), json.dumps(section_reply())))
    assert sig(each_plus_any) == section


def test_an_open_list_pool_in_a_key_matches_any_capped_unit_point_sum() -> None:
    script = _load_script()
    expected = script.key_signature({"kind": "pool", "cap": 2, "points": None})
    assert expected is not None
    matches = script.signature_matches

    def read(cap: int | None, n: int = 4) -> str:
        root = sm(*(pt(i) for i in range(1, n + 1)), cap=cap)
        return structure_signature(check_reply(_four_cell(), json.dumps(_four_reply(root))))

    assert matches(read(2), expected)
    assert not matches(read(3), expected)
    assert not matches(structure_signature(_flat("9")), expected)
    assert not matches(None, expected)
    nested = {"kind": "sum", "cap": None, "children": [{"kind": "pool", "cap": 1, "points": None}]}
    assert script.key_signature(nested) is None
    assert script.signature_matches("same", "same")
    assert not script.signature_matches("same", "other")


def test_the_scorer_counts_exact_tariff_and_silently_wrong_leaves() -> None:
    script = _load_script()
    LeafOut = script.LeafOut
    pool_sig = script.key_signature({"kind": "pool", "cap": 2, "points": 4})
    other_sig = script.key_signature({"kind": "pool", "cap": 3, "points": 4})
    key = _key(
        **{
            "1": {"tariff": 2, "structure": {"kind": "pool", "cap": 2, "points": 4}},
            "2": {"tariff": 3, "structure": {"kind": "pool", "cap": 2, "points": 4}},
            "3": {"tariff": 1, "structure": {"kind": "flat"}},
            "4": {"tariff": 6, "structure": {"kind": "banded", "items": 6, "bands": {}}},
        }
    )
    outs = [
        LeafOut("1", 2, pool_sig, True, "accepted", "ok"),
        LeafOut("2", 3, other_sig, True, "accepted", "ok"),  # structure differs, Opus said ok
        LeafOut("3", 1, None, False, "det", "n/a"),
        LeafOut("4", 6, pool_sig, True, "accepted", "ok"),  # key not comparable
    ]
    score = script.score_paper(key, outs)
    assert score.leaf_ids_equal is True
    assert (score.tariffs_matching, score.tariffs_total) == (4, 4)
    assert score.silently_wrong == ["2"]
    assert score.not_comparable == ["4"]
    assert score.exact is False

    good = script.score_paper(
        key,
        [
            outs[0],
            LeafOut("2", 3, pool_sig, True, "accepted", "ok"),
            outs[2],
            LeafOut("4", 6, None, False, "det", "n/a"),
        ],
    )
    assert good.exact is True
    assert good.silently_wrong == []


def test_the_scorer_notices_a_wrong_tariff_a_missing_leaf_and_a_blocked_paper() -> None:
    script = _load_script()
    LeafOut = script.LeafOut
    key = _key(
        **{
            "1": {"tariff": 2, "structure": {"kind": "flat"}},
            "2": {"tariff": 3, "structure": {"kind": "flat"}},
        }
    )
    wrong = script.score_paper(
        key,
        [LeafOut("1", 2, None, False, "det", "n/a"), LeafOut("2", 4, None, False, "det", "n/a")],
    )
    assert (wrong.tariffs_matching, wrong.tariffs_total, wrong.exact) == (1, 2, False)
    missing = script.score_paper(key, [LeafOut("1", 2, None, False, "det", "n/a")])
    assert missing.leaf_ids_equal is False
    assert missing.exact is False
    blocked = script.score_paper(key, None)
    assert blocked.exact is False
    assert blocked.blocked is True


def test_the_summary_applies_the_holdout_bar() -> None:
    script = _load_script()
    Score = script.PaperScore
    ok = Score("a", True, True, 4, 4, [], [], False)
    one_off = Score("b", False, True, 3, 4, [], [], False)
    summary = script.summarise([ok, one_off], usd=0.04, p95_seconds=20.0)
    assert summary["papers"] == 2
    assert summary["exact_papers"] == 1
    assert summary["leaf_tariff_accuracy"] == pytest.approx(7 / 8)
    assert summary["bar"]["exact_papers"] is True  # at most one not exact
    assert summary["bar"]["leaf_tariff_accuracy"] is False  # below 98%
    assert summary["bar"]["usd_per_paper"] is True
    silent = Score("c", False, True, 4, 4, ["1"], [], False)
    assert (
        script.summarise([ok, silent], usd=0.0, p95_seconds=1.0)["bar"]["silently_wrong"] is False
    )


def test_a_blocked_paper_is_a_parse_failure_not_a_wrong_tariff() -> None:
    script = _load_script()
    Score = script.PaperScore
    ok = Score("a", True, True, 4, 4, [], [], False)
    blocked = Score("b", False, False, 0, 9, [], [], True)
    summary = script.summarise([ok, blocked], usd=0.0, p95_seconds=1.0)
    assert summary["blocked_papers"] == 1
    assert summary["leaf_tariff_accuracy"] == pytest.approx(1.0)
    assert summary["bar"]["exact_papers"] is True  # one paper not exact is within the bar
    two = script.summarise([ok, blocked, blocked], usd=0.0, p95_seconds=1.0)
    assert two["bar"]["exact_papers"] is False


def test_a_rule_that_only_adds_its_points_has_the_signature_of_a_flat_leaf() -> None:
    cell = cell_of(refusal(_THREE, qid="1", marks=3, reason="other"))

    def sig(root: dict[str, Any], marks: int = 3) -> str:
        payload = reply("1", marks, _THREE_TEXTS, root)
        return structure_signature(check_reply(cell, json.dumps(payload)))

    flat = structure_signature(_flat("1", 3))
    assert sig(sm(pt(1), pt(2), pt(3))) == flat
    assert sig(sm(sm(pt(1), pt(2)), pt(3))) == flat
    # a cap is structure, however the points add up
    two_of_three = cell_of(refusal(_THREE, qid="1", marks=2, reason="other"))
    payload = reply("1", 2, _THREE_TEXTS, sm(pt(1), pt(2), pt(3), cap=2))
    capped = structure_signature(check_reply(two_of_three, json.dumps(payload)))
    assert capped != structure_signature(_flat("1", 2))


# --- the holdout's check defects (texts and replies are stored holdout cells) -------------------
# Run 20261209T050004Z-3a6096f8 (prompt ai-read-3). Each cell below was a correct reply that the
# checks refused; the points and rule trees are copied from the stored raw replies.

_ORT_TEXT = (
    "oral rehydration therapy ;\nintake of water containing, salt / ions, and sugar ;\nAVP ;;"
)
_ORT_POINTS = [
    "oral rehydration therapy",
    "intake of water containing, salt / ions, and sugar",
    "AVP",
    "AVP",
]


def _ort_cell() -> AiReadCell:  # 0610_s19_ms_33, leaf 1b_iii
    return cell_of(
        refusal(_ORT_TEXT, qid="1b_iii", marks=2, reason="multi_mark_pool", parent="1b"),
        stem="0610_s19_ms_33",
    )


def _ort_reply(question_id: str) -> dict[str, Any]:
    return reply(question_id, 2, _ORT_POINTS, sm(pt(1), pt(2), pt(3), pt(4), cap=2))


@pytest.mark.parametrize("answered", ["1(b)(iii)", "1b_iii", "1B(III)", " 1.b.iii "])
def test_a_question_id_is_the_same_leaf_whatever_its_punctuation(answered: str) -> None:
    question = check_reply(_ort_cell(), json.dumps(_ort_reply(answered)))
    assert question.id == "1b_iii"  # the leaf keeps the refusal's id, not the reply's


@pytest.mark.parametrize("answered", ["1(b)(ii)", "1(c)(iii)", "11b_iii", "1b_iii_i", ""])
def test_a_question_id_of_another_leaf_is_still_an_identity_failure(answered: str) -> None:
    assert rejected_code(_ort_cell(), _ort_reply(answered)) == "identity"


def test_a_bracketed_id_for_a_nested_leaf_is_accepted_but_its_text_is_still_checked() -> None:
    # 0610_w25_ms_62 leaf 3a_iii: the reply answered "3a(iii)". The id is no longer the failure.
    one = "max two differences from:\nspines ;\nlight ;\nmax one similarity from:\nfive arms ;"
    cell = cell_of(refusal(one, qid="3a_iii", marks=3, reason="local_max", parent="3a"))
    texts = ["spines", "light", "five arms"]
    root = sm(sm(pt(1), pt(2), cap=2), sm(pt(3), cap=1), cap=3)
    assert check_reply(cell, json.dumps(reply("3a(iii)", 3, texts, root))).id == "3a_iii"
    invented = ["spines", "light", "six arms"]
    payload = reply("3a(iii)", 3, invented, root)
    assert rejected_code(cell, payload) == "text_not_in_source"


_TABLE_TEXT = (
    "gas percentage in percentage in\ninspired air expired air\ncarbon dioxide 0.04 4.00 ;\n"
    "oxygen 21.00 ; 16.00\nZ 1.00 2.00\nnitrogen 78.00 78.00"
)


def _table_cell() -> AiReadCell:  # 0610_s19_ms_33, leaf 5b_ii
    return cell_of(
        refusal(_TABLE_TEXT, qid="5b_ii", marks=2, reason="other", parent="5b"),
        stem="0610_s19_ms_33",
    )


def test_two_decimal_points_are_two_points_not_one_after_the_leading_number_strip() -> None:
    payload = reply("5b_ii", 2, ["4.00", "21.00"], sm(pt(1), pt(2)))
    question = check_reply(_table_cell(), json.dumps(payload))
    assert [p.point for p in question.answer_points] == ["4.00", "21.00"]
    assert structure_signature(question) == structure_signature(_flat("5b_ii", 2))
    # the same number twice is still one point counted twice
    twice = reply("5b_ii", 2, ["4.00", "4.00"], sm(pt(1), pt(2)))
    assert rejected_code(_table_cell(), twice) == "points_missing"
    # and a number that is not printed is still not in the cell
    invented = reply("5b_ii", 2, ["4.00", "22.00"], sm(pt(1), pt(2)))
    assert rejected_code(_table_cell(), invented) == "text_not_in_source"


def test_a_mark_number_before_the_text_is_still_stripped() -> None:
    cell = cell_of(refusal("1 idea A ;\n2 idea B ;", qid="1", marks=2, reason="other"))
    numbered = reply("1", 2, ["1 idea A", "idea A"], sm(pt(1), pt(2)))
    assert rejected_code(cell, numbered) == "points_missing"
    plain = reply("1", 2, ["1. idea A", "2 idea B"], sm(pt(1), pt(2)))
    assert check_reply(cell, json.dumps(plain)).id == "1"


_PER_SECTION_TEXT = (
    "Maximum two marks from each section.\n"
    "Apparatus\nM1 Uses a suitable named container for the reaction e.g. (conical) flask\n"
    "M2 Uses suitable named, graduated equipment to collect the gas e.g. gas syringe\n"
    "Method & measurements\nM3 measures the mass of carbonate\nM4 uses excess acid\n"
    "M5 uses a bung / cork in the reaction container\nM6 measures volume (of gas) produced\n"
    "Accuracy\nM7 describes a method for adding acid e.g. small tube on a string inside container\n"
    "M8 Waits until no more effervescence / change in volume takes place\n"
    "M9 repeat and take an average of the volume / repeat to test for reliability"
)
_PER_SECTION_POINTS = [
    "Uses a suitable named container for the reaction e.g. (conical) flask",
    "Uses suitable named, graduated equipment to collect the gas e.g. gas syringe",
    "measures the mass of carbonate",
    "uses excess acid",
    "uses a bung / cork in the reaction container",
    "measures volume (of gas) produced",
    "describes a method for adding acid e.g. small tube on a string inside container",
    "Waits until no more effervescence / change in volume takes place",
    "repeat and take an average of the volume / repeat to test for reliability",
]


def _per_section_cell(text: str = _PER_SECTION_TEXT) -> AiReadCell:  # 5070_s24_ms_42, leaf 4
    return cell_of(refusal(text), stem="5070_s24_ms_42")  # reason section_coverage, 6 marks


def _per_section_root(*, section_cap: int | None = 2) -> dict[str, Any]:
    return sm(
        sm(pt(1), pt(2), cap=section_cap),
        sm(pt(3), pt(4), pt(5), pt(6), cap=section_cap),
        sm(pt(7), pt(8), pt(9), cap=section_cap),
        cap=6,
    )


def test_a_maximum_per_section_is_a_cap_not_coverage() -> None:
    payload = reply("4", 6, _PER_SECTION_POINTS, _per_section_root())
    question = check_reply(_per_section_cell(), json.dumps(payload))
    assert question.scoring_rule is not None
    assert question.scoring_rule.root.kind == "sum"


def test_a_maximum_per_section_still_needs_its_cap_in_every_section() -> None:
    uncapped = reply("4", 6, _PER_SECTION_POINTS, _per_section_root(section_cap=None))
    assert rejected_code(_per_section_cell(), uncapped) == "trigger_2"
    flat = reply("4", 6, _PER_SECTION_POINTS, sm(*(pt(i) for i in range(1, 10)), cap=6))
    assert rejected_code(_per_section_cell(), flat) == "trigger_2"


def test_one_mark_from_each_section_is_coverage_even_beside_a_per_section_maximum() -> None:
    both = _per_section_cell("One mark from each section.\n" + _PER_SECTION_TEXT)
    payload = reply("4", 6, _PER_SECTION_POINTS, _per_section_root())
    assert rejected_code(both, payload) == "trigger_1"


def test_section_coverage_with_no_printed_section_phrase_still_needs_a_cover() -> None:
    # det says section_coverage but the cell prints no section phrase: only a cover will do
    text = "idea A ;\nidea B ;"
    texts = ["idea A", "idea B"]
    cell = cell_of(refusal(text, qid="1", marks=2, reason="section_coverage"))
    assert rejected_code(cell, reply("1", 2, texts, sm(pt(1), pt(2), cap=2))) == "reason_shape"


_SPILLED_TEXT = (
    "viscosity\nAny two from:\nsimilar chemical properties (1)\nsame functional group (1)\n"
    "(have a) general formula (1)\n(successive) members differ by CH (1)\n2"
)


def _spilled_cell(marks: int = 1) -> AiReadCell:  # 5070_w21_ms_22, leaf 4a_i
    return cell_of(
        refusal(_SPILLED_TEXT, qid="4a_i", marks=marks, reason="local_max", parent="4a"),
        stem="5070_w21_ms_22",
    )


def test_an_any_two_printed_for_the_next_part_is_not_a_cap_on_a_one_mark_leaf() -> None:
    # both stored repeats: a sum of one point, and a bare point
    as_sum = reply("4a_i", 1, ["viscosity"], sm(pt(1)))
    as_point = reply("4a_i", 1, ["viscosity"], pt(1))
    first = check_reply(_spilled_cell(), json.dumps(as_sum))
    second = check_reply(_spilled_cell(), json.dumps(as_point))
    assert structure_signature(first) == structure_signature(second)
    assert structure_signature(first) == structure_signature(_flat("4a_i", 1))


def test_an_any_two_within_the_leafs_own_tariff_still_needs_its_cap() -> None:
    texts = ["viscosity", "similar chemical properties"]
    uncapped = reply("4a_i", 2, texts, sm(pt(1), pt(2)))
    assert rejected_code(_spilled_cell(marks=2), uncapped) == "trigger_2"
    capped = reply("4a_i", 2, texts, sm(pt(1), pt(2), cap=2))
    assert check_reply(_spilled_cell(marks=2), json.dumps(capped)).id == "4a_i"


def test_a_point_respaced_around_a_slash_is_not_a_second_point() -> None:
    # the table rows may be joined with a slash, so a text with a slash still matches; but the same
    # words with the spacing changed are one point, not a way to reach the printed marker count
    cell = cell_of(refusal("idea A / idea B ;\nidea C ;", qid="1", marks=2, reason="other"))
    padded = reply("1", 2, ["idea A / idea B", "idea A/idea B"], sm(pt(1), pt(2)))
    assert rejected_code(cell, padded) == "points_missing"
    honest = reply("1", 2, ["idea A / idea B", "idea C"], sm(pt(1), pt(2)))
    assert check_reply(cell, json.dumps(honest)).id == "1"


# --- review fix B1: a leading number is part of the text unless the cell prints it as a label ----

_CONDITIONS_TEXT = (  # 5070_s21_ms_22, leaf 5c (stored cell)
    "(reaction with) nitrogen (1)\nAND\nAny two conditions from:\nFe (catalyst) (1)\n"
    "400 to 500 °C (1)\n200 to 400 atmosphere (pressure) (1)"
)
_CONDITIONS_POINTS = [
    "(reaction with) nitrogen",
    "Fe (catalyst)",
    "400 to 500 °C",
    "200 to 400 atmosphere (pressure)",
]


def _conditions_cell() -> AiReadCell:
    cell = refusal(_CONDITIONS_TEXT, qid="5c", marks=3, reason="other")
    return cell_of(cell, stem="5070_s21_ms_22")


def _conditions_reply(texts: list[str]) -> dict[str, Any]:
    return reply("5c", 3, texts, sm(pt(1), sm(pt(2), pt(3), pt(4), cap=2)))


def test_a_wrong_leading_number_is_not_stripped_before_the_text_check() -> None:
    honest = _conditions_reply(_CONDITIONS_POINTS)
    assert check_reply(_conditions_cell(), json.dumps(honest)).id == "5c"
    for wrong in ("450 to 500 °C", "300 to 400 atmosphere (pressure)"):
        misread = _conditions_reply([*_CONDITIONS_POINTS[:2], wrong, _CONDITIONS_POINTS[3]])
        assert rejected_code(_conditions_cell(), misread) == "text_not_in_source"


@pytest.mark.parametrize(
    ("printed", "misread"),
    [
        ("rise in temperature = 25 °C ;\nidea B ;", "35 °C"),
        ("mass = 12 g ;\nidea B ;", "15 g"),
        ("3 cm3 of acid ;\nidea B ;", "7 cm3 of acid"),
    ],
)
def test_a_misread_value_with_the_printed_unit_is_rejected(printed: str, misread: str) -> None:
    cell = cell_of(refusal(printed, qid="1", marks=2, reason="other"))
    honest_text = printed.split(" ;")[0].split("= ")[-1]
    honest = reply("1", 2, [honest_text, "idea B"], sm(pt(1), pt(2)))
    assert check_reply(cell, json.dumps(honest)).id == "1"
    wrong = reply("1", 2, [misread, "idea B"], sm(pt(1), pt(2)))
    assert rejected_code(cell, wrong) == "text_not_in_source"


def test_a_leading_number_is_stripped_only_where_the_cell_prints_it_as_a_label() -> None:
    cell = cell_of(refusal("1 idea A ;\nM2 idea B ;", qid="1", marks=2, reason="other"))
    texts = ["1. idea A", "M2: idea B"]
    assert check_reply(cell, json.dumps(reply("1", 2, texts, sm(pt(1), pt(2))))).id == "1"
    # a label the cell does not print before that text is not a label
    swapped = reply("1", 2, ["2 idea A", "M2: idea B"], sm(pt(1), pt(2)))
    assert rejected_code(cell, swapped) == "text_not_in_source"
    invented = reply("1", 2, ["1 idea A", "3 idea B"], sm(pt(1), pt(2)))
    assert rejected_code(cell, invented) == "text_not_in_source"
    plain = cell_of(refusal("idea A ;\nidea B ;", qid="1", marks=2, reason="other"))
    numbered = reply("1", 2, ["1 idea A", "idea B"], sm(pt(1), pt(2)))
    assert rejected_code(plain, numbered) == "text_not_in_source"


# --- review fix B2: accept, underlined and owtte are checked against the cell --------------------

_SALT_TEXT = (  # 5070_s26_ms_41, leaf 4 (stored cell and reply)
    "Apparatus\n• Thermometer and balance\nMethod\nAny three from:\n"
    "• Measure the initial temperature of some ice and the\nlowest / minimum temperature reached\n"
    "• Add a measured mass of salt to the ice\n• Stir\n• Repeat with different masses of salt\n"
    "• Repeats and takes an average with same mass of salt\nVariable\n"
    "• Use a constant mass of ice / keep mass of ice constant\nConclusion\n"
    "• If the temperature is lower when a greater mass of salt\nis used then the student is correct"
)
_SALT_GUIDANCE = (
    "ALLOW initial and final temperature\nALLOW amount for mass\n"
    "ALLOW highest / biggest / greatest temperature\nchange / difference in temperature"
)
_SALT_POINTS = [
    "Thermometer and balance",
    "Measure the initial temperature of some ice and the lowest / minimum temperature reached",
    "Add a measured mass of salt to the ice",
    "Stir",
    "Repeat with different masses of salt",
    "Repeats and takes an average with same mass of salt",
    "Use a constant mass of ice / keep mass of ice constant",
    "If the temperature is lower when a greater mass of salt is used then the student is correct",
]


def _salt_cell(guidance: str | None = _SALT_GUIDANCE) -> AiReadCell:
    r = refusal(_SALT_TEXT, qid="4", marks=6, reason="other", guidance=guidance)
    return cell_of(r, stem="5070_s26_ms_41")


def _salt_reply(**by_point: dict[str, Any]) -> dict[str, Any]:
    """The stored reply; ``by_point`` sets accept / underlined / owtte on a point (p2, p7 ...)."""
    root = sm(pt(1), sm(pt(2), pt(3), pt(4), pt(5), pt(6), cap=3), pt(7), pt(8))
    payload = reply("4", 6, _SALT_POINTS, root)
    for point in payload["points"]:
        point.update(by_point.get(point["id"], {}))
    return payload


def test_the_accept_lists_of_a_stored_reply_are_in_the_cell_or_its_guidance() -> None:
    stored = _salt_reply(
        p2={"accept": ["initial and final temperature"]},
        p7={"accept": ["amount for mass"]},
        p8={
            "accept": [
                "highest / biggest / greatest temperature change / difference in temperature"
            ]
        },
    )
    assert check_reply(_salt_cell(), json.dumps(stored)).id == "4"


def test_an_accept_string_the_cell_does_not_print_is_rejected() -> None:
    invented = _salt_reply(p2={"accept": ["initial and final temperature", "room temperature"]})
    assert rejected_code(_salt_cell(), invented) == "text_not_in_source"
    # the guidance column is part of the source: without it the printed allowance is not there
    printed = _salt_reply(p2={"accept": ["initial and final temperature"]})
    assert rejected_code(_salt_cell(guidance=None), printed) == "text_not_in_source"


def test_an_underlined_string_must_be_printed_and_inside_its_point() -> None:
    ok = _salt_reply(p1={"underlined": ["thermometer"]}, p3={"underlined": ["mass of salt"]})
    assert check_reply(_salt_cell(), json.dumps(ok)).id == "4"
    absent = _salt_reply(p1={"underlined": ["thermocouple"]})
    assert rejected_code(_salt_cell(), absent) == "text_not_in_source"
    # printed in the cell, but not in this point
    elsewhere = _salt_reply(p4={"underlined": ["salt"]})
    assert rejected_code(_salt_cell(), elsewhere) == "text_not_in_source"


def test_owtte_is_set_only_when_the_cell_prints_it() -> None:
    claimed = _salt_reply(p3={"owtte": True})
    assert rejected_code(_salt_cell(), claimed) == "text_not_in_source"
    for marker in ("owtte", "OWTTE", "or words to that effect", "ORA", "AW"):
        printed = _salt_cell(guidance=f"{_SALT_GUIDANCE}\n{marker}")
        assert check_reply(printed, json.dumps(claimed)).id == "4"


def test_the_precheck_tree_shows_accept_underlined_and_owtte_and_the_packet_the_guidance(
    tmp_path: Path,
) -> None:
    script = _load_script()
    stored = _salt_reply(
        p2={"accept": ["initial and final temperature"]},
        p1={"underlined": ["thermometer"]},
        p3={"owtte": True},
    )
    cell = _salt_cell(guidance=f"{_SALT_GUIDANCE}\nowtte")
    question = check_reply(cell, json.dumps(stored))
    tree = script.render_tree(question)
    assert 'accept: "initial and final temperature"' in tree
    assert 'underlined: "thermometer"' in tree
    assert "owtte" in tree.split("- p3 ")[1].split("\n")[0]
    assert "accept:" not in tree.split("- p4 ")[1].split("\n")[0]
    # the packet carries the guidance the accept strings come from
    run_dir = tmp_path / "run"
    (run_dir / "schemes").mkdir(parents=True)
    ref = cell.refusal
    (run_dir / "schemes" / "5070_s26_ms_41.refusals.json").write_text(
        json.dumps(
            [
                {
                    "question_id": ref.question_id,
                    "marks": ref.marks,
                    "reason": ref.reason,
                    "pages": list(ref.pages),
                    "text": ref.text,
                    "guidance": ref.guidance,
                }
            ]
        )
    )
    row = {
        "stem": "5070_s26_ms_41",
        "question_id": "4",
        "status": "accepted",
        "reply_sha256": "ab",
        "question": question.model_dump(mode="json"),
    }
    (run_dir / "verdicts.jsonl").write_text(json.dumps(row) + "\n")
    (packet,) = script.write_packets(run_dir)
    body = packet.read_text()
    assert "ALLOW amount for mass" in body
    assert 'accept: "initial and final temperature"' in body


# --- review fix S2: a text is matched on word and number boundaries, not after a negation --------


@pytest.mark.parametrize(
    ("printed", "taken"),
    [
        ("idea A ;\nnot oxygen ;", "oxygen"),
        ("idea A ;\nreject oxygen ;", "oxygen"),
        ("idea A ;\nIGNORE oxygen ;", "oxygen"),
        ("idea A ;\ndo not credit oxygen ;", "oxygen"),
        ("idea A ;\nDon't accept the oxygen ;", "oxygen"),
        ("idea A ;\nwithout oxygen ;", "oxygen"),
        ("idea A ;\nno change ;", "change"),
        ("idea A ;\nincreases (1) ; reject decreases ;", "decreases"),
        ("idea A ;\ntemperature = -3.2 °C ;", "3.2 °C"),
        ("idea A ;\ntemperature = 13.2 °C ;", "3.2 °C"),
        ("idea A ;\nvolume = 3.25 cm3 ;", "volume = 3.2"),
        ("idea A ;\nthe dioxide is made ;", "oxide is made"),
        ("idea A ;\nmass of 12 g ;", "2 g"),
        ("idea A ;\nmass of 0.5 g ;", "5 g"),
        ("idea A ;\nvolume = 3.25 cm3 ;", "volume = 3"),
        ("1 idea A ;\nidea B ;", "1. ide"),
    ],
)
def test_a_text_taken_from_a_negation_a_longer_word_or_a_longer_number_is_rejected(
    printed: str, taken: str
) -> None:
    cell = cell_of(refusal(printed, qid="1", marks=2, reason="other"))
    taken_reply = reply("1", 2, [taken, "idea A"], sm(pt(1), pt(2)))
    assert rejected_code(cell, taken_reply) == "text_not_in_source"


def test_a_negation_the_reply_carries_itself_or_a_clean_second_occurrence_is_not_a_miss() -> None:
    own = cell_of(refusal("idea A ;\nnot oxygen ;", qid="1", marks=2, reason="other"))
    kept = reply("1", 2, ["idea A", "not oxygen"], sm(pt(1), pt(2)))
    assert check_reply(own, json.dumps(kept)).id == "1"
    twice = cell_of(refusal("idea A ;\nnot oxygen ;\noxygen ;", qid="1", marks=3, reason="other"))
    both = reply("1", 3, ["idea A", "not oxygen", "oxygen"], sm(pt(1), pt(2), pt(3)))
    assert check_reply(twice, json.dumps(both)).id == "1"
    minus = cell_of(refusal("x = -3.2 °C ;\nidea B ;", qid="1", marks=2, reason="other"))
    signed = reply("1", 2, ["x = -3.2 °C", "idea B"], sm(pt(1), pt(2)))
    assert check_reply(minus, json.dumps(signed)).id == "1"
    stem = cell_of(refusal("a decimal 3.2 °C ;\nidea B ;", qid="1", marks=2, reason="other"))
    plain = reply("1", 2, ["3.2 °C", "idea B"], sm(pt(1), pt(2)))
    assert check_reply(stem, json.dumps(plain)).id == "1"


def test_a_negation_guard_reaches_the_accept_strings_too() -> None:
    def accepted(guidance: str) -> dict[str, Any]:
        cell = refusal("idea A ;\nidea C ;", qid="1", marks=2, reason="other", guidance=guidance)
        payload = reply("1", 2, ["idea A", "idea C"], sm(pt(1), pt(2)))
        payload["points"][0]["accept"] = ["idea B"]
        return {"cell": cell_of(cell), "payload": payload}

    allowed = accepted("ALLOW idea B")
    assert check_reply(allowed["cell"], json.dumps(allowed["payload"])).id == "1"
    refused = accepted("DO NOT ALLOW idea B")
    assert rejected_code(refused["cell"], refused["payload"]) == "text_not_in_source"


# --- review fix S1: "maximum N from each section" caps every section ----------------------------


def _per_section_payload(root: dict[str, Any]) -> dict[str, Any]:
    return reply("4", 6, _PER_SECTION_POINTS, root)


def test_a_per_section_maximum_with_one_section_capped_is_not_enough() -> None:
    cell = _per_section_cell()
    only_first = sm(  # review probe: cap the first section only
        sm(pt(1), pt(2), cap=2), sm(pt(3), pt(4), pt(5), pt(6)), sm(pt(7), pt(8), pt(9)), cap=6
    )
    assert rejected_code(cell, _per_section_payload(only_first)) == "trigger_2"
    last_open = sm(
        sm(pt(1), pt(2), cap=2),
        sm(pt(3), pt(4), pt(5), pt(6), cap=2),
        sm(pt(7), pt(8), pt(9)),
        cap=6,
    )
    assert rejected_code(cell, _per_section_payload(last_open)) == "trigger_2"


def test_a_section_that_cannot_reach_the_maximum_needs_no_cap_but_every_other_does() -> None:
    cell = _per_section_cell()
    # the first section holds two points, so its cap of two never binds
    skipped = sm(
        sm(pt(1), pt(2)),
        sm(pt(3), pt(4), pt(5), pt(6), cap=2),
        sm(pt(7), pt(8), pt(9), cap=2),
        cap=6,
    )
    assert check_reply(cell, json.dumps(_per_section_payload(skipped))).id == "4"


def test_every_point_must_sit_in_a_capped_section() -> None:
    cell = _per_section_cell()
    stray = sm(  # the third section's points sit beside the capped sections, uncapped
        sm(sm(pt(1), pt(2), cap=2), sm(pt(3), pt(4), pt(5), pt(6), cap=2)),
        pt(7),
        pt(8),
        pt(9),
        cap=6,
    )
    assert rejected_code(cell, _per_section_payload(stray)) == "trigger_2"


# --- review fix S3: two reads must agree by default -----------------------------------------------


def test_a_run_reads_every_cell_twice_unless_told_otherwise(
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = _load_script()
    assert script._parse_args(["--dry-run"]).repeats == 2
    assert inspect.signature(script.execute).parameters["repeats"].default == 2
    with pytest.raises(SystemExit):
        script._parse_args(["--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "two reads must agree" in help_text
    assert "--repeats 1 reads once" in help_text


# --- review fix S5: a point worth no marks is not a printed marking point -------------------------


def test_a_zero_mark_point_does_not_make_up_a_missing_marking_point() -> None:
    cell = cell_of(refusal("idea A ;\nidea B ;\nidea C ;", qid="1", marks=2, reason="other"))
    padded = reply(
        "1", 2, ["idea A", "idea B", "idea C"], sm(pt(1), pt(2)), point_marks={3: 0}
    )  # p3 is returned with no marks and left out of the rule: it can never score
    assert rejected_code(cell, padded) == "points_missing"
    # the same cell read with two scoring points and an honest third is still not short
    honest = reply("1", 3, ["idea A", "idea B", "idea C"], sm(pt(1), pt(2), pt(3)))
    assert (
        check_reply(
            cell_of(refusal("idea A ;\nidea B ;\nidea C ;", qid="1", marks=3, reason="other")),
            json.dumps(honest),
        ).id
        == "1"
    )
    # and a zero-mark point beside printed points that already cover the markers does no harm
    spare = reply("1", 2, ["idea A", "idea B", "idea C"], sm(pt(1), pt(2)), point_marks={3: 0})
    two = cell_of(refusal("idea A ;\nidea B ;\nidea C", qid="1", marks=2, reason="other"))
    assert check_reply(two, json.dumps(spare)).id == "1"


# --- review fix S4: "silently wrong" says what it measures ----------------------------------------


def test_the_silently_wrong_count_states_that_it_compares_structure_signatures_only() -> None:
    script = _load_script()
    summary = script.summarise([], usd=0.0, p95_seconds=0.0)
    scope = " ".join(summary["silently_wrong_scope"].split())
    assert "structure signature" in scope
    for not_compared in (
        "point text",
        "values",
        "accept lists",
        "which points sit under which cap",
    ):
        assert not_compared in scope
    assert "not compared" in scope
    assert "0 silently wrong" not in scope


def test_an_en_dash_for_a_printed_hyphen_is_the_same_text() -> None:
    cell = cell_of(refusal("a well-known fact ;\nidea B ;", qid="1", marks=2, reason="other"))
    dashed = reply("1", 2, ["a well\u2013known fact", "idea B"], sm(pt(1), pt(2)))
    assert check_reply(cell, json.dumps(dashed)).id == "1"
