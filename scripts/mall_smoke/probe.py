"""One minimal paid probe of the magpie gateway, through the same guard path as the smoke run.

    python -m scripts.mall_smoke.probe --program-ledger FILE

Sends one tiny ``claude-haiku-5-5`` request (``max_tokens`` 16) to the local gateway, reserved on
the durable programme ledger before it is sent and settled after. Prints one JSON line.

Exit code: 0 ok (usage settled), 5 rate limited (the line carries ``retry_after`` in seconds; the
reservation is kept in full, no gateway usage proves the 429 was free), 6 any other failure
(reservation kept).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anthropic

from lemely.io.cost_ledger import CostLedger
from scripts.mall_smoke.guard import (
    GATEWAY_URL,
    GuardedAnthropic,
    SpendGuard,
    build_gateway_client,
)
from scripts.mall_smoke.spend_ledger import ALLOWED_MODEL, PROGRAM_CAP_USD, DurableLedger

if TYPE_CHECKING:
    import httpx2

PROBE_MESSAGES = [{"role": "user", "content": "Reply with the single word: ok"}]
EXIT_OK, EXIT_RATE_LIMITED, EXIT_FAILED = 0, 5, 6


def probe(
    program_ledger: Path, *, transport: httpx2.BaseTransport | None = None
) -> tuple[int, dict[str, Any]]:
    """One probe request. Returns (exit code, the JSON-able result)."""
    durable = DurableLedger(program_ledger, PROGRAM_CAP_USD)
    durable.init()
    scratch = CostLedger(program_ledger.with_name(program_ledger.name + ".probe-copy.json"))
    guard = SpendGuard(ledger=scratch, ceiling_usd=PROGRAM_CAP_USD, start_usd=0.0, durable=durable)
    guard.context = "probe"
    client = GuardedAnthropic(build_gateway_client(transport), guard)
    started = time.monotonic()
    try:
        reply = client.messages.create(model=ALLOWED_MODEL, max_tokens=16, messages=PROBE_MESSAGES)
    except anthropic.RateLimitError as exc:
        headers = {
            k: v
            for k, v in exc.response.headers.items()
            if "retry" in k.lower() or "reset" in k.lower()
        }
        retry_after = headers.get("retry-after")
        return EXIT_RATE_LIMITED, {
            "probe": "429",
            "retry_after": retry_after,
            "headers": headers,
            "message": str(exc)[:200],
            "ledger": durable.status(),
        }
    except Exception as exc:
        return EXIT_FAILED, {
            "probe": "error",
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "ledger": durable.status(),
        }
    (attempt,) = guard.attempts
    return EXIT_OK, {
        "probe": "ok",
        "gateway": GATEWAY_URL,
        "usd": attempt.actual_usd,
        "held_usd": attempt.held_usd,
        "latency_s": round(time.monotonic() - started, 2),
        "text": "".join(b.text for b in reply.content if getattr(b, "type", "") == "text")[:80],
        "ledger": durable.status(),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--program-ledger", required=True)
    args = ap.parse_args(argv)
    code, result = probe(Path(args.program_ledger))
    print(json.dumps(result))
    if code == EXIT_RATE_LIMITED:
        print(f"RETRY_AFTER={result['retry_after'] or ''}")
    return code


if __name__ == "__main__":
    sys.exit(main())
