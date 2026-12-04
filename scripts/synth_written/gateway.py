"""The local gateway that writes the LLM slice's answers (owner decision 3).

Answers come from a ChatGPT model behind the OpenAI-compatible magpie gateway on this machine.
Claude is the marker under test and Gemini the checker, so neither may write an answer. Every
call is reserved in the spend ledger before it is sent, at zero cost, so a free call is still
logged and the ledger is the one record of what was asked. A call that fails or returns nothing
usable keeps its reservation. The call is made once; there is no retry. The key is sent only in
the request header and is scrubbed from every error raised here.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    from scripts.synth_written.ledger import SpendLedger

PROVIDER = "gateway"
DEFAULT_BASE_URL = "http://127.0.0.1:3425/v1"
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
_FORBIDDEN = re.compile(r"claude|anthropic|gemini|google", re.IGNORECASE)

Transport = Callable[[str, Mapping[str, str], Mapping[str, Any], float], Mapping[str, Any]]


class GatewayError(RuntimeError):
    """The gateway could not be reached, refused the call, or sent no usable text."""


@dataclass(frozen=True)
class GatewayReply:
    text: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None


def _post(
    url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
) -> Mapping[str, Any]:
    request = urllib.request.Request(  # noqa: S310  the url is checked to be loopback http(s)
        url,
        data=json.dumps(body).encode(),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never via a proxy
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise GatewayError(f"gateway returned HTTP {exc.code}") from None
    except json.JSONDecodeError:
        raise GatewayError("gateway reply is not JSON") from None
    except (urllib.error.URLError, OSError) as exc:
        raise GatewayError(f"gateway unreachable: {exc}") from None


def _count(usage: object, field: str) -> int | None:
    value = usage.get(field) if isinstance(usage, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class GatewayClient:
    """Chat completions from the local gateway, each one entered in ``ledger``."""

    def __init__(
        self,
        ledger: SpendLedger,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        transport: Transport | None = None,
        timeout: float = 120.0,
    ) -> None:
        parts = urllib.parse.urlparse(base_url)
        if parts.scheme not in ("http", "https") or parts.hostname not in _LOOPBACK:
            raise ValueError(f"the gateway must be http(s) on loopback, got {base_url!r}")
        if not api_key:
            raise ValueError("an api_key is required")
        self._ledger = ledger
        self._key = api_key
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._transport: Transport = transport or _post
        self._timeout = timeout

    def _redact(self, message: str) -> str:
        return message.replace(self._key, "***")

    def chat(
        self,
        model: str,
        messages: Sequence[Mapping[str, str]],
        *,
        max_tokens: int = 300,
        temperature: float = 0.9,
    ) -> GatewayReply:
        """Send ``messages`` once and return the reply text; the call is logged either way."""
        if _FORBIDDEN.search(model):
            raise ValueError(
                f"{model!r} may not write answers: Claude is the marker and Gemini the checker"
            )
        if not messages or any(
            not isinstance(m.get("role"), str)
            or not m["role"]
            or not isinstance(m.get("content"), str)
            or not m["content"]
            for m in messages
        ):
            raise ValueError("messages must be a non-empty list of role and content pairs")
        reservation = self._ledger.reserve(PROVIDER, model, Decimal(0))
        body = {
            "model": model,
            "messages": list(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        try:
            raw = self._transport(
                self._url, {"Authorization": f"Bearer {self._key}"}, body, self._timeout
            )
        except Exception as exc:
            text = str(exc) if isinstance(exc, GatewayError) else f"gateway call failed: {exc}"
            raise GatewayError(self._redact(text)) from None
        try:
            content = raw["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            content = None
        if not isinstance(content, str) or not content.strip():
            raise GatewayError("gateway reply has no message text")
        self._ledger.settle(reservation, Decimal(0))
        usage = raw.get("usage")
        return GatewayReply(
            content,
            str(raw.get("model") or model),
            _count(usage, "prompt_tokens"),
            _count(usage, "completion_tokens"),
        )
