"""Claude adapter (contract 5): `claude -p --resume <id>`; background sessions `claude respawn`.

Whether a session may be resumed at all (only after stop_failure / quota_notice, never after a user
interrupt) is decided upstream in `resume.apply_event`; this adapter only acts when called.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import spool
from ..resume import Liveness, Result
from . import _common

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..db import SessionRow

RUNNING_STATES = frozenset({"busy", "running", "working", "active"})


class ClaudeAdapter:
    agent = "claude"

    def __init__(
        self,
        binary: str = "claude",
        home: Path | None = None,
        proc_root: str = "/proc",
        clock: Callable[[], float] = time.time,
        grace: float = _common.GRACE,
        tools: tuple[str, ...] | None = None,
    ) -> None:
        self.binary = binary
        self.tools = tools or _common.allowed_tools()
        self.projects = (home or Path.home()) / ".claude/projects"
        self.proc_root = proc_root
        self.clock = clock
        self.grace = grace

    def _entry(self, session: SessionRow) -> dict[str, Any] | None:
        """This session's row from `claude agents --json` (kind background | interactive)."""
        code, out = _common.capture([self.binary, "agents", "--json"], session.cwd)
        try:
            rows = json.loads(out) if code == 0 else []
        except ValueError:
            return None
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict) and row.get("sessionId") == session.session_id:
                return row
        return None

    def probe(self, session: SessionRow) -> Liveness:
        """Read-only: transcript file, `claude agents --json`, processes naming the id."""
        if not spool.valid_id(session.session_id):
            return Liveness(False, False, False, 0, None)
        entry = self._entry(session)
        path = _common.first(f"*/{session.session_id}.jsonl", self.projects)
        clients = _common.holders(session.session_id, self.proc_root)
        info = _common.liveness(path, clients, self.clock)
        if entry is None:
            return info
        state = str(entry.get("status") or entry.get("state") or "")
        attached = entry.get("kind") == "interactive"  # a TUI holds the session
        return Liveness(
            True,
            info.running or state in RUNNING_STATES,
            info.locked or attached,
            info.last_activity,
            info.transcript_tokens,
        )

    def resume(self, session: SessionRow, prompt_template: str) -> Result:
        return _common.guarded(
            self, session, prompt_template, lambda: self._go(session, prompt_template)
        )

    def _go(self, session: SessionRow, prompt: str) -> Result:
        entry = self._entry(session)
        if entry is not None and entry.get("kind") == "interactive":
            return Result(False, "locked")  # a TUI took the session since the probe
        if entry is not None and entry.get("kind") == "background":
            short = entry.get("id")  # respawn restarts the agent: it cannot carry a prompt
            if not spool.valid_id(short):
                return Result(False, "bad_session_id")
            return _common.launch([self.binary, "respawn", str(short)], session, grace=self.grace)
        return _common.launch(
            [
                self.binary, "-p", "--resume", session.session_id,
                "--permission-mode", "acceptEdits",
                f"--allowedTools={','.join(self.tools)}",  # '=' form: the option is variadic
                prompt,
            ],
            session,
            {"CLAUDE_CODE_RESUME_INTERRUPTED_TURN": "1"},
            self.grace,
        )  # fmt: skip
