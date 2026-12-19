"""agy CLI adapter (contract 5): `agy --conversation <id> -p "<prompt>"`, CLI-created ids only.

agy desktop ids are not in the CLI store, so probe reports them as missing; desktop is P1.5.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .. import spool
from ..resume import Liveness, Result
from . import _common

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..db import SessionRow

IDLE = "idle"


class AgyCliAdapter:
    agent = "agy"

    def __init__(
        self,
        binary: str = "agy",
        home: Path | None = None,
        proc_root: str = "/proc",
        clock: Callable[[], float] = time.time,
        grace: float = _common.GRACE,
    ) -> None:
        self.binary = binary
        self.store = (home or Path.home()) / ".gemini/antigravity-cli/conversations"
        self.proc_root = proc_root
        self.clock = clock
        self.grace = grace

    def _status(self, session: SessionRow) -> str | None:
        """STATUS column of `agy conversations list` for this id (titles are never kept)."""
        code, out = _common.capture([self.binary, "conversations", "list"], session.cwd)
        if code != 0:
            return None
        row = re.search(rf"^{re.escape(session.session_id)}\s+\S+ \S+\s+\S+ \S+\s+(\S+)", out, re.M)
        return row.group(1) if row else None

    def probe(self, session: SessionRow) -> Liveness:
        """Read-only: <store>/<id>.db, `agy conversations list`, processes naming the id."""
        if not spool.valid_id(session.session_id):
            return Liveness(False, False, False, 0, None)
        path = self.store / f"{session.session_id}.db"
        clients = _common.holders(session.session_id, self.proc_root)
        info = _common.liveness(path, clients, self.clock)
        if not info.exists:
            return info
        status = self._status(session)
        # An unparseable row (format drift, failed query) fails closed: treated as held.
        return info._replace(
            running=info.running or status not in (None, IDLE), locked=info.locked or status is None
        )

    def resume(self, session: SessionRow, prompt_template: str) -> Result:
        return _common.guarded(
            self, session, prompt_template, lambda: self._go(session, prompt_template)
        )

    def _go(self, session: SessionRow, prompt: str) -> Result:
        return _common.launch(
            [
                self.binary, "--conversation", session.session_id,
                "--mode", "accept-edits",  # never --dangerously-skip-permissions
                "-p", prompt,
            ],
            session,
            grace=self.grace,
        )  # fmt: skip
