"""AI read v5 (holdout check of ``ai-read-4``): exact underlined span, no invented block-mark split.

The Opus check of the 11 cells ``ai-read-4`` accepted on the holdout found two wrong against the
page, both from patterns the validators let through: a stem underline widened to the whole word
(0610_w25_ms_43 2b: the page underlines only "decompos") and one printed "(3)" for a whole titration
table split into one mark per row (5070_w22_ms_42 5e). ``ai-read-5`` is the new prompt version; the
validators refuse the block-mark split. ``ai-read-3`` and ``ai-read-4`` stay byte for byte what
was measured.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from lemely.io.ai_read import (
    ACCEPTED,
    REJECTED,
    AiReadRejected,
    agree,
    check_reply,
    parse_reply,
    read_cell,
)
from tests.test_ai_read import FakeClient, best, cell_of, pt, refusal, reply, sm
from tests.test_ai_read_v4 import AI_READ_3_SHA256, AI_READ_4_SHA256, prompts

#: The extracted text of 5070_w22_ms_42 5e as the parser handed it over: one "(3)" under a 3 x 3
#: table, and the mean's own "(1)".
TITRATION_TEXT = "1 2 3\n24.2 46.5 32.7\n0.0 25.2 11.2\n24.2 21.3 21.5\n(3)\nAverage =21.4(1)"
TITRATION_ROWS = ["24.2 46.5 32.7", "0.0 25.2 11.2", "24.2 21.3 21.5", "Average =21.4"]


def titration_cell(text: str = TITRATION_TEXT) -> Any:
    return cell_of(refusal(text, qid="5e", marks=4, reason="other", parent="5", pages=(10,)))


def titration_reply(rows: list[str] = TITRATION_ROWS) -> dict[str, Any]:
    """The reply ``ai-read-4`` gave for 5e: one 1-mark point per row, all four summed."""
    return reply("5e", 4, rows, sm(*(pt(n) for n in range(1, len(rows) + 1))))


def rejects_with(cell: Any, payload: dict[str, Any] | str) -> AiReadRejected:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    with pytest.raises(AiReadRejected) as caught:
        check_reply(cell, text)
    return caught.value


#: The sha256 of the system text of ``ai-read-5``. Until the first paid run reads with it this pin
#: moves with the text; from then on the text never changes (a change is ``ai-read-6``).
AI_READ_5_SHA256 = "451b9f0430c115e00b63940b0ed9eb434fdfea07c6ac50735b887cc57f3e01ed"


# --- A: the prompt -------------------------------------------------------------------------------


def v5_system() -> str:
    return str(prompts().AI_READ_SYSTEM_V5)


def test_ai_read_5_is_a_new_version_with_its_own_sha_and_is_the_default() -> None:
    prompt = prompts()
    shas = {v: prompt.prompt_sha256(v) for v in ("ai-read-3", "ai-read-4", "ai-read-5")}
    assert len(set(shas.values())) == 3
    assert prompt.AI_READ_PROMPT_VERSION == "ai-read-5"
    assert prompt.AI_READ_SYSTEM == prompt.AI_READ_SYSTEM_V5 == prompt.AI_READ_SYSTEMS["ai-read-5"]
    assert prompt.prompt_sha256() == shas["ai-read-5"]


def test_ai_read_5_text_is_pinned() -> None:
    import hashlib

    assert hashlib.sha256(v5_system().encode()).hexdigest() == AI_READ_5_SHA256
    assert prompts().prompt_sha256("ai-read-5") == AI_READ_5_SHA256


def test_ai_read_3_and_4_stay_reachable_and_byte_identical() -> None:
    prompt = prompts()
    assert prompt.prompt_sha256("ai-read-3") == AI_READ_3_SHA256
    assert prompt.prompt_sha256("ai-read-4") == AI_READ_4_SHA256
    assert prompt.AI_READ_SYSTEMS["ai-read-4"] == prompt.AI_READ_SYSTEM_V4
    assert prompt.AI_READ_SYSTEMS["ai-read-3"] == prompt.AI_READ_SYSTEM_V3


def test_ai_read_5_keeps_the_exact_underlined_span() -> None:
    system = " ".join(v5_system().split())
    assert "Never extend a partly underlined word to the whole word" in system
    assert '"underlined" holds that stem ("decompos")' in system
    assert "Never extend" not in " ".join(str(prompts().AI_READ_SYSTEM_V4).split())


def test_ai_read_5_refuses_a_block_mark_and_a_graded_band_instead_of_reading_them() -> None:
    prompt = prompts()
    system = " ".join(v5_system().split())
    assert '{"question_id":"<id>","refuse":"<code>"}' in system
    assert '"block_mark"' in system
    assert '"graded_band"' in system
    assert "never give each row a mark" in system
    plain = prompt.REASON_PLAIN
    for code in ("block_mark", "graded_band"):
        assert plain[code] != plain["other"]
    assert plain["block_mark"] != plain["graded_band"]


def test_ai_read_5_drops_the_example_that_taught_a_graded_band_as_one_point() -> None:
    graded = "4 correct = 2 marks; 2 or 3 correct = 1 mark"
    assert graded in str(prompts().AI_READ_SYSTEM_V4)  # the example is in the frozen text
    system = " ".join(v5_system().split())
    assert graded not in system
    assert "2 or 3 correct = 1 mark" not in system
    assert "(all or nothing)" not in system
    # a band that scores less for fewer correct rows is refused, never one point worth the tariff
    assert "scores a partial answer 0" in system
    assert "only when every row is right" in system  # the all-or-nothing band is still ONE point


def test_no_ai_read_5_example_comes_from_the_measured_split() -> None:
    assert prompts().example_stems_in_split({"5070_w22_ms_42", "0610_w25_ms_43"}) == []
    assert all(e.stem is None for e in prompts().AI_READ_EXAMPLES_V5)


def test_a_request_is_built_from_ai_read_5_by_default_and_names_4_and_3_on_request() -> None:
    from lemely.io.ai_read import build_request

    prompt = prompts()
    cell = titration_cell()
    assert build_request(cell).system == prompt.AI_READ_SYSTEM_V5
    assert build_request(cell, prompt_version="ai-read-4").system == prompt.AI_READ_SYSTEM_V4
    assert build_request(cell, prompt_version="ai-read-3").system == prompt.AI_READ_SYSTEM_V3


# --- B: the refusal reply ------------------------------------------------------------------------


@pytest.mark.parametrize("code", ["block_mark", "graded_band"])
def test_a_refusal_reply_is_a_rejection_with_the_readers_code(code: str) -> None:
    caught = rejects_with(titration_cell(), {"question_id": "5e", "refuse": code})
    assert caught.code == code


@pytest.mark.parametrize(
    "payload",
    [
        {"question_id": "5e", "refuse": "because"},  # a code that is not one
        {"question_id": "5e", "refuse": 3},
        {"question_id": "5e", "refuse": "block_mark", "marks": 4},  # another key beside it
        {"refuse": "block_mark"},  # no question id
    ],
)
def test_a_refusal_reply_of_another_shape_is_an_invalid_reply(payload: dict[str, Any]) -> None:
    assert rejects_with(titration_cell(), payload).code == "invalid_reply"


def test_a_refused_cell_is_one_call_then_rejected_with_the_code_and_a_fault_is_not_retried() -> (
    None
):
    client = FakeClient([{"question_id": "5e", "refuse": "block_mark"}])
    outcome = read_cell(client, titration_cell())
    assert (outcome.status, outcome.reason, outcome.calls) == (REJECTED, "block_mark", 1)
    assert len(client.requests) == 1


def test_two_refusals_are_a_rejected_cell_and_a_refusal_with_a_read_is_a_disagreement() -> None:
    cell = titration_cell()
    refused = {"question_id": "5e", "refuse": "block_mark"}
    both = [read_cell(FakeClient([refused]), cell, repeat=n) for n in (1, 2)]
    verdict = agree(cell, both)
    assert (verdict.status, verdict.reason) == (REJECTED, "block_mark")
    whole = reply(
        "5e",
        4,
        ["24.2 46.5 32.7", "0.0 25.2 11.2", "24.2 21.3 21.5", "Average =21.4"],
        sm(pt(1), pt(2), pt(3), pt(4)),
    )
    accepting = titration_cell(
        "1 2 3\n24.2 46.5 32.7 ;\n0.0 25.2 11.2 ;\n24.2 21.3 21.5 ;\n(3)\nAverage =21.4(1)"
    )
    read = read_cell(FakeClient([whole]), accepting, repeat=2)
    assert read.status == ACCEPTED
    assert agree(cell, [both[0], read]).status == "disagree"


# --- C: the validator ----------------------------------------------------------------------------


def test_one_printed_block_mark_split_into_rows_is_refused_5e() -> None:
    caught = rejects_with(titration_cell(), titration_reply())
    assert caught.code == "block_mark"
    assert "(3)" in caught.detail


def test_the_split_is_refused_with_the_two_repeats_of_the_holdout_run() -> None:
    # the same reply on both repeats: the verdict is a rejection, never an accepted leaf
    cell = titration_cell()
    text = json.dumps(titration_reply())
    outcomes = [read_cell(FakeClient([text]), cell, repeat=n) for n in (1, 2)]
    assert [o.status for o in outcomes] == [REJECTED, REJECTED]
    assert agree(cell, outcomes).reason == "block_mark"


def test_two_rows_of_the_block_are_enough_to_refuse() -> None:
    cell = titration_cell()
    payload = reply(
        "5e",
        4,
        [TITRATION_ROWS[0], TITRATION_ROWS[1], TITRATION_ROWS[3]],
        sm(pt(1), pt(2), pt(3)),
        point_marks={1: 1, 2: 2, 3: 1},
    )
    assert rejects_with(cell, payload).code == "block_mark"


def test_the_block_stops_at_a_line_that_carries_its_own_mark() -> None:
    # "idea A ;" has its own mark, so only the two lines under it are the block: a reply that gives
    # each of those two lines a mark is refused, one that leaves them to one 1-mark point is not.
    cell = cell_of(refusal("idea A ;\nidea B\nidea C\n(2)", qid="2", marks=3, reason="other"))
    split = reply("2", 3, ["idea A", "idea B", "idea C"], sm(pt(1), pt(2), pt(3)))
    assert rejects_with(cell, split).code == "block_mark"
    whole = reply("2", 3, ["idea A", "idea B idea C"], sm(pt(1), pt(2)), point_marks={2: 1})
    assert rejects_with(cell, whole).code != "block_mark"


# Controls: cells that print per-row marks, or that the check must not read as a split.


def test_control_rows_each_marked_with_a_semicolon_are_accepted() -> None:
    text = "1 2 3\n24.2 46.5 32.7 ;\n0.0 25.2 11.2 ;\n24.2 21.3 21.5 ;\n(3)\nAverage =21.4(1)"
    question = check_reply(titration_cell(text), json.dumps(titration_reply()))
    assert [p.marks for p in question.answer_points] == [1, 1, 1, 1]


def test_control_rows_each_marked_with_a_tick_are_accepted() -> None:
    text = "1 2 3\n24.2 46.5 32.7 ✓\n0.0 25.2 11.2 ✓\n24.2 21.3 21.5 ✓\n(3)\nAverage =21.4(1)"
    rows = [f"{r} ✓" for r in TITRATION_ROWS[:3]] + TITRATION_ROWS[3:]
    question = check_reply(titration_cell(text), json.dumps(titration_reply(rows)))
    assert len(question.answer_points) == 4


def test_control_rows_each_carrying_a_bracketed_mark_are_accepted() -> None:
    text = (
        "final reading 24.2 46.5 32.7 (1)\ninitial reading 0.0 25.2 11.2 (1)\n"
        "titre 24.2 21.3 21.5 (1)\n(3)\nAverage =21.4(1)"
    )
    rows = [
        "final reading 24.2 46.5 32.7",
        "initial reading 0.0 25.2 11.2",
        "titre 24.2 21.3 21.5",
        "Average =21.4",
    ]
    question = check_reply(titration_cell(text), json.dumps(titration_reply(rows)))
    assert len(question.answer_points) == 4


def test_control_rows_carrying_mark_codes_are_accepted() -> None:
    text = (
        "M1 final readings 24.2 46.5 32.7\nM1 initial readings 0.0 25.2 11.2\n"
        "A1 titres 24.2 21.3 21.5\n(3)\nAverage =21.4(1)"
    )
    rows = [
        "final readings 24.2 46.5 32.7",
        "initial readings 0.0 25.2 11.2",
        "titres 24.2 21.3 21.5",
        "Average =21.4",
    ]
    assert check_reply(titration_cell(text), json.dumps(titration_reply(rows))).marks == 4


def test_a_block_mark_read_as_one_all_or_nothing_point_is_refused_too() -> None:
    # The saved ai-read-3 replies of four 5070 titration tables (w22 41/42 5e, w21 41/42 4f/4g): one
    # point worth the whole block. The page prints no band, so all or nothing is as unprinted as a
    # split: a student with two rows right would lose marks the scheme may give.
    cell = titration_cell()
    for block in (
        "24.2 46.5 32.7 / 0.0 25.2 11.2 / 24.2 21.3 21.5",
        "1 2 3 24.2 46.5 32.7 0.0 25.2 11.2 24.2 21.3 21.5",
    ):
        payload = reply("5e", 4, [block, "Average =21.4"], sm(pt(1), pt(2)), point_marks={1: 3})
        assert rejects_with(cell, payload).code == "block_mark"


def test_control_a_block_total_over_a_printed_band_is_not_refused_here() -> None:
    # a printed band is handled by the band checks (one point worth the tariff for "all correct")
    text = "evaporation\ncondensation\nfiltration\nall three correct = 3 marks\n(3)"
    cell = cell_of(refusal(text, qid="2", marks=3, reason="table_cells"))
    payload = reply("2", 3, ["evaporation condensation filtration"], pt(1), point_marks={1: 3})
    assert check_reply(cell, json.dumps(payload)).marks == 3


def test_control_a_pick_n_list_with_a_printed_total_is_a_cap_not_a_split() -> None:
    text = "any two from:\nidea a\nidea b\nidea c\n(2)"
    cell = cell_of(refusal(text, qid="2", marks=2, reason="other"))
    payload = reply("2", 2, ["idea a", "idea b", "idea c"], sm(pt(1), pt(2), pt(3), cap=2))
    assert check_reply(cell, json.dumps(payload)).marks == 2


def test_control_a_block_mark_of_one_is_a_marker_not_a_block() -> None:
    cell = cell_of(refusal("idea a\nidea b\n(1)", qid="2", marks=1, reason="other"))
    payload = reply("2", 1, ["idea a idea b"], pt(1))
    assert check_reply(cell, json.dumps(payload)).marks == 1


def test_control_a_cell_with_no_printed_total_is_still_one_mark_per_row() -> None:
    # decision O3 stays: the tariff beside three rows with no "(N)" line printed
    cell = cell_of(
        refusal("evaporation\ncondensation\nfiltration", qid="2", marks=3, reason="unmarked_rows")
    )
    payload = reply("2", 3, ["evaporation", "condensation", "filtration"], sm(pt(1), pt(2), pt(3)))
    assert [p.marks for p in check_reply(cell, json.dumps(payload)).answer_points] == [1, 1, 1]


def test_a_parsed_refusal_is_not_an_accepted_reply() -> None:
    with pytest.raises(AiReadRejected):
        parse_reply(json.dumps({"question_id": "5e", "refuse": "block_mark"}))


# --- E: a call whose cost nothing reports keeps its reservation at the bound -------------------
# The cap stays hard. A timeout or a dropped connection may have run and billed upstream, so it is
# never booked below the reservation's bound; ``--settle-open`` charges it there (review of #491).


def _timeouts() -> list[tuple[str, Exception]]:
    import anthropic
    import httpx

    from lemely.io.providers import ProviderError, ProviderTransientError
    from tests.test_ai_read_v4 import _provider_failure

    request = httpx.Request("POST", "http://127.0.0.1:3425/v1/messages")
    causes: list[BaseException] = [
        TimeoutError("timed out"),
        anthropic.APITimeoutError(request=request),
        httpx.ReadTimeout("read timed out", request=request),
    ]
    return [
        (f"{kind.__name__}<-{type(cause).__name__}", _provider_failure(kind, cause))
        for cause in causes
        for kind in (ProviderError, ProviderTransientError)
    ]


def _dropped() -> Exception:
    import anthropic
    import httpx

    from lemely.io.providers import ProviderError
    from tests.test_ai_read_v4 import _provider_failure

    request = httpx.Request("POST", "http://127.0.0.1:3425/v1/messages")
    return _provider_failure(ProviderError, anthropic.APIConnectionError(request=request))


def test_a_timeout_keeps_its_reservation_at_the_bound_and_is_not_tried_again(
    tmp_path: Any,
) -> None:
    from tests.test_ai_read_v4 import _ledgered, plain_cell, script

    for index, (name, failure) in enumerate(_timeouts()):
        sub = tmp_path / str(index)
        sub.mkdir()
        path, ledger, client = _ledgered(sub, failure, times=2)
        assert read_cell(client, plain_cell()).reason == "call_failed", name
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        assert [r["kind"] for r in rows] == ["reserve"], name  # one call, left open
        assert ledger.spent_usd == pytest.approx(0.068), name  # charged at the bound
        assert script().lane_committed(path, "l8")[1] == 1, name


def test_a_dropped_connection_keeps_both_reservations_at_the_bound(tmp_path: Any) -> None:
    from tests.test_ai_read_v4 import _ledgered, plain_cell

    path, ledger, client = _ledgered(tmp_path, _dropped(), times=2)  # tried once more (F)
    assert read_cell(client, plain_cell()).reason == "call_failed"
    kinds = [json.loads(line)["kind"] for line in path.read_text().splitlines()]
    assert kinds == ["reserve", "reserve"]
    assert ledger.spent_usd == pytest.approx(2 * 0.068)


def test_timeouts_stop_the_run_at_the_cap(tmp_path: Any) -> None:
    from lemely.io.ai_read import AiReadStopped
    from lemely.io.providers import ProviderError
    from tests.test_ai_read_v4 import _provider_failure, plain_cell, script

    ledger = script().SpendLedger(tmp_path / "ledger.jsonl", lane="l8", max_usd=0.35)
    failures = [_provider_failure(ProviderError, TimeoutError("timed out")) for _ in range(16)]
    inner = FakeClient(failures, bound=0.0686)
    client = script().LedgeredClient(inner, ledger)
    with pytest.raises(AiReadStopped):
        for _ in range(16):
            assert read_cell(client, plain_cell()).reason == "call_failed"
    # five timeouts at $0.0686 hold $0.343 of the $0.35 cap; the sixth is never sent
    assert len(inner.requests) == 5
    assert ledger.spent_usd == pytest.approx(5 * 0.0686)


def test_a_server_error_status_still_keeps_its_reservation_at_the_bound(tmp_path: Any) -> None:
    # unchanged: a 502 / 504 may follow an upstream call that ran and billed
    from lemely.io.providers import ProviderTransientError
    from tests.test_ai_read_v4 import _HttpStatus, _ledgered, _provider_failure, plain_cell

    path, ledger, client = _ledgered(
        tmp_path, _provider_failure(ProviderTransientError, _HttpStatus(504))
    )
    assert read_cell(client, plain_cell()).reason == "call_failed"
    assert [json.loads(line)["kind"] for line in path.read_text().splitlines()] == ["reserve"]
    assert ledger.spent_usd == pytest.approx(0.068)


# --- F: one retry on a dropped connection, never on a timeout ------------------------------------
# A broken line is not a verdict on the cell, so it is tried once more. A timeout is final: the
# request may have run and billed, and the adapter treats a passed timeout the same way.


def _timeout() -> Exception:
    from lemely.io.providers import ProviderError
    from tests.test_ai_read_v4 import _provider_failure

    return _provider_failure(ProviderError, TimeoutError("timed out"))


def _status_failure(status: int) -> Exception:
    from lemely.io.providers import ProviderTransientError
    from tests.test_ai_read_v4 import _HttpStatus, _provider_failure

    return _provider_failure(ProviderTransientError, _HttpStatus(status))


def test_a_dropped_connection_is_tried_once_more_and_the_second_answer_is_read() -> None:
    from tests.test_ai_read_v4 import plain_cell, plain_reply

    client = FakeClient([_dropped(), plain_reply()])
    outcome = read_cell(client, plain_cell())
    assert outcome.status == ACCEPTED
    assert len(client.requests) == 2
    assert outcome.calls == 1  # only the call that answered is counted


def test_a_timeout_is_not_tried_again() -> None:
    from tests.test_ai_read_v4 import plain_cell, plain_reply

    for name, failure in _timeouts():
        client = FakeClient([failure, plain_reply()])
        outcome = read_cell(client, plain_cell())
        assert (outcome.status, outcome.reason) == (REJECTED, "call_failed"), name
        assert len(client.requests) == 1, name


def test_two_dropped_connections_in_a_row_are_call_failed_and_there_is_no_third_call() -> None:
    from tests.test_ai_read_v4 import plain_cell

    client = FakeClient([_dropped(), _dropped(), _dropped()])
    outcome = read_cell(client, plain_cell())
    assert (outcome.status, outcome.reason) == (REJECTED, "call_failed")
    assert len(client.requests) == 2


def test_a_dropped_connection_then_a_timeout_is_not_tried_a_third_time() -> None:
    from tests.test_ai_read_v4 import plain_cell, plain_reply

    client = FakeClient([_dropped(), _timeout(), plain_reply()])
    assert read_cell(client, plain_cell()).reason == "call_failed"
    assert len(client.requests) == 2


@pytest.mark.parametrize("status", [400, 429, 502, 504])
def test_an_error_status_is_not_retried(status: int) -> None:
    # a 4xx or 529 was refused outright; a 5xx may have been billed: neither is a broken line
    from tests.test_ai_read_v4 import plain_cell, plain_reply

    client = FakeClient([_status_failure(status), plain_reply()])
    assert read_cell(client, plain_cell()).reason == "call_failed"
    assert len(client.requests) == 1


def test_a_dropped_connection_and_a_corrective_retry_can_both_happen_in_one_cell() -> None:
    from tests.test_ai_read_v4 import plain_cell, plain_reply

    client = FakeClient([_dropped(), "not json", plain_reply()])
    outcome = read_cell(client, plain_cell())
    assert outcome.status == ACCEPTED
    assert len(client.requests) == 3


def test_a_run_stop_on_the_retry_still_stops_the_run() -> None:
    from lemely.runtime.errors import RunStopError
    from tests.test_ai_read_v4 import plain_cell

    client = FakeClient([_dropped(), RunStopError("the cost ceiling was reached")])
    with pytest.raises(RunStopError):
        read_cell(client, plain_cell())


def test_a_retried_dropped_connection_keeps_its_first_reservation_at_the_bound(
    tmp_path: Any,
) -> None:
    from tests.test_ai_read_v4 import plain_cell, plain_reply, script

    path = tmp_path / "ledger.jsonl"
    ledger = script().SpendLedger(path, lane="l8", max_usd=0.35)
    inner = FakeClient([_dropped(), plain_reply()], bound=0.0686, reply_usd=0.0012)
    client = script().LedgeredClient(inner, ledger)
    assert read_cell(client, plain_cell()).status == ACCEPTED
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["kind"] for r in rows] == ["reserve", "reserve", "settle"]
    assert [r["usd"] for r in rows if r["kind"] == "settle"] == [0.0012]
    assert ledger.spent_usd == pytest.approx(0.0686 + 0.0012)


# --- G: review 483h S2: the credited answer's own number is not a lower mark --------------------
# `_lower_number` refused one point worth the tariff when ANY number below the tariff was printed,
# so the answer "0.5" worth 2, "2.5" worth 3, "1.2 x 10^3" worth 2 and "see Fig. 1.1" were refused
# as a graded band. The unsafe rows (a band whose number is no mark form) must stay refused.


def _one_point(text: str, marks: int, answer: str | None = None) -> tuple[Any, dict[str, Any]]:
    cell = cell_of(refusal(text, qid="2", marks=marks, reason="other"))
    return cell, reply(
        "2", marks, [answer if answer is not None else text], pt(1), point_marks={1: marks}
    )


@pytest.mark.parametrize(
    ("text", "marks", "answer"),
    [
        ("0.5 ;", 2, "0.5"),
        ("2.5 ;", 3, "2.5"),
        ("1.2 \u00d7 10\u00b3 ;", 2, "1.2 \u00d7 10\u00b3"),  # 1.2 x 10^3, multiplication sign
        (
            "area of the shaded region (see Fig. 1.1) ;",
            2,
            "area of the shaded region (see Fig. 1.1)",
        ),
        ("answer from Table 1 ;", 2, "answer from Table 1"),
    ],
)
def test_the_credited_answers_own_number_or_a_figure_reference_is_no_lower_mark(
    text: str, marks: int, answer: str
) -> None:
    cell, payload = _one_point(text, marks, answer)
    assert check_reply(cell, json.dumps(payload)).marks == marks


@pytest.mark.parametrize(
    ("text", "marks", "answer"),
    [
        # a band whose number is no mark form: the line is the point's own text, but it says a rule
        ("one for two or three ;", 2, "one for two or three"),
        ("otherwise one ;", 2, "otherwise one"),
        ("0, 1 or 2 ;", 2, "0, 1 or 2"),
        ("- 1 ;", 2, "- 1"),
        ("0.5 each ;", 2, "0.5 each"),
        # the credited line is not alone: the same number printed on another line
        ("0.5 ;\n0.5 for two correct", 2, "0.5"),
        ("0.5 ;\n0.5 each", 2, "0.5"),
        # a bare lower decimal on another row is a mark the one point cannot say
        ("2.5 ;\n1.5", 3, "2.5"),
        # an integer answer keeps the old rule (a bare 1 may be a band row)
        ("1 ;", 2, "1"),
        # the same text printed twice: which line is the answer is not known
        ("0.5 ;\n0.5 ;", 2, "0.5"),
        # a lower mark in a form the mark check reads, beside a decimal answer
        ("2.5 ;\ntwo correct = 1 mark", 3, "2.5"),
        ("2.5 ;\nFig. 1.1 (1)", 3, "2.5"),
    ],
)
def test_a_graded_band_whose_number_is_no_mark_form_stays_refused(
    text: str, marks: int, answer: str
) -> None:
    cell, payload = _one_point(text, marks, answer)
    assert rejects_with(cell, payload).code in {"reason_shape", "points_missing"}


def test_a_figure_reference_never_hides_a_printed_band() -> None:
    text = "answer (see Fig. 1.1) ;\nall four correct = 2 marks\ntwo correct = 1 mark"
    cell, payload = _one_point(text, 2, "answer")
    assert rejects_with(cell, payload).code == "reason_shape"


def test_a_decimal_answer_in_guidance_is_not_masked() -> None:
    # only the rows can hold the credited answer; a number in the guidance column is a rule
    cell = cell_of(refusal("0.5 ;", qid="2", marks=2, reason="other", guidance="0.5 each"))
    payload = reply("2", 2, ["0.5"], pt(1), point_marks={1: 2})
    assert rejects_with(cell, payload).code == "reason_shape"


# --- H: Opus recheck of the ai-read-5 holdout: a pool beside routes over-credits (3c_ii) ---------
# 0610_w25_ms_43 3c_ii prints "any one from 1-3", then "any two from 4 5 OR 6 7 OR 8 9 OR 10 11"
# for 2 marks. The read sum[cap 2](pool[cap 1](p1..p3), best(four routes)) gives 2 to "hairs" (p2)
# plus "thick waxy cuticle" (p11); the key gives 1. 245 of 4096 answer subsets over-credit.

_ROUTES_CELL = (
    "any one from:\n1 inner surface of leaf is folded / AW ;\n2 hairs / AW ;\n"
    "3 sunken stomata or stomata in, pits / AW ;\nany two from:\n"
    "4 trap moist air / water vapour / reduce air, flow / movement ;\n"
    "5 reduce water (vapour) diffusion gradient (out of stomata) ;\nOR\n"
    "6 curled / rolled / AW, leaf ;\n"
    "7 (rolling) traps air / reduce air movement / shields leaf from heat / reduces\n"
    "exposed surface ;\n8 reduce water (vapour) diffusion gradient (out of stomata) ;\nOR\n"
    "9 few stomata ;\n10 few sites where water exits the leaf / AW ;\nOR\n"
    "11 thick (waxy) cuticle ;\n"
    "12 reduces evaporation (from the leaf surface) / creates a waterproof layer ;"
)
_ROUTES_TEXTS = [
    "inner surface of leaf is folded / AW",
    "hairs / AW",
    "sunken stomata or stomata in, pits / AW",
    "trap moist air / water vapour / reduce air, flow / movement",
    "reduce water (vapour) diffusion gradient (out of stomata)",
    "curled / rolled / AW, leaf",
    "(rolling) traps air / reduce air movement / shields leaf from heat / reduces exposed surface",
    "reduce water (vapour) diffusion gradient (out of stomata)",
    "few stomata",
    "few sites where water exits the leaf / AW",
    "thick (waxy) cuticle",
    "reduces evaporation (from the leaf surface) / creates a waterproof layer",
]


def _routes_cell() -> Any:
    return cell_of(refusal(_ROUTES_CELL, qid="3c_ii", marks=2, reason="bare_or", parent="3c"))


def _routes(*groups: tuple[int, ...]) -> list[dict[str, Any]]:
    return [sm(*(pt(n) for n in group), cap=2) for group in groups]


_FOUR_ROUTES = ((4, 5), (6, 7, 8), (9, 10), (11, 12))


def _routes_reply(root: dict[str, Any]) -> dict[str, Any]:
    return reply("3c_ii", 2, _ROUTES_TEXTS, root)


def test_the_saved_ai_read_5_read_of_3c_ii_a_pool_beside_routes_is_refused() -> None:
    root = sm(sm(pt(1), pt(2), pt(3), cap=1), best(*_routes(*_FOUR_ROUTES)), cap=2)
    caught = rejects_with(_routes_cell(), _routes_reply(root))
    assert caught.code == "pool_beside_routes"
    assert "pool" in caught.detail and "routes" in caught.detail


def test_the_same_pool_beside_routes_in_either_order_or_without_the_outer_cap_is_refused() -> None:
    routes = best(*_routes(*_FOUR_ROUTES))
    for root in (
        sm(routes, sm(pt(1), pt(2), pt(3), cap=1), cap=2),
        sm(sm(pt(1), pt(2), pt(3), cap=1), routes),
    ):
        assert rejects_with(_routes_cell(), _routes_reply(root)).code == "pool_beside_routes"


def test_the_ai_read_4_read_of_3c_ii_routes_with_the_pool_in_the_first_one_is_accepted() -> None:
    # best of four routes, each capped at the tariff, the lead-in pool inside route one only:
    # the shape the Opus check judged right (it scores 1 for "hairs ; thick waxy cuticle")
    first = sm(sm(pt(1), pt(2), pt(3), cap=1), pt(4), pt(5), cap=2)
    root = best(first, *_routes(*_FOUR_ROUTES[1:]))
    assert check_reply(_routes_cell(), json.dumps(_routes_reply(root))).marks == 2


def _rule(root: dict[str, Any]) -> Any:
    from lemely.core.scoring_rules import ScoringRule

    return ScoringRule.model_validate({"version": 1, "root": root})


_ONE_MARK_EACH = {f"p{n}": 1 for n in range(1, 21)}


def _pool_beside_routes(root: dict[str, Any], tariff: int) -> str | None:
    from lemely.io.ai_read import pool_beside_routes

    return pool_beside_routes(_rule(root), _ONE_MARK_EACH, tariff)


@pytest.mark.parametrize(
    ("root", "tariff"),
    [
        (best(*_routes((1, 2), (3, 4))), 2),  # a lone best of routes
        (sm(pt(1), pt(2), pt(3), cap=1), 1),  # a lone pool
        (sm(pt(1), pt(2), pt(3), pt(4)), 4),  # a sum of independent rows (a per-row table)
        (sm(pt(1), pt(2), pt(3), pt(4), cap=2), 2),  # any two from four (1b_iii, 2b, 4b_ii)
        (sm(pt(1), sm(pt(2), pt(3), pt(4), cap=2)), 3),  # a point and a pool (5c)
        (sm(sm(pt(1), pt(2), cap=2), sm(pt(3), pt(4), pt(5), pt(6), cap=2), cap=4), 4),
        (sm(pt(1), sm(pt(2), pt(3), pt(4), pt(5), pt(6), cap=3), pt(7), pt(8)), 6),  # s26_ms_41
        (sm(pt(1), best(pt(2), pt(3)), pt(4), cap=3), 3),  # "not in combination": a best of points
        (sm(pt(1), best(sm(pt(2), pt(3)), sm(pt(4), pt(5)))), 3),  # a point, then OR routes
        (sm(sm(pt(1), pt(2), pt(3)), best(*_routes((4, 5), (6, 7)))), 2),  # an uncapped group
        (sm(sm(pt(1), pt(2), cap=2), best(*_routes((3, 4), (5, 6)))), 2),  # a cap that is no cap
        (best(sm(sm(pt(1), pt(2), pt(3), cap=1), pt(4), cap=2), sm(pt(5), pt(6), cap=2)), 2),
        # the pool and the routes are marks of their own: the routes cannot fill the sum alone
        (sm(sm(pt(1), pt(2), pt(3), cap=1), best(*_routes((4, 5), (6, 7))), cap=4), 4),
        # the 0610 paper 5 / 6 plan questions (b03 and b06 of the L8 batches), 6 marks: routes
        # worth 2 or 3, "max two from the variables", rows of their own
        (
            sm(
                best(sm(pt(1), pt(2)), sm(pt(3), pt(4))),
                pt(5),
                sm(pt(6), pt(7), pt(8), pt(9), pt(10), cap=2),
                pt(11),
                pt(12),
                pt(13),
                cap=6,
            ),
            6,
        ),
        (
            sm(
                pt(1),
                best(sm(pt(2), pt(3)), sm(pt(4), pt(5), pt(6))),
                pt(7),
                sm(pt(8), pt(9), pt(10), pt(11), pt(12), cap=2),
                pt(13),
                pt(14),
                pt(15),
                cap=6,
            ),
            6,
        ),
    ],
)
def test_the_shapes_the_other_accepted_cells_use_and_independent_marks_are_not_refused(
    root: dict[str, Any], tariff: int
) -> None:
    assert _pool_beside_routes(root, tariff) is None


@pytest.mark.parametrize(
    "root",
    [
        sm(sm(pt(1), pt(2), pt(3), cap=1), best(*_routes((4, 5), (6, 7)))),
        sm(best(*_routes((4, 5), (6, 7))), sm(pt(1), pt(2), pt(3), cap=2), pt(8)),
        # deeper in the rule: a sum under a best, a pool and routes as its children
        best(
            sm(sm(pt(1), pt(2), pt(3), cap=1), best(*_routes((4, 5), (6, 7)))),
            sm(pt(8), pt(9), cap=2),
        ),
        # a route that is itself a sum with a point in it is still a route
        sm(sm(pt(1), pt(2), pt(3), cap=1), best(sm(pt(4), pt(5)), pt(6))),
        # a cap at the tariff
        sm(sm(pt(1), pt(2), pt(3), cap=1), best(*_routes((4, 5), (6, 7))), cap=2),
    ],
)
def test_a_capped_pool_beside_routes_that_fill_the_sum_is_found_anywhere_in_the_rule(
    root: dict[str, Any],
) -> None:
    assert _pool_beside_routes(root, 2) is not None


# --- I: Opus recheck of the ai-read-5 holdout: a printed extra-answer rule with no penalty node ---
# 0610 paper 5/6 4a_i prints "J ; / F ;" for 2 marks and the guidance "R each additional letter".
# The read was a flat sum(J, F): "J ; F, K" scored 2 (the scheme gives 1) and "J, K ; F, L" scored 2
# (the scheme gives 0), because the rule that cancels an extra letter was dropped from the tree.

_LETTERS_CELL_TEXT = "J ;\nF ;"


def _letters_cell(
    guidance: str | None = "R each additional letter", text: str = _LETTERS_CELL_TEXT
):
    return cell_of(refusal(text, qid="4a_i", marks=2, reason="guidance_rule", guidance=guidance))


def _letters_reply(
    root: dict[str, Any] | None = None, texts: list[str] | None = None
) -> dict[str, Any]:
    return reply("4a_i", 2, texts or ["J", "F"], root or sm(pt(1), pt(2)))


def test_the_saved_4a_i_read_a_flat_sum_beside_each_additional_letter_is_refused() -> None:
    caught = rejects_with(_letters_cell(), _letters_reply())
    assert caught.code == "extra_answer_rule_no_penalty"
    assert "each additional" in caught.detail


@pytest.mark.parametrize(
    "guidance",
    [
        "R each additional letter",
        "R any extra answer",
        "reject each extra letter",
        "any extra letters cancel a mark",
        "-1 for each extra answer",
        "additional ticks cancel marks",
        "extra answers cancel marks",
    ],
)
def test_an_extra_answer_rule_in_any_of_its_printed_forms_needs_a_penalty_node(
    guidance: str,
) -> None:
    assert rejects_with(_letters_cell(guidance), _letters_reply()).code == (
        "extra_answer_rule_no_penalty"
    )


def test_the_rule_is_found_in_the_rows_when_the_cell_has_no_guidance_column() -> None:
    cell = _letters_cell(None, "J ;\nF ;\nR each additional letter")
    assert rejects_with(cell, _letters_reply()).code == "extra_answer_rule_no_penalty"


@pytest.mark.parametrize(
    "guidance",
    [
        None,
        "A both letters in either order",
        "I each additional correct letter",
        "ignore each additional correct answer",
        "each additional correct answer is not credited",
        "R decreases",
        "mark the first two letters only",
    ],
)
def test_a_cell_with_no_printed_extra_answer_rule_is_read_as_before(guidance: str | None) -> None:
    assert check_reply(_letters_cell(guidance), json.dumps(_letters_reply())).marks == 2


def test_a_tree_that_has_a_penalty_node_keeps_the_rule_as_it_is_modelled() -> None:
    from tests.test_ai_read_v4 import TICK_POINTS, TICK_TEXT

    cell = cell_of(
        refusal(TICK_TEXT, qid="3c_ii", marks=3, reason="other", guidance="R each additional tick")
    )
    payload = reply(
        "3c_ii",
        3,
        [*TICK_POINTS, "breasts develop", "menstruation begins", "pelvis widens"],
        {
            "kind": "penalty",
            "base": sm(pt(1), pt(2), pt(3)),
            "extras": [pt(4), pt(5), pt(6)],
            "allowed": 3,
            "per": 1,
        },
        point_marks={4: 0, 5: 0, 6: 0},
    )
    assert check_reply(cell, json.dumps(payload)).marks == 3


def test_a_tree_that_has_a_cover_node_is_not_refused_for_the_rule() -> None:
    from tests.test_ai_read import SECTION_POINTS, SECTION_TEXT, section_root

    cell = cell_of(refusal(SECTION_TEXT, guidance="R each additional answer"))
    payload = reply("4", 6, SECTION_POINTS, section_root())
    assert check_reply(cell, json.dumps(payload)).marks == 6


def test_a_phrase_inside_a_credited_points_own_text_is_an_answer_not_a_rule() -> None:
    text = "each additional layer of insulation reduces heat loss ;\nsurface area is smaller ;"
    cell = cell_of(refusal(text, qid="2", marks=2, reason="other"))
    payload = reply(
        "2",
        2,
        ["each additional layer of insulation reduces heat loss", "surface area is smaller"],
        sm(pt(1), pt(2)),
    )
    assert check_reply(cell, json.dumps(payload)).marks == 2


def test_the_phrase_beside_a_credited_point_that_does_not_contain_it_still_refuses() -> None:
    # the credited point says something else; the rule is printed on its own line
    text = "J ;\nF ;\nR each additional letter"
    cell = cell_of(refusal(text, qid="4a_i", marks=2, reason="guidance_rule"))
    assert rejects_with(cell, _letters_reply()).code == "extra_answer_rule_no_penalty"


def test_a_numbered_line_of_a_credited_answers_own_wording_is_not_a_rule() -> None:
    text = "1 each additional layer of insulation reduces heat loss ;\n2 surface area is smaller ;"
    cell = cell_of(refusal(text, qid="2", marks=2, reason="other"))
    payload = reply(
        "2",
        2,
        ["each additional layer of insulation reduces heat loss", "surface area is smaller"],
        sm(pt(1), pt(2)),
    )
    assert check_reply(cell, json.dumps(payload)).marks == 2


def test_a_credited_point_that_says_each_additional_does_not_hide_a_rule_on_another_line() -> None:
    text = "each additional layer of insulation reduces heat loss ;\nsurface area is smaller ;"
    cell = cell_of(
        refusal(text, qid="2", marks=2, reason="other", guidance="R each additional answer")
    )
    payload = reply(
        "2",
        2,
        ["each additional layer of insulation reduces heat loss", "surface area is smaller"],
        sm(pt(1), pt(2)),
    )
    assert rejects_with(cell, payload).code == "extra_answer_rule_no_penalty"


@pytest.mark.parametrize(
    "heading",
    [
        "any additional points:",
        "any additional valid points:",
        "each additional marking point:",
        "any extra ideas:",
    ],
)
def test_an_avp_heading_is_not_an_extra_answer_rule(heading: str) -> None:
    # 0610 paper 5 / 6 plan questions head their AVP lines "any additional points:"
    text = f"idea A ;\nidea B ;\n{heading}\nAVP ;"
    cell = cell_of(refusal(text, qid="2", marks=3, reason="other"))
    payload = reply("2", 3, ["idea A", "idea B", "AVP"], sm(pt(1), pt(2), pt(3)))
    assert check_reply(cell, json.dumps(payload)).marks == 3


# --- J: the parser's joiners and glued table headers are no reason to refuse a point's text -------
# The 2026-12-10 live read: 90 cells were refused text_not_in_source. The parser joins the cells
# of a table row with ": " and keeps the column header inside every row ("uterus: letter in fig.
# 7.1 A, function ..."), and the reader copies the answer without them ("uterus: A"). A reply
# whose words are the cell's words in the cell's order passes when what it skips is a header that
# repeats down
# the rows. A word the cell does not print, a moved word, a changed number or sign, an inserted
# negation, a skipped rule word and a tick the cell does not print are still refused.


def _printed_in(text: str, cell: str, *, after_negation: bool = False) -> bool:
    from lemely.io import ai_read

    return bool(ai_read._printed(text, ai_read._fold(cell), after_negation=after_negation))


#: 0610_s23_ms_31 7a, as the parser wrote it.
_ORGANS = (
    "lungs ;: letter E ;, function excretes carbon dioxide from the body\n"
    "heart: letter B, function pumps blood ;\n"
    "(urinary) bladder ;: letter F, function stores urine\n"
    "kidney ;: letter A ;, function excretes urea, excess water and ions"
)
#: 0610_m23_ms_42 2b: a three-row table whose column headers are glued into every row.
_ENZYMES = (
    "lipase: protein fats / oils / lipids, amino acids / peptides fatty acid and glycerol\n"
    "trypsin: protein protein, amino acids / peptides amino acids / peptides\n"
    "maltase: protein maltose, amino acids / peptides glucose"
)
#: 0610_m23_ms_32 6b: a matching list, its letters on their own lines.
_MATCHING = (
    "combustion\nA\ndecomposition\nB\nformation of fossil fuel\nC\nphotosynthesis\nD\nrespiration"
)
#: Two rows with the same glued header words ("letter in fig. 7.1", "function").
_HEADED = (
    "heart: letter in fig. 7.1 B, function pumps blood ;\n"
    "lungs: letter in fig. 7.1 E, function excretes carbon dioxide ;"
)
#: The same two rows with a header that holds no number ("letter in figure", "function").
_HEADED_WORDS = (
    "heart: letter in figure B, function pumps blood ;\n"
    "lungs: letter in figure E, function excretes carbon dioxide ;"
)


@pytest.mark.parametrize(
    ("text", "cell"),
    [
        ("lungs: letter E", _ORGANS),  # whitespace before the joiner
        ("kidney: letter A", _ORGANS),
        ("C: photosynthesis", _MATCHING),  # ":" the cell does not print between two lines
        ("lipase: fats / oils / lipids, fatty acid and glycerol", _ENZYMES),  # glued headers
        ("trypsin: protein, amino acids / peptides", _ENZYMES),
        ("maltase: maltose, glucose", _ENZYMES),
        ("heart: B", _HEADED_WORDS),  # a repeated header of words
        ("lungs: E", _HEADED_WORDS),
        ("heart: B, pumps blood", _HEADED_WORDS),  # two stretches skipped, both repeated
        (
            "Information is transported by neurones. ✓",
            "Information is transported by neurones.: ✓ ;",
        ),
        ("rate (of reaction) increases", "the rate of reaction increases ;"),
    ],
)
def test_a_reply_that_differs_from_the_cell_only_by_joiners_or_glued_headers_is_printed(
    text: str, cell: str
) -> None:
    assert _printed_in(text, cell)


@pytest.mark.parametrize(
    ("text", "cell"),
    [
        ("pepsin: protein, amino acids / peptides", _ENZYMES),  # a word the cell does not print
        ("A: combustion", _MATCHING),  # the same words, the other way round
        ("B: respiration", _MATCHING),  # re-paired: what lies between them is no header
        ("D: formation of fossil fuel", _MATCHING),
        ("heart: pumps blood", _ORGANS),  # skips "letter B function": printed once, not a header
        ("heart: E", _HEADED),  # a letter from another row
        ("5 mol", "15 mol of gas ;"),  # a number is whole
        ("x < 5", "x > 5 ;"),  # an inequality is not a joiner
        ("x = 3.2", "x = -3.2 ;"),  # a minus sign is part of the number
        ("credit: heat", "do not credit heat ;"),  # the match may not follow a negation
        ("credit: heat", "doesn't credit heat ;"),
        ("credit: heat", "not (credit heat) ;"),
        ("Information is transported by neurones. ✓", "Information is transported by neurones. ;"),
        ("uterus: A", "uterus: function A ;\nlungs: B ;"),  # "function" is printed once
        ("heart: valve", "heart: not valve ;\nlungs: not valve ;"),  # a rule word is never skipped
        ("heart: valve", "heart: only valve ;\nlungs: only valve ;"),
        ("heart: valve", "heart: 1 2 valve ;\nlungs: 1 2 valve ;"),  # only numbers are no header
        # review of #491: a skipped stretch with a number in it is never a header, even repeated
        ("heart: B", _HEADED),  # "letter in fig. 7.1" holds a number
        ("heart: B, pumps blood", _HEADED),
        (
            "temperature rate fast",
            "temperature 30 degrees rate fast ;\ntemperature 30 degrees rate fast ;",
        ),
        # review of #491: words that flip what a row credits are never skipped
        ("heat energy", "heat wrong energy ; light wrong energy ;"),
        (
            "A gains no credit",
            "A: incorrect answer gains no credit ; B: incorrect answer gains no credit ;",
        ),
        ("heat energy", "heat partial energy ;\nlight partial energy ;"),
        ("heat energy", "heat but energy ;\nlight but energy ;"),
        ("heart: valve", "heart: a an valve ;\nlungs: a an valve ;"),  # no word of three letters
        ("heart blood", "lungs ;"),  # nothing of the reply is in the cell
    ],
)
def test_a_reply_with_a_word_moved_missing_changed_or_negated_is_still_not_printed(
    text: str, cell: str
) -> None:
    assert not _printed_in(text, cell)


def test_a_reject_or_ignore_string_is_not_relaxed() -> None:
    # the lists keep the strict check: a relaxed one would let a rule line pass as an answer
    assert not _printed_in("lungs: letter E", _ORGANS, after_negation=True)
    assert _printed_in("lungs: letter E", _ORGANS)


def test_a_long_reply_is_not_an_exponential_search() -> None:
    cell = " ".join(["table"] * 60) + " end"
    reply = " ".join(["table"] * 40) + " absent"
    assert not _printed_in(reply, cell)  # must return, not hang


def _headed_cell() -> Any:
    return cell_of(refusal(_HEADED_WORDS, qid="7a", marks=2, reason="table_cells"))


def test_a_table_read_without_its_glued_headers_is_accepted_as_a_cell() -> None:
    payload = reply("7a", 2, ["heart: B", "lungs: E"], sm(pt(1), pt(2)))
    assert [p.marks for p in check_reply(_headed_cell(), json.dumps(payload)).answer_points] == [
        1,
        1,
    ]


def test_a_table_read_with_the_answers_of_two_rows_swapped_is_refused() -> None:
    payload = reply("7a", 2, ["heart: E", "lungs: B"], sm(pt(1), pt(2)))
    assert rejects_with(_headed_cell(), payload).code == "text_not_in_source"


def test_an_accept_string_is_relaxed_the_same_way_and_a_foreign_one_is_not() -> None:
    ok = reply("7a", 2, ["heart: B", "lungs: E"], sm(pt(1), pt(2)))
    ok["points"][0]["accept"] = ["heart: B, pumps blood"]
    assert check_reply(_headed_cell(), json.dumps(ok)).marks == 2
    bad = reply("7a", 2, ["heart: B", "lungs: E"], sm(pt(1), pt(2)))
    bad["points"][0]["accept"] = ["heart: pumps water"]
    assert rejects_with(_headed_cell(), bad).code == "text_not_in_source"


# --- K: a cell that prints "R each additional <noun>" over exact answers gets a penalty node ------
# The 2026-12-10 live read: 35 cells (0610 P3 circle / tick / line picks, one P4, one holdout)
# were read as a flat sum and rightly refused extra_answer_rule_no_penalty, because the ai-read-5
# prompt told the reader to leave the penalty out when the cell prints no wrong rows. The scheme
# prints only the right answers, so the one extra the penalty can name is the guidance wording.


def _circle_cell(guidance: str = "R each additional circle") -> Any:
    return cell_of(
        refusal("lipase ;", qid="3c_i", marks=1, reason="guidance_rule", guidance=guidance)
    )


def _circle_reply(noun: str = "circle", *, penalty: bool = True) -> dict[str, Any]:
    payload = reply("3c_i", 1, ["lipase"], sm(pt(1)))
    if penalty:
        payload["points"].append(
            {
                "id": "p2",
                "text": f"each additional {noun}",
                "marks": 0,
                "accept": [],
                "underlined": [],
                "owtte": False,
            }
        )
        payload["rule"]["root"] = {
            "kind": "penalty",
            "base": payload["rule"]["root"],
            "extras": [{"kind": "point", "point_id": "p2"}],
            "allowed": 1,
            "per": 1,
        }
    return payload


def test_the_ai_read_5_prompt_writes_the_penalty_even_when_no_wrong_row_is_printed() -> None:
    system = " ".join(v5_system().split())
    assert "Never leave the penalty out of a cell that prints" in system
    assert (
        'whose text is the printed guidance wording, for example "each additional circle"' in system
    )
    assert "leave the penalty out: the guidance stays on the question as printed" not in system


def test_the_frozen_ai_read_4_prompt_still_leaves_the_penalty_out() -> None:
    system = " ".join(str(prompts().AI_READ_SYSTEM_V4).split())
    assert "leave the penalty out: the guidance stays on the question as printed" in system


def test_an_ai_read_5_example_teaches_the_one_synthetic_extra() -> None:
    examples = [
        e for e in prompts().AI_READ_EXAMPLES_V5 if e.guidance == "R each additional circle"
    ]
    assert len(examples) == 1
    cell = cell_of(
        refusal(
            examples[0].text,
            qid=examples[0].question_id,
            marks=examples[0].marks,
            reason=examples[0].reason,
            guidance=examples[0].guidance,
        )
    )
    question = check_reply(cell, json.dumps(examples[0].reply))
    assert question.marks == 1


def test_a_flat_sum_beside_each_additional_circle_is_still_refused() -> None:
    assert rejects_with(_circle_cell(), _circle_reply(penalty=False)).code == (
        "extra_answer_rule_no_penalty"
    )


@pytest.mark.parametrize(
    ("noun", "guidance"),
    [
        ("circle", "R each additional circle"),
        ("tick", "R each additional tick"),
        ("line", "R each additional line"),
        ("letter", "R each additional letter"),
        ("element", "R each additional element"),
    ],
)
def test_one_zero_mark_extra_worded_like_the_guidance_makes_the_penalty_readable(
    noun: str, guidance: str
) -> None:
    question = check_reply(_circle_cell(guidance), json.dumps(_circle_reply(noun)))
    assert question.marks == 1
    assert question.notes == guidance


def test_an_extra_worded_with_a_noun_the_cell_does_not_print_is_refused() -> None:
    assert rejects_with(_circle_cell(), _circle_reply("box")).code == "text_not_in_source"


# --- L: the runner can read only the cells a file names ------------------------------------------


def _prepared_with(*ids: str) -> Any:
    from tests.test_ai_read_v4 import script

    prepared = script().PreparedStem("0610_s23_ms_32")
    prepared.cells = [
        cell_of(refusal("lipase ;", qid=qid, marks=1, reason="guidance_rule")) for qid in ids
    ]
    for cell in prepared.cells:
        object.__setattr__(cell, "stem", "0610_s23_ms_32")
    return prepared


def test_a_cells_file_names_stem_and_question_pairs(tmp_path: Any) -> None:
    from tests.test_ai_read_v4 import script

    path = tmp_path / "cells.txt"
    path.write_text("# the 35\n0610_s23_ms_32 3c_i\n\n0610_s23_ms_32 4a_i  # a tick\n")
    assert script().load_cell_filter(path) == {
        ("0610_s23_ms_32", "3c_i"),
        ("0610_s23_ms_32", "4a_i"),
    }


@pytest.mark.parametrize("body", ["", "# nothing\n", "0610_s23_ms_32\n", "a b c\n"])
def test_a_cells_file_with_no_cell_or_a_bad_line_stops_the_run(tmp_path: Any, body: str) -> None:
    from tests.test_ai_read_v4 import script

    path = tmp_path / "cells.txt"
    path.write_text(body)
    with pytest.raises(script().AiReadStopped):
        script().load_cell_filter(path)


def test_only_the_named_cells_are_kept() -> None:
    from tests.test_ai_read_v4 import script

    prepared = _prepared_with("3c_i", "4a_i", "5a")
    missing = script().keep_only_cells(
        [prepared], {("0610_s23_ms_32", "4a_i"), ("other_stem", "5a")}
    )
    assert [c.refusal.question_id for c in prepared.cells] == ["4a_i"]
    assert missing == [("other_stem", "5a")]  # named, but not a refused cell: the caller warns


def test_every_named_cell_found_leaves_nothing_to_warn_about() -> None:
    from tests.test_ai_read_v4 import script

    prepared = _prepared_with("3c_i", "4a_i")
    assert script().keep_only_cells([prepared], {("0610_s23_ms_32", "3c_i")}) == []
