"""The local gateway client that writes the LLM slice's answers (owner decision 3).

Every call is entered in the spend ledger, free or not. Claude and Gemini models may never
write answers, the endpoint must be on this machine, and the key never reaches the ledger or an
error message. No test touches a network beyond a loopback server it starts itself.
"""

from __future__ import annotations

import json
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

from scripts.synth_written import gateway
from scripts.synth_written.ledger import SpendLedger

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

KEY = "sk-secret-123"
MESSAGES = [{"role": "user", "content": "Explain why the ball slows down."}]


def _reply(text: str = "friction acts on it") -> dict[str, Any]:
    return {
        "model": "codex/gpt-6-luna",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 21, "completion_tokens": 5},
    }


class Fake:
    def __init__(self, reply: Any = None, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, Mapping[str, str], Mapping[str, Any], float]] = []
        self.reply = _reply() if reply is None else reply
        self.error = error

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, headers, body, timeout))
        if self.error is not None:
            raise self.error
        return self.reply


def _client(tmp_path: Path, fake: Fake, **kwargs) -> tuple[gateway.GatewayClient, SpendLedger]:
    ledger = SpendLedger(tmp_path / "ledger.json")
    return gateway.GatewayClient(ledger, api_key=KEY, transport=fake, **kwargs), ledger


def test_a_call_returns_the_text_and_is_logged_at_zero_cost(tmp_path: Path):
    fake = Fake()
    client, ledger = _client(tmp_path, fake)
    reply = client.chat("codex/gpt-6-luna", MESSAGES, max_tokens=120, temperature=0.8)
    assert reply == gateway.GatewayReply("friction acts on it", "codex/gpt-6-luna", 21, 5)
    (entry,) = ledger.entries()
    assert entry["provider"] == "gateway" and entry["model"] == "codex/gpt-6-luna"
    assert entry["status"] == "settled" and Decimal(entry["actual_usd"]) == 0
    assert ledger.remaining == Decimal("3.00")


def test_the_request_goes_to_the_chat_endpoint_with_the_key_and_one_attempt(tmp_path: Path):
    fake = Fake()
    client, _ = _client(tmp_path, fake, timeout=30.0)
    client.chat("codex/gpt-6-luna", MESSAGES, max_tokens=120, temperature=0.8)
    ((url, headers, body, timeout),) = fake.calls
    assert url == "http://127.0.0.1:3425/v1/chat/completions"
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert body == {
        "model": "codex/gpt-6-luna",
        "messages": MESSAGES,
        "max_tokens": 120,
        "temperature": 0.8,
        "stream": False,
    }
    assert timeout == 30.0


@pytest.mark.parametrize(
    "model",
    [
        "claude-haiku-5-5",
        "Claude-3",
        "anthropic/opus",
        "gemini-2.5-flash",
        "Gemini-2.5",
        "google/palm-2",
    ],
)
def test_claude_and_gemini_may_not_write_answers(tmp_path: Path, model: str):
    fake = Fake()
    client, ledger = _client(tmp_path, fake)
    with pytest.raises(ValueError, match="may not write"):
        client.chat(model, MESSAGES)
    assert fake.calls == [] and ledger.entries() == []


def test_only_a_loopback_gateway_is_allowed(tmp_path: Path):
    ledger = SpendLedger(tmp_path / "ledger.json")
    for url in ("https://api.openai.com/v1", "http://192.168.1.5:3425/v1", "ftp://127.0.0.1/v1"):
        with pytest.raises(ValueError, match="loopback"):
            gateway.GatewayClient(ledger, api_key=KEY, base_url=url, transport=Fake())
    for url in ("http://127.0.0.1:3425/v1", "http://localhost:9/v1/", "http://[::1]:3425/v1"):
        gateway.GatewayClient(ledger, api_key=KEY, base_url=url, transport=Fake())


def test_a_failed_call_stays_in_the_ledger_and_hides_the_key(tmp_path: Path):
    fake = Fake(error=RuntimeError(f"upstream refused {KEY}"))
    client, ledger = _client(tmp_path, fake)
    with pytest.raises(gateway.GatewayError) as caught:
        client.chat("codex/gpt-6-luna", MESSAGES)
    assert KEY not in str(caught.value) and "***" in str(caught.value)
    (entry,) = ledger.entries()
    assert entry["status"] == "reserved" and ledger.remaining == Decimal("3.00")
    assert KEY not in json.dumps(ledger.entries())
    assert len(fake.calls) == 1  # never retried


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {}}]},
        {"choices": [{"message": {"content": ""}}]},
    ],
)
def test_a_reply_without_text_is_an_error(tmp_path: Path, bad: dict[str, Any]):
    client, ledger = _client(tmp_path, Fake(reply=bad))
    with pytest.raises(gateway.GatewayError, match="reply"):
        client.chat("codex/gpt-6-luna", MESSAGES)
    assert ledger.entries()[0]["status"] == "reserved"


