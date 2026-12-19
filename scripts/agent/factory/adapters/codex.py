"""Codex adapter (contract 5): `codex exec resume <id> "<prompt>"`; probe reads the rollout file."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from .. import spool
from ..resume import Liveness, Result
from . import _common

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..db import SessionRow


class CodexAdapter:
    agent = "codex"

    def __init__(
        self,
        binary: str = "codex",
        home: Path | None = None,
        proc_root: str = "/proc",
        clock: Callable[[], float] = time.time,
        grace: float = _common.GRACE,
    ) -> None:
        self.binary = binary
        self.sessions = (home or Path.home()) / ".codex/sessions"
        self.proc_root = proc_root
        self.clock = clock
        self.grace = grace

    def probe(self, session: SessionRow) -> Liveness:
        """Read-only: rollout-*-<id>.jsonl under sessions/YYYY/MM/DD, processes naming the id."""
        if not spool.valid_id(session.session_id):
            return Liveness(False, False, False, 0, None)
        path = _common.first(f"*/*/*/rollout-*-{session.session_id}.jsonl", self.sessions)
        clients = _common.holders(session.session_id, self.proc_root)
        return _common.liveness(path, clients, self.clock)

    def resume(self, session: SessionRow, prompt_template: str) -> Result:
        problem = _common.check(session, prompt_template)
        if problem:
            return Result(False, problem)
        return _common.launch(
            [self.binary, "exec", "resume", session.session_id, prompt_template],
            session.cwd or "/",
            grace=self.grace,
        )
