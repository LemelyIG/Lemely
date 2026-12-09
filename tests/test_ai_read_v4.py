"""AI read v4 (lane C of the L8 repair program): guidance as notes, reject and ignore lists.

The reply of a refused leaf may now carry ``reject`` and ``ignore`` (strings the cell prints after
an R or an I), the leaf's ``notes`` are the printed guidance column, and the prompt that asks for
all this is the new version ``ai-read-4``; ``ai-read-3`` stays byte-for-byte what was measured.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from lemely.io.ai_read import AiReadRejected, check_reply, parse_reply
from tests.test_ai_read import cell_of, pt, refusal, reply, sm

# A tick table as the extracted rows print it: 3 ticks credited, 3 rows with no tick.
TICK_TEXT = """\
deepening of the voice ✓ ;
growth of facial and pubic hair ✓ ;
muscular development ✓ ;
breasts develop
menstruation begins
pelvis widens"""
TICK_POINTS = [
    "deepening of the voice ✓",
    "growth of facial and pubic hair ✓",
    "muscular development ✓",
]

GUIDANCE = "R each additional tick\nIGNORE one which goes milkier\nA gas collected"

PLAIN_TEXT = """\
volume of gas produced ;
the reaction is faster / rate increases ;
more collisions per second ;"""
PLAIN_POINTS = [
    "volume of gas produced",
    "the reaction is faster / rate increases",
    "more collisions per second",
]


def plain_cell(guidance: str | None = GUIDANCE) -> Any:
    return cell_of(refusal(PLAIN_TEXT, qid="3", marks=3, reason="other", guidance=guidance))


def plain_reply(**extra: Any) -> dict[str, Any]:
    return reply("3", 3, PLAIN_POINTS, sm(pt(1), pt(2), pt(3)), **extra)


def rejects_with(cell: Any, payload: dict[str, Any]) -> AiReadRejected:
    with pytest.raises(AiReadRejected) as caught:
        check_reply(cell, json.dumps(payload))
    return caught.value


# --- C5.1: the printed guidance column is the leaf's notes --------------------------------------


def test_an_accepted_leaf_carries_the_printed_guidance_as_its_notes() -> None:
    question = check_reply(plain_cell(), json.dumps(plain_reply()))
    assert question.notes == GUIDANCE


def test_a_leaf_with_no_guidance_has_no_notes() -> None:
    for guidance in (None, "", "  \n "):
        question = check_reply(plain_cell(guidance), json.dumps(plain_reply()))
        assert question.notes is None


# --- C5.2: reject and ignore ---------------------------------------------------------------------


def test_reject_and_ignore_become_the_leafs_rejected_and_ignored_answers() -> None:
    payload = plain_reply(reject=["each additional tick"], ignore=["one which goes milkier"])
    question = check_reply(plain_cell(), json.dumps(payload))
    assert question.rejected_answers == ["each additional tick"]
    assert question.ignored_answers == ["one which goes milkier"]


def test_a_reply_without_reject_and_ignore_is_still_a_valid_reply() -> None:
    parsed = parse_reply(json.dumps(plain_reply()))
    assert parsed.reject == []
    assert parsed.ignore == []
    question = check_reply(plain_cell(), json.dumps(plain_reply()))
    assert question.rejected_answers == []
    assert question.ignored_answers == []


def test_a_reject_string_the_cell_does_not_print_is_rejected() -> None:
    caught = rejects_with(plain_cell(), plain_reply(reject=["any answer about magnets"]))
    assert caught.code == "text_not_in_source"
    assert "reject" in caught.detail


def test_an_ignore_string_the_cell_does_not_print_is_rejected() -> None:
    caught = rejects_with(plain_cell(), plain_reply(ignore=["a made up line"]))
    assert caught.code == "text_not_in_source"
    assert "ignore" in caught.detail


def test_a_blank_reject_string_is_rejected() -> None:
    assert rejects_with(plain_cell(), plain_reply(reject=[""])).code == "text_not_in_source"


def test_ignore_text_printed_straight_after_the_word_ignore_is_printed() -> None:
    # V4 refuses an ``accept`` string that follows "ignore" or "not" (it is what is NOT accepted);
    # for an ignore or reject list that same position is where the string belongs.
    cell = plain_cell("IGNORE one which goes milkier\nreject decreases\nnot oxygen")
    payload = plain_reply(
        ignore=["one which goes milkier"], reject=["decreases", "not oxygen", "oxygen"]
    )
    question = check_reply(cell, json.dumps(payload))
    assert question.ignored_answers == ["one which goes milkier"]
    assert question.rejected_answers == ["decreases", "not oxygen", "oxygen"]


def test_an_accept_string_after_a_negation_is_still_refused() -> None:
    cell = plain_cell("IGNORE one which goes milkier")
    payload = plain_reply()
    payload["points"][0]["accept"] = ["one which goes milkier"]
    assert rejects_with(cell, payload).code == "text_not_in_source"


def test_reject_and_ignore_must_be_lists_of_strings() -> None:
    assert rejects_with(plain_cell(), plain_reply(reject="each additional tick")).code == (
        "invalid_reply"
    )
    assert rejects_with(plain_cell(), plain_reply(ignore=[1])).code == "invalid_reply"


def test_another_unknown_key_is_still_an_invalid_reply() -> None:
    assert rejects_with(plain_cell(), plain_reply(rejected=[])).code == "invalid_reply"


def test_reject_and_ignore_are_not_part_of_the_structure_signature() -> None:
    from lemely.io.ai_read import structure_signature

    bare = check_reply(plain_cell(), json.dumps(plain_reply()))
    listed = check_reply(
        plain_cell(), json.dumps(plain_reply(reject=["each additional tick"], ignore=[]))
    )
    assert structure_signature(bare) == structure_signature(listed)


# --- C5.3: a tick table with "R each additional tick" is a penalty node -------------------------


def test_the_tick_table_with_a_penalty_passes_the_checker() -> None:
    cell = cell_of(
        refusal(TICK_TEXT, qid="3c_ii", marks=3, reason="other", guidance="R each additional tick")
    )
    texts = [*TICK_POINTS, "breasts develop", "menstruation begins", "pelvis widens"]
    payload = reply(
        "3c_ii",
        3,
        texts,
        {
            "kind": "penalty",
            "base": sm(pt(1), pt(2), pt(3)),
            "extras": [pt(4), pt(5), pt(6)],
            "allowed": 3,
            "per": 1,
        },
        point_marks={4: 0, 5: 0, 6: 0},
        reject=["each additional tick"],
    )
    question = check_reply(cell, json.dumps(payload))
    assert question.notes == "R each additional tick"
    assert question.rejected_answers == ["each additional tick"]
