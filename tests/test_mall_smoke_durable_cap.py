"""M-ALL smoke: the durable $40 programme cap, the Haiku-and-magpie-only rule, and resume.

Free: no network, no model call, no database. Owner decision 54 (2026-12-08): all M-ALL runs
together may spend up to $40, counting runs 1 and 2 ($5.13) and an unrecorded ~$0.09 request.

Every guard below has a test that fails when the guard is broken (shown by a mutation run, not
by these tests alone): the cap boundary, the hold after a crash, the model refusal, the endpoint
refusal, the connection-error burst, and ``--resume`` skipping only successful paths.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from lemely.core.schemas import AIMarkResponse
from lemely.io.cost_ledger import CostLedger
from lemely.io.gemini import record_calls
from lemely.runtime.errors import CostCeilingError
from scripts.mall_smoke import probe as probe_module
from scripts.mall_smoke import run_smoke
from scripts.mall_smoke.guard import (
    CONNECTION_BURST_LIMIT,
    GATEWAY_DUMMY_KEY,
    GATEWAY_WIRE_MODEL,
    UPSTREAM_ATTEMPT_FACTOR,
    GuardedAnthropic,
    SmokeGuardClient,
    SpendGuard,
    build_gateway_client,
    gateway_refusal,
)
from scripts.mall_smoke.spend_ledger import (
    ALLOWED_MODEL,
    PROGRAM_CAP_USD,
    SEEDS,
    CapExceeded,
    DurableLedger,
    LedgerError,
    ModelRefused,
)
from tests.test_anthropic_adapter import (
    _VALID_MARK,
    _FakeAnthropic,
    _message,
    _settings,
    _status_error,
)
from tests.test_mall_smoke_harness import STEM, _jsonl, _paper

REPO = Path(__file__).resolve().parents[1]
SEED_TOTAL = 3.14261959 + 1.99054362 + 0.09
_KW: dict[str, Any] = {
    "model": ALLOWED_MODEL,
    "max_tokens": 1_000,
    "messages": [{"role": "user", "content": "hi"}],
}


@pytest.fixture(autouse=True)
def _no_recorder_leaks() -> Any:
    with record_calls():
        yield


def _ledger(tmp_path: Path, cap: float = PROGRAM_CAP_USD) -> DurableLedger:
    ledger = DurableLedger(tmp_path / "program-ledger.jsonl", cap)
    ledger.init()
    return ledger


def _guard(tmp_path: Path, durable: DurableLedger | None) -> SpendGuard:
    return SpendGuard(
        ledger=CostLedger(tmp_path / "copy.json"),
        ceiling_usd=1_000.0,
        start_usd=0.0,
        durable=durable,
    )


def _offline(fake: Any, guard: SpendGuard) -> GuardedAnthropic:
    return GuardedAnthropic(fake, guard, offline=True)


# --------------------------------------------------------------------------------------
# The durable ledger
# --------------------------------------------------------------------------------------


def test_init_seeds_runs_one_and_two_and_the_unrecorded_request(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    assert ledger.committed_usd() == pytest.approx(SEED_TOTAL, abs=1e-9)
    assert ledger.committed_usd() == pytest.approx(5.22316321, abs=1e-9)
    assert [s[0] for s in SEEDS] == ["run-1", "run-2", "unrecorded-inflight"]
    lines = ledger.path.read_text(encoding="utf-8").splitlines()
    ledger.init()  # idempotent: no second set of seeds
    assert ledger.path.read_text(encoding="utf-8").splitlines() == lines
    init = json.loads(lines[0])
    assert init["kind"] == "init" and init["cap_usd"] == 40.0 and "decision 54" in init["authority"]


def test_the_cap_cannot_be_set_above_forty(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="approved"):
        DurableLedger(tmp_path / "l.jsonl", 40.01)


def test_the_cap_refuses_at_the_boundary(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    room = PROGRAM_CAP_USD - ledger.committed_usd()
    size = ledger.path.stat().st_size
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, room + 0.001)  # one tenth of a cent over
    assert ledger.path.stat().st_size == size  # a refusal writes nothing
    ledger.reserve(ALLOWED_MODEL, room)  # exactly to the cap is allowed
    assert ledger.committed_usd() == pytest.approx(PROGRAM_CAP_USD, abs=1e-9)
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, 0.0001)  # nothing more fits


def test_a_reservation_counts_against_the_cap_until_it_settles_lower(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    room = PROGRAM_CAP_USD - ledger.committed_usd()
    first = ledger.reserve(ALLOWED_MODEL, room - 1.0)
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, 1.5)  # the in-flight hold is committed
    ledger.settle(first, 0.25)  # reply proved a small charge
    ledger.reserve(ALLOWED_MODEL, 1.5)  # now it fits


def test_the_cap_holds_under_concurrent_reservations(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    room = PROGRAM_CAP_USD - ledger.committed_usd()
    each = room / 5 + 0.0001  # four fit, the fifth does not
    won: list[str] = []
    lock = threading.Lock()

    def attempt(_: int) -> None:
        try:
            rid = DurableLedger(ledger.path).reserve(ALLOWED_MODEL, each)
        except CapExceeded:
            return
        with lock:
            won.append(rid)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(attempt, range(24)))
    assert len(won) == 4  # 4 x (room/5 + 0.0001) fits, a 5th would pass the cap
    assert ledger.committed_usd() <= PROGRAM_CAP_USD + 1e-9


def test_a_crash_between_reserve_and_settle_keeps_the_hold(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    before = ledger.committed_usd()
    script = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(REPO)!r})\n"
        "from scripts.mall_smoke.spend_ledger import DurableLedger\n"
        f"L = DurableLedger({str(ledger.path)!r})\n"
        "L.reserve('claude-haiku-5-5', 0.75, tag='crash')\n"
        "os._exit(9)\n"  # dies: no settle, no cleanup, no atexit
    )
    done = subprocess.run(  # noqa: S603 - our own interpreter and a script built here
        [sys.executable, "-c", script], capture_output=True, check=False
    )
    assert done.returncode == 9, done.stderr
    assert DurableLedger(ledger.path).committed_usd() == pytest.approx(before + 0.75)
    (held,) = DurableLedger(ledger.path).unsettled()
    assert held.reserved_usd == 0.75 and held.tag == "crash"


def test_a_guarded_request_that_kills_the_process_keeps_its_hold(tmp_path: Path) -> None:
    """The real path: guard reserves durably, the process dies inside ``messages.create``."""
    ledger = _ledger(tmp_path)
    before = ledger.committed_usd()
    script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(REPO)!r})\n"
        "from lemely.io.cost_ledger import CostLedger\n"
        "from scripts.mall_smoke.guard import GuardedAnthropic, SpendGuard\n"
        "from scripts.mall_smoke.spend_ledger import DurableLedger\n"
        "class M:\n"
        "    def create(self, **kw):\n"
        "        os._exit(9)\n"
        "class Fake:\n"
        "    max_retries = 0\n"
        "    messages = M()\n"
        f"L = DurableLedger({str(ledger.path)!r})\n"
        f"copy = CostLedger(Path({str(tmp_path / 'c.json')!r}))\n"
        "g = SpendGuard(ledger=copy, ceiling_usd=1000.0, start_usd=0.0, durable=L)\n"
        "GuardedAnthropic(Fake(), g, offline=True).messages.create(\n"
        "    model='claude-haiku-5-5', max_tokens=1000,\n"
        "    messages=[{'role': 'user', 'content': 'hi'}])\n"
    )
    done = subprocess.run(  # noqa: S603 - our own interpreter and a script built here
        [sys.executable, "-c", script], capture_output=True, check=False
    )
    assert done.returncode == 9, done.stderr
    after = DurableLedger(ledger.path)
    (held,) = after.unsettled()
    assert held.reserved_usd > 0
    assert after.committed_usd() == pytest.approx(before + held.reserved_usd)


def test_a_failed_call_stays_held_until_proof_settles_it_lower(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    before = ledger.committed_usd()
    rid = ledger.reserve(ALLOWED_MODEL, 0.6)
    ledger.settle(rid, None, note="call failed, no usage")
    assert ledger.committed_usd() == pytest.approx(before + 0.6)  # still held in full
    assert [r.id for r in ledger.held()] == [rid]
    ledger.settle(rid, 0.0, note="gateway usage record shows no billed tokens")
    assert ledger.committed_usd() == pytest.approx(before)
    assert ledger.held() == []


@pytest.mark.parametrize(
    "bad_tail",
    ['{"kind": "reserve", "id": "x"', "not json at all\n", "[1, 2]\n"],
    ids=["torn-line", "garbage", "not-an-entry"],
)
def test_an_unreadable_ledger_fails_closed(tmp_path: Path, bad_tail: str) -> None:
    ledger = _ledger(tmp_path)
    with ledger.path.open("a", encoding="utf-8") as fh:
        fh.write(bad_tail)
    with pytest.raises(LedgerError):
        ledger.committed_usd()
    with pytest.raises(LedgerError):
        ledger.reserve(ALLOWED_MODEL, 0.01)


def test_a_missing_or_headless_ledger_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(LedgerError):
        DurableLedger(tmp_path / "absent.jsonl").reserve(ALLOWED_MODEL, 0.01)
    (tmp_path / "headless.jsonl").write_text(
        '{"kind": "seed", "id": "x", "usd": 0.0}\n', encoding="utf-8"
    )
    with pytest.raises(LedgerError):
        DurableLedger(tmp_path / "headless.jsonl").committed_usd()


@pytest.mark.parametrize("amount", [0.0, -1.0, float("nan"), float("inf")])
def test_a_reservation_must_be_a_positive_finite_amount(tmp_path: Path, amount: float) -> None:
    with pytest.raises(CapExceeded):
        _ledger(tmp_path).reserve(ALLOWED_MODEL, amount)


@pytest.mark.parametrize(
    "model",
    ["claude-sonnet-5-5", "gemini-3.8-flash", "claude/claude-haiku-5-5", "", "claude-haiku-5-4"],
)
def test_the_ledger_refuses_any_model_but_haiku(tmp_path: Path, model: str) -> None:
    ledger = _ledger(tmp_path)
    size = ledger.path.stat().st_size
    with pytest.raises(ModelRefused):
        ledger.reserve(model, 0.01)
    assert ledger.path.stat().st_size == size


# --------------------------------------------------------------------------------------
# The guard on top of the ledger
# --------------------------------------------------------------------------------------


def test_the_guard_holds_a_multiple_of_the_worst_case_then_settles_the_reply(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    guard = _guard(tmp_path, ledger)
    fake = _FakeAnthropic(_message("{}", input_tokens=1_000, output_tokens=200))
    _offline(fake, guard).messages.create(**_KW)
    (attempt,) = guard.attempts
    assert attempt.held_usd == pytest.approx(attempt.reserved_usd * UPSTREAM_ATTEMPT_FACTOR)
    assert UPSTREAM_ATTEMPT_FACTOR >= 3
    assert attempt.actual_usd is not None and attempt.actual_usd < attempt.reserved_usd
    # Settled: the hold is gone and the ledger carries the proven charge only.
    assert ledger.committed_usd() == pytest.approx(SEED_TOTAL + attempt.actual_usd, abs=1e-7)
    assert ledger.held() == []


def test_a_failed_request_keeps_its_full_hold_in_the_ledger(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    guard = _guard(tmp_path, ledger)
    fake = _FakeAnthropic(_status_error(500))
    with pytest.raises(anthropic.APIStatusError):
        _offline(fake, guard).messages.create(**_KW)
    (attempt,) = guard.attempts
    assert attempt.held_usd is not None
    assert ledger.committed_usd() == pytest.approx(SEED_TOTAL + attempt.held_usd, abs=1e-7)
    assert [r.reserved_usd for r in ledger.held()] == [pytest.approx(attempt.held_usd, abs=1e-7)]


def test_an_interrupt_inside_the_request_keeps_the_hold(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    guard = _guard(tmp_path, ledger)
    fake = _FakeAnthropic(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        _offline(fake, guard).messages.create(**_KW)
    (attempt,) = guard.attempts
    assert ledger.committed_usd() == pytest.approx(SEED_TOTAL + attempt.held_usd, abs=1e-7)


def test_a_reply_with_no_usage_keeps_the_hold(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    guard = _guard(tmp_path, ledger)
    fake = _FakeAnthropic(SimpleNamespace(usage=None, content=[], stop_reason="end_turn"))
    _offline(fake, guard).messages.create(**_KW)
    (attempt,) = guard.attempts
    assert ledger.committed_usd() == pytest.approx(SEED_TOTAL + attempt.held_usd, abs=1e-7)


def test_the_guard_refuses_a_request_the_cap_cannot_cover_and_sends_nothing(
    tmp_path: Path,
) -> None:
    probe_ledger = _ledger(tmp_path / "probe-dir")
    probe_guard = _guard(tmp_path, probe_ledger)
    _offline(_FakeAnthropic(_message("{}")), probe_guard).messages.create(**_KW)
    held = probe_guard.attempts[0].held_usd
    assert held is not None
    # Room for exactly one hold: the first request fits to the cent, the second does not.
    ledger = _ledger(tmp_path, cap=SEED_TOTAL + held)
    guard = _guard(tmp_path, ledger)
    fake = _FakeAnthropic(_status_error(500), _message("{}"))
    with pytest.raises(anthropic.APIStatusError):  # sent; failed; its hold stays
        _offline(fake, guard).messages.create(**_KW)
    with pytest.raises(CostCeilingError, match="durable ledger"):
        _offline(fake, guard).messages.create(**_KW)
    assert len(fake.messages.calls) == 1  # the refused request never reached the SDK
    assert ledger.committed_usd() == pytest.approx(SEED_TOTAL + held, abs=1e-7)


@pytest.mark.parametrize(
    "model", ["claude-sonnet-5-5", "gemini-3.8-flash", "claude/claude-haiku-5-5"]
)
def test_a_non_haiku_request_is_refused_at_the_request_and_sends_nothing(
    tmp_path: Path, model: str
) -> None:
    ledger = _ledger(tmp_path)
    guard = _guard(tmp_path, ledger)
    fake = _FakeAnthropic(_message("{}"))
    size = ledger.path.stat().st_size
    with pytest.raises(CostCeilingError, match="model not allowed"):
        _offline(fake, guard).messages.create(**{**_KW, "model": model})
    with pytest.raises(CostCeilingError, match="model not allowed"):
        _offline(fake, guard).messages.stream(**{**_KW, "model": model})
    assert fake.messages.calls == [] and ledger.path.stat().st_size == size


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "gemini-3.8-flash"])
def test_a_non_haiku_structured_call_is_refused_before_a_request_is_built(
    tmp_path: Path, model: str
) -> None:
    seen: list[httpx2.Request] = []
    client = _live_client(tmp_path, seen)
    with pytest.raises(CostCeilingError, match="model not allowed"):
        client.generate_structured(
            system_prompt="s",
            user_prompt="u",
            response_schema=AIMarkResponse,
            prompt_version="1",
            model=model,
            task_tag="binding_retry",
        )
    assert seen == []  # nothing left the process


def test_three_connection_errors_in_a_row_trip_the_guard(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    guard = _guard(tmp_path, ledger)
    request = httpx2.Request("POST", "http://127.0.0.1:3425/v1/messages")
    errors = [anthropic.APIConnectionError(request=request) for _ in range(CONNECTION_BURST_LIMIT)]
    fake = _FakeAnthropic(*errors, _message("{}"))
    client = _offline(fake, guard)
    for _ in errors:
        with pytest.raises(anthropic.APIConnectionError):
            client.messages.create(**_KW)
    assert guard.tripped is not None and "connection" in guard.tripped
    with pytest.raises(CostCeilingError, match="tripped"):
        client.messages.create(**_KW)
    assert len(fake.messages.calls) == CONNECTION_BURST_LIMIT  # the 4th never left


def test_a_success_or_another_error_resets_the_connection_burst(tmp_path: Path) -> None:
    guard = _guard(tmp_path, _ledger(tmp_path))
    request = httpx2.Request("POST", "http://127.0.0.1:3425/v1/messages")
    conn = anthropic.APIConnectionError(request=request)
    fake = _FakeAnthropic(conn, conn, _message("{}"), conn, conn, _status_error(500), conn)
    client = _offline(fake, guard)
    for outcome in ("conn", "conn", "ok", "conn", "conn", "status", "conn"):
        if outcome == "ok":
            client.messages.create(**_KW)
        else:
            with pytest.raises(anthropic.APIError):
                client.messages.create(**_KW)
    assert guard.tripped is None


# --------------------------------------------------------------------------------------
# Endpoint: magpie on loopback only
# --------------------------------------------------------------------------------------

_REPLY = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-haiku-5-5",
    "content": [{"type": "text", "text": json.dumps(_VALID_MARK)}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 1_000, "output_tokens": 200},
}


def _sse(reply: dict[str, Any]) -> bytes:
    """``reply`` as the Messages API streams it (the adapter streams large ``max_tokens``)."""
    start = {**reply, "content": [], "stop_reason": None}
    start["usage"] = {**reply["usage"], "output_tokens": 1}
    events = [
        ("message_start", {"type": "message_start", "message": start}),
        (
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
        ),
        (
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": reply["content"][0]["text"]},
            },
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": reply["usage"]["output_tokens"]},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events).encode()


def _transport(seen: list[httpx2.Request], status: int = 200) -> httpx2.MockTransport:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if json.loads(request.content).get("stream"):
            return httpx2.Response(
                status, headers={"content-type": "text/event-stream"}, content=_sse(_REPLY)
            )
        return httpx2.Response(status, json=_REPLY)

    return httpx2.MockTransport(handler)


def _live_client(tmp_path: Path, seen: list[httpx2.Request]) -> SmokeGuardClient:
    return SmokeGuardClient(
        _settings(str(tmp_path)),
        ledger=CostLedger(tmp_path / "copy.json"),
        ceiling_usd=1_000.0,
        start_usd=0.0,
        durable=_ledger(tmp_path),
        default_cache_mode="bypass",
        _anthropic_client=build_gateway_client(_transport(seen)),
    )


def test_the_live_client_talks_to_magpie_with_a_dummy_key_whatever_the_environment_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in {
        "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
        "ANTHROPIC_API_KEY": "sk-ant-REAL-KEY",
        "ANTHROPIC_AUTH_TOKEN": "REAL-TOKEN",
        "HTTPS_PROXY": "http://proxy.invalid:1",
        "HTTP_PROXY": "http://proxy.invalid:1",
    }.items():
        monkeypatch.setenv(name, value)
    seen: list[httpx2.Request] = []
    guard = _guard(tmp_path, _ledger(tmp_path))
    client = GuardedAnthropic(build_gateway_client(_transport(seen)), guard)
    client.messages.create(**_KW)
    (request,) = seen
    assert (request.url.scheme, request.url.host, request.url.port) == ("http", "127.0.0.1", 3425)
    assert request.headers["x-api-key"] == GATEWAY_DUMMY_KEY
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body["model"] == GATEWAY_WIRE_MODEL == "claude/claude-haiku-5-5"
    assert "REAL" not in request.headers.get("x-api-key", "")


def test_the_gateway_client_never_reads_proxy_settings_and_never_retries() -> None:
    sdk = build_gateway_client()
    assert sdk.max_retries == 0
    assert sdk._client.trust_env is False


@pytest.mark.parametrize(
    "url",
    [
        "https://api.anthropic.com",
        "http://127.0.0.1:3426",
        "https://127.0.0.1:3425",
        "http://localhost:3425",
        "http://0.0.0.0:3425",
        "http://127.0.0.1.evil.example:3425",
    ],
)
def test_a_client_pointed_anywhere_else_is_refused(tmp_path: Path, url: str) -> None:
    sdk = anthropic.Anthropic(base_url=url, api_key="x", max_retries=0)
    assert gateway_refusal(sdk) is not None
    with pytest.raises(ValueError, match=r"only http://127\.0\.0\.1:3425"):
        GuardedAnthropic(sdk, _guard(tmp_path, None))


def test_the_gateway_url_itself_is_accepted() -> None:
    assert gateway_refusal(build_gateway_client()) is None


def test_a_client_re_pointed_after_construction_is_refused_before_it_sends(
    tmp_path: Path,
) -> None:
    seen: list[httpx2.Request] = []
    ledger = _ledger(tmp_path)
    sdk = build_gateway_client(_transport(seen))
    client = GuardedAnthropic(sdk, _guard(tmp_path, ledger))
    client.messages.create(**_KW)
    size = ledger.path.stat().st_size
    sdk.base_url = "https://api.anthropic.com"  # re-pointed behind the wrapper's back
    with pytest.raises(CostCeilingError, match="endpoint not allowed"):
        client.messages.create(**_KW)
    with pytest.raises(CostCeilingError, match="endpoint not allowed"):
        client.messages.stream(**_KW)
    assert len(seen) == 1 and ledger.path.stat().st_size == size


def test_the_files_api_and_unknown_client_attributes_are_refused(tmp_path: Path) -> None:
    client = GuardedAnthropic(build_gateway_client(_transport([])), _guard(tmp_path, None))
    with pytest.raises(AttributeError, match=r"files\.upload"):
        client.files.upload(file=b"x")
    with pytest.raises(AttributeError, match="not allowed"):
        _ = client.beta


def test_the_default_live_client_is_the_gateway_client(tmp_path: Path) -> None:
    client = SmokeGuardClient(
        _settings(str(tmp_path)),
        ledger=CostLedger(tmp_path / "copy.json"),
        ceiling_usd=1_000.0,
        start_usd=0.0,
        default_cache_mode="bypass",
    )
    inner = client._raw_anthropic_client._inner
    assert gateway_refusal(inner) is None and inner.max_retries == 0


def test_a_haiku_structured_call_goes_to_the_gateway_through_the_durable_ledger(
    tmp_path: Path,
) -> None:
    seen: list[httpx2.Request] = []
    client = _live_client(tmp_path, seen)
    durable = client.guard.durable
    assert durable is not None
    client.generate_structured(
        system_prompt="s",
        user_prompt="u",
        response_schema=AIMarkResponse,
        prompt_version="1",
        model=ALLOWED_MODEL,
        task_tag="binding_second_read",
    )
    assert len(seen) == 1 and seen[0].url.port == 3425
    assert json.loads(seen[0].content)["model"] == GATEWAY_WIRE_MODEL
    assert len(client.guard.attempts) == 1 and durable.held() == []
    assert durable.committed_usd() > SEED_TOTAL  # the reply's charge is on the ledger


# --------------------------------------------------------------------------------------
# build_settings and the live preconditions
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("live", [True, False])
def test_every_model_the_run_can_name_is_haiku(tmp_path: Path, live: bool) -> None:
    settings = run_smoke.build_settings(tmp_path, 40.0, live=live)
    named = [n for n in type(settings.gemini).model_fields if n == "model" or n.endswith("_model")]
    assert set(named) <= set(run_smoke.HAIKU_ONLY_GEMINI_FIELDS), "a model field is not forced"
    for name in named:
        assert getattr(settings.gemini, name) == ALLOWED_MODEL, name
    assert settings.binding.read_model == ALLOWED_MODEL
    assert settings.binding.second_read_model == ALLOWED_MODEL
    assert settings.binding.retry_model == ALLOWED_MODEL  # the default is Sonnet
    assert settings.gemini.claude_files_api is False
    assert settings.gemini.max_retries == 0
    key = settings.anthropic_api_key
    assert key is not None and "sk-ant" not in key.get_secret_value()


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--gateway-url", "https://api.anthropic.com"], "gateway-url"),
        (["--gateway-url", "http://127.0.0.1:3426"], "gateway-url"),
        (["--model", "claude-sonnet-5-5"], "--model"),
        (["--model", "gemini-3.8-flash"], "--model"),
        (["--program-cap-usd", "40.5"], "over the approved"),
        (["--confirm-live-spend", "10"], "confirm-live-spend"),
    ],
)
def test_a_live_run_with_the_wrong_envelope_never_starts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: list[str], message: str
) -> None:
    data, _ = _paper(tmp_path)
    out = tmp_path / "out"
    base = ["--confirm-live-spend", "40", "--program-ledger", str(tmp_path / "p.jsonl")]
    argv = ["run", "--mode", "live", "--data", str(data), "--out", str(out), *base, *extra]
    assert run_smoke.main(argv) == 2
    assert message in capsys.readouterr().err
    assert not out.exists() and not (tmp_path / "p.jsonl").exists()


def test_a_live_run_with_an_unreadable_program_ledger_sends_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _ = _paper(tmp_path)
    ledger = tmp_path / "p.jsonl"
    ledger.write_text("garbage\n", encoding="utf-8")
    argv = ["run", "--mode", "live", "--data", str(data), "--out", str(tmp_path / "out")]
    argv += ["--confirm-live-spend", "40", "--program-ledger", str(ledger)]
    assert run_smoke.main(argv) == 2
    assert "program ledger unusable" in capsys.readouterr().err
    assert not (tmp_path / "out" / "runs.jsonl").exists()


# --------------------------------------------------------------------------------------
# --resume: retry failed paths only when asked, skip only the successful ones
# --------------------------------------------------------------------------------------


def test_finished_pairs_skips_failures_unless_retry_is_asked() -> None:
    runs: list[dict[str, Any]] = [
        {"paper_id": "a", "path": "legacy", "error": None},
        {"paper_id": "a", "path": "label", "error": "ExternalServiceError: boom"},
        {"paper_id": "b", "path": "legacy", "error": "RateLimit"},
        {"paper_id": "b", "path": "legacy", "attempt": 2, "error": None},  # retried, now ok
        {"paper_id": "b", "path": "label", "not_run": "stopped"},  # never run
    ]
    done, attempts = run_smoke.finished_pairs(runs, retry_failed=False)
    assert done == {("a", "legacy"), ("a", "label"), ("b", "legacy")}
    assert attempts == {("a", "legacy"): 1, ("a", "label"): 1, ("b", "legacy"): 2}
    done, _ = run_smoke.finished_pairs(runs, retry_failed=True)
    assert done == {("a", "legacy"), ("b", "legacy")}  # only the successful ones


def test_resume_retries_a_failed_path_only_when_asked_and_keeps_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _rows = _paper(tmp_path)
    out = tmp_path / "out"
    real = run_smoke.run_one
    sent: list[str] = []

    def first_part(client: Any, scan: Path, scheme: Any) -> Any:
        sent.append("x")
        if len(sent) == 2:  # the label path
            return None, "ExternalServiceError: boom", False
        return real(client, scan, scheme)

    argv = ["run", "--mode", "fake", "--data", str(data), "--out", str(out), "--only", STEM]
    monkeypatch.setattr(run_smoke, "run_one", first_part)
    assert run_smoke.main(argv) == 0
    first = _jsonl(out / "runs.jsonl")
    assert [(r["path"], bool(r["error"])) for r in first] == [("legacy", False), ("label", True)]

    # Plain --resume: both pairs were run, so nothing is sent and the failure is not retried.
    def never(*_: Any) -> Any:
        raise AssertionError("a finished pair was run again")

    monkeypatch.setattr(run_smoke, "run_one", never)
    assert run_smoke.main([*argv, "--resume"]) == 0
    assert _jsonl(out / "runs.jsonl") == first

    # --resume --retry-failed: only the failed label path is sent, as a numbered attempt.
    retried: list[str] = []

    def second_part(client: Any, scan: Path, scheme: Any) -> Any:
        retried.append("x")
        return real(client, scan, scheme)

    monkeypatch.setattr(run_smoke, "run_one", second_part)
    assert run_smoke.main([*argv, "--resume", "--retry-failed"]) == 0
    assert len(retried) == 1
    runs = _jsonl(out / "runs.jsonl")
    assert [(r["path"], r.get("attempt"), bool(r["error"])) for r in runs] == [
        ("legacy", 1, False),
        ("label", 1, True),
        ("label", 2, False),
    ]
    assert runs[0] == first[0] and runs[1] == {**first[1]}  # kept, never overwritten
    results = _jsonl(out / "results.jsonl")
    failed = [r for r in results if r["path"] == "label" and r["attempt"] == 1]
    assert len(failed) == 40 and {r["outcome"] for r in failed} == {"paper_failed"}
    assert len([r for r in results if r["path"] == "label" and r["attempt"] == 2]) == 40

    # The resumed part records its own setup, which may differ from the first part's.
    part = json.loads((out / "meta.json").read_text("utf-8"))["resumes"][-1]
    assert part["models"]["binder_retry"] == ALLOWED_MODEL
    assert part["retry_failed"] is True and part["claude_files_api"] is False
    assert part["truth_sha256"] and "git_head" in part

    # The report counts each paper-path once (the denominator stays 40 per path) and names both.
    assert run_smoke.main(["report", "--out", str(out)]) == 0
    summary = json.loads((out / "summary.json").read_text("utf-8"))
    assert summary["label"]["overall"]["questions"] == 40
    assert summary["label"]["overall"]["outcomes"].get("paper_failed", 0) == 0
    report = (out / "report.md").read_text("utf-8")
    assert "run more than once" in report and "attempt 1: failed: ExternalServiceError" in report
    assert "Resumed part 1" in report and "whole reservation" in report
    capsys.readouterr()


# --------------------------------------------------------------------------------------
# The probe
# --------------------------------------------------------------------------------------


def test_the_probe_goes_through_the_guard_and_settles_a_good_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx2.Request] = []
    path = tmp_path / "p.jsonl"
    code, result = probe_module.probe(path, transport=_transport(seen))
    assert code == probe_module.EXIT_OK and result["probe"] == "ok"
    assert seen[0].url.port == 3425 and json.loads(seen[0].content)["max_tokens"] == 16
    ledger = DurableLedger(path)
    assert ledger.held() == [] and ledger.committed_usd() > SEED_TOTAL


def test_a_rate_limited_probe_reports_retry_after_and_keeps_the_hold(tmp_path: Path) -> None:
    path = tmp_path / "p.jsonl"

    def limited(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            429,
            headers={"retry-after": "123"},
            json={"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}},
        )

    code, result = probe_module.probe(path, transport=httpx2.MockTransport(limited))
    assert code == probe_module.EXIT_RATE_LIMITED and result["retry_after"] == "123"
    ledger = DurableLedger(path)
    assert len(ledger.held()) == 1  # no usage proves the 429 was free: held in full
    assert ledger.committed_usd() > SEED_TOTAL


def test_the_environment_is_not_needed_for_a_live_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """No key is read: with none in the environment the live preconditions still pass."""
    for name in ("ANTHROPIC_API_KEY", "LEMELY_ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    args = SimpleNamespace(
        confirm_live_spend=40.0,
        gateway_url="http://127.0.0.1:3425/",
        model=ALLOWED_MODEL,
        program_ledger="x",
        program_cap_usd=40.0,
    )
    assert run_smoke.live_refusal(args) is None  # type: ignore[arg-type]
    assert os.environ.get("ANTHROPIC_API_KEY") is None
