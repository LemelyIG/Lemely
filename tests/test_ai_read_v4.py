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


# --- the prompt: ai-read-3 stays frozen, ai-read-4 is its own version ----------------------------

#: The sha256 of the system text of ``ai-read-3`` as measured (L6, L8). It must never change.
AI_READ_3_SHA256 = "3a6096f8497f2cef817edb5ac6949acd774435b1fc84300fa205676c63e48711"


def prompts() -> Any:
    from lemely.io.prompts import ai_read as prompt

    return prompt


def v4_system() -> str:
    return str(prompts().AI_READ_SYSTEM_V4)


def test_ai_read_3_is_the_frozen_text_that_was_measured() -> None:
    import hashlib

    prompt = prompts()
    assert hashlib.sha256(prompt.AI_READ_SYSTEM_V3.encode()).hexdigest() == AI_READ_3_SHA256
    assert prompt.prompt_sha256("ai-read-3") == AI_READ_3_SHA256


#: The sha256 of the system text of ``ai-read-4``. Until the first paid run reads with it this pin
#: moves with the text; from then on the text never changes (a change is ``ai-read-5``).
AI_READ_4_SHA256 = "8fe9e68f95f4c8cc2c9754aaaa66a34073d1086929c4e588ee17808cf83dc6bb"


def test_ai_read_4_text_is_pinned() -> None:
    import hashlib

    assert hashlib.sha256(v4_system().encode()).hexdigest() == AI_READ_4_SHA256
    assert prompts().prompt_sha256("ai-read-4") == AI_READ_4_SHA256


def test_the_default_prompt_is_ai_read_4_with_its_own_sha() -> None:
    prompt = prompts()
    assert prompt.AI_READ_PROMPT_VERSION == "ai-read-4"
    assert prompt.AI_READ_SYSTEM == prompt.AI_READ_SYSTEM_V4
    assert prompt.prompt_sha256() == prompt.prompt_sha256("ai-read-4") != AI_READ_3_SHA256


def test_an_unknown_prompt_version_has_no_sha() -> None:
    with pytest.raises(KeyError):
        prompts().prompt_sha256("ai-read-9")


def test_a_request_is_built_from_the_default_prompt_and_can_name_the_frozen_one() -> None:
    from lemely.io.ai_read import build_request

    prompt = prompts()
    assert build_request(plain_cell()).system == prompt.AI_READ_SYSTEM_V4
    frozen = build_request(plain_cell(), prompt_version="ai-read-3")
    assert frozen.system == prompt.AI_READ_SYSTEM_V3


def test_ai_read_4_asks_for_the_reject_and_ignore_fields() -> None:
    system = v4_system()
    assert '"reject":[],"ignore":[]' in system
    assert "reject" in system.split("GUIDANCE", 1)[1].split("RULE GRAMMAR", 1)[0]
    assert '"ignore"' in system


def test_ai_read_4_keeps_table_labels_instead_of_bare_values() -> None:
    system = v4_system()
    assert "Never describe, label or summarise them" not in system
    assert "<row label>: <value>" in system
    assert "Never describe, label or summarise them" in prompts().AI_READ_SYSTEM_V3


def test_ai_read_4_maps_each_additional_to_a_penalty_and_combination_to_best() -> None:
    mapping = v4_system().split("PRINTED PHRASE -> NODE", 1)[1].split("REPLY", 1)[0]
    flat = " ".join(mapping.split())
    assert '"R each additional' in flat
    assert "penalty" in flat.split('"R each additional', 1)[1].split(" - ")[0]
    for phrase in ("not in combination", "only once"):
        assert phrase in flat
        assert "best" in flat.split(phrase, 1)[1][:400]


def test_ai_read_4_says_a_heading_cap_covers_the_lines_under_it() -> None:
    flat = " ".join(v4_system().split())
    assert "up to the next heading" in flat


def test_every_v4_example_passes_the_checker_it_teaches() -> None:
    prompt = prompts()
    assert len(prompt.AI_READ_EXAMPLES_V4) > len(prompt.AI_READ_EXAMPLES)
    for example in prompt.AI_READ_EXAMPLES_V4:
        cell = cell_of(
            refusal(
                example.text,
                qid=example.question_id,
                marks=example.marks,
                reason=example.reason,
                guidance=example.guidance,
            )
        )
        question = check_reply(cell, json.dumps(example.reply))
        assert question.marks == example.marks
        assert question.notes == example.guidance


def test_every_v4_example_reply_names_reject_and_ignore() -> None:
    for example in prompts().AI_READ_EXAMPLES_V4:
        assert isinstance(example.reply["reject"], list)
        assert isinstance(example.reply["ignore"], list)


def test_the_v4_examples_cover_a_labelled_table_a_penalty_a_combination_and_a_heading_cap() -> None:
    reasons = {e.reason for e in prompts().AI_READ_EXAMPLES_V4}
    assert {"table_cells", "guidance_rule"} <= reasons
    kinds = {
        node["kind"]
        for e in prompts().AI_READ_EXAMPLES_V4
        for node in _nodes(e.reply["rule"]["root"])
    }
    assert {"penalty", "best", "sum", "cover"} <= kinds


def _nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    found = [node]
    for child in node.get("children", []):
        found.extend(_nodes(child))
    if "base" in node:
        found.extend(_nodes(node["base"]))
    return found


def test_no_v4_example_comes_from_the_measured_split() -> None:
    leaked = prompts().AiReadExample(
        stem="5070_s24_ms_41", question_id="4", marks=1, reason="other", text="x", reply={}
    )
    prompt = prompts()
    original = prompt.AI_READ_EXAMPLES_V4
    try:
        prompt.AI_READ_EXAMPLES_V4 = (*original, leaked)
        assert prompt.example_stems_in_split({"5070_s24_ms_41"}) == ["5070_s24_ms_41"]
    finally:
        prompt.AI_READ_EXAMPLES_V4 = original
    assert all(e.stem is None for e in original)


def test_every_refusal_reason_has_plain_words_and_the_new_codes_are_named() -> None:
    from lemely.io.det.refusals import REFUSAL_REASONS

    plain = prompts().REASON_PLAIN
    assert set(REFUSAL_REASONS) <= set(plain)
    assert {"table_cells", "guidance_rule", "unmarked_rows"} <= set(plain)
    for code in ("table_cells", "guidance_rule", "unmarked_rows"):
        assert plain[code] != plain["other"]


def test_the_v4_request_names_the_guidance_column_apart_from_the_rows() -> None:
    from lemely.io.ai_read import build_request

    user = build_request(plain_cell("R each additional tick")).user
    assert "Its rows as extracted: <<<" + PLAIN_TEXT + ">>>" in user
    assert "Its guidance column as extracted: <<<R each additional tick>>>" in user
    assert "guidance column" not in build_request(plain_cell(None)).user


def test_the_frozen_request_keeps_the_guidance_inside_the_rows() -> None:
    from lemely.io.ai_read import build_request

    user = build_request(plain_cell("R each additional tick"), prompt_version="ai-read-3").user
    assert "<<<" + PLAIN_TEXT + "\nR each additional tick>>>" in user
    assert "guidance column" not in user
