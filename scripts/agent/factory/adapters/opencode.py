"""OpenCode adapter (contract 5): `POST /api/session/<id>/prompt` on the shared local server.

The server must be loopback. If it cannot be reached, probe says `locked` (retry soon) instead of
`missing`, so a restarting server never blocks a session.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .. import spool
from ..resume import Liveness, Result
from . import _common

if TYPE_CHECKING:
    from ..db import SessionRow

DEFAULT_URL = "http://127.0.0.1:4096"
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class OpenCodeAdapter:
    agent = "opencode"

    def __init__(self, base_url: str | None = None, timeout: float = _common.TIMEOUT) -> None:
        url = base_url or os.environ.get("LEMELY_OPENCODE_URL") or DEFAULT_URL
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in LOOPBACK:
            raise ValueError("opencode server must be http on loopback")
        self.base = f"http://{parts.netloc}"
        self.timeout = timeout

    def _call(self, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        """(status, json) or (0, None) when the server is unreachable."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(  # noqa: S310 - loopback http, checked in __init__
            self.base + path,
            data=data,
            method="GET" if data is None else "POST",
            headers={"content-type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                raw = response.read(1 << 20)
                try:
                    return response.status, json.loads(raw) if raw else None
                except ValueError:
                    return response.status, None
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code, None
        except (OSError, ValueError):
            return 0, None

    def probe(self, session: SessionRow) -> Liveness:
        """Read-only: `GET /api/session/<id>` (exists), `GET /api/session/active` (turn running)."""
        if not spool.valid_id(session.session_id):
            return Liveness(False, False, False, 0, None)
        status, found = self._call(f"/api/session/{session.session_id}")
        if status == 0 or status >= 500:
            return Liveness(True, False, True, 0, None)  # server down: retry later, never "missing"
        if status != 200:
            return Liveness(False, False, False, 0, None)
        _, active = self._call("/api/session/active")
        rows = active.get("data", active) if isinstance(active, dict) else active
        ids = {r.get("id") if isinstance(r, dict) else r for r in rows or () if r}
        updated = ((found or {}).get("time") or {}).get("updated") if isinstance(found, dict) else 0
        last = int(updated) // 1000 if isinstance(updated, (int, float)) else 0
        return Liveness(True, session.session_id in ids, False, last, None)

    def resume(self, session: SessionRow, prompt_template: str) -> Result:
        problem = _common.check(session, prompt_template)
        if problem:
            return Result(False, problem)
        body = {"parts": [{"type": "text", "text": prompt_template}]}
        status, _ = self._call(f"/api/session/{session.session_id}/prompt", body)
        if status == 0:
            return Result(False, "unreachable")
        return Result(200 <= status < 300, f"http_{status}")
