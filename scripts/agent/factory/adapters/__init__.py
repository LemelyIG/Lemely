"""Real resume adapters (contract 5); `cli.adapters_for_run` calls `build()` once at start."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from .agy_cli import AgyCliAdapter
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .opencode import OpenCodeAdapter

if TYPE_CHECKING:
    from ..resume import Adapter


def build() -> dict[str, Adapter]:
    """Agent name -> adapter. agy desktop (P1.5) is not here: only CLI-store ids resume."""
    adapters: list[Adapter] = [ClaudeAdapter(), CodexAdapter(), AgyCliAdapter()]
    with contextlib.suppress(ValueError):  # non-loopback LEMELY_OPENCODE_URL: skip, don't crash
        adapters.append(OpenCodeAdapter())
    return {adapter.agent: adapter for adapter in adapters}