def test_a_reply_may_omit_usage(tmp_path: Path):
    reply = _reply()
    del reply["usage"]
    client, _ = _client(tmp_path, Fake(reply=reply))
    got = client.chat("codex/gpt-6-luna", MESSAGES)
    assert got.prompt_tokens is None and got.completion_tokens is None


def test_messages_must_be_role_and_content_pairs(tmp_path: Path):
    client, ledger = _client(tmp_path, Fake())
    for bad in (
        [],
        [{"role": "user"}],
        [{"content": "x"}],
        [{"role": "user", "content": ""}],
        [{"role": "", "content": "x"}],
    ):
        with pytest.raises(ValueError, match="messages"):
            client.chat("codex/gpt-6-luna", bad)
    assert ledger.entries() == []


class _Handler(BaseHTTPRequestHandler):
    seen: ClassVar[dict[str, Any]] = {}

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        type(self).seen = {
            "path": self.path,
            "auth": self.headers["Authorization"],
            "type": self.headers["Content-Type"],
            "body": json.loads(self.rfile.read(length)),
        }
        model = type(self).seen["body"]["model"]
        status = 500 if model == "codex/broken" else 200
        payload = json.dumps(_reply("from the wire") if status == 200 else {"error": "x"}).encode()
        if model == "codex/garbled":
            payload = b"<html>not json</html>"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_the_default_transport_speaks_to_a_loopback_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")  # the key must never go through a proxy
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}/v1"
        ledger = SpendLedger(tmp_path / "ledger.json")
        client = gateway.GatewayClient(ledger, api_key=KEY, base_url=base, timeout=5.0)
        reply = client.chat("codex/gpt-6-luna", MESSAGES, max_tokens=50, temperature=0.5)
        assert reply.text == "from the wire"
        assert _Handler.seen["path"] == "/v1/chat/completions"
        assert _Handler.seen["auth"] == f"Bearer {KEY}"
        assert _Handler.seen["type"] == "application/json"
        assert _Handler.seen["body"]["max_tokens"] == 50
        with pytest.raises(gateway.GatewayError, match="HTTP 500") as caught:
            client.chat("codex/broken", MESSAGES)
        assert KEY not in str(caught.value)
        with pytest.raises(gateway.GatewayError, match="not JSON"):
            client.chat("codex/garbled", MESSAGES)
    finally:
        server.shutdown()
        server.server_close()


def test_an_unreachable_gateway_is_a_gateway_error(tmp_path: Path):
    ledger = SpendLedger(tmp_path / "ledger.json")
    client = gateway.GatewayClient(
        ledger, api_key=KEY, base_url="http://127.0.0.1:9/v1", timeout=2.0
    )
    with pytest.raises(gateway.GatewayError, match="unreachable"):
        client.chat("codex/gpt-6-luna", MESSAGES)
    assert ledger.entries()[0]["status"] == "reserved"


def test_a_key_is_required_and_a_trailing_slash_in_the_url_is_harmless(tmp_path: Path):
    ledger = SpendLedger(tmp_path / "ledger.json")
    with pytest.raises(ValueError, match="api_key"):
        gateway.GatewayClient(ledger, api_key="", transport=Fake())
    fake = Fake()
    client = gateway.GatewayClient(
        ledger, api_key=KEY, base_url="http://localhost:3425/v1/", transport=fake
    )
    client.chat("codex/gpt-6-luna", MESSAGES)
    assert fake.calls[0][0] == "http://localhost:3425/v1/chat/completions"


def test_the_error_carries_no_trace_of_the_key_through_its_cause(tmp_path: Path):
    client, _ = _client(tmp_path, Fake(error=RuntimeError(f"upstream refused {KEY}")))
    with pytest.raises(gateway.GatewayError) as caught:
        client.chat("codex/gpt-6-luna", MESSAGES)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_usage_counts_must_be_integers_and_the_model_falls_back_to_the_request(tmp_path: Path):
    reply = _reply()
    reply["usage"] = {"prompt_tokens": "21", "completion_tokens": True}
    del reply["model"]
    client, _ = _client(tmp_path, Fake(reply=reply))
    got = client.chat("codex/gpt-6-luna", MESSAGES)
    assert got.prompt_tokens is None and got.completion_tokens is None
    assert got.model == "codex/gpt-6-luna"
