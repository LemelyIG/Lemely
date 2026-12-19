"""Shared adapter helpers (contract 5): input validation, bounded subprocesses, process scan.

Nothing here reads or logs prompt text, harness output or titles; details are ids and codes only.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .. import spool
from ..resume import TEMPLATES, Liveness, Result

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ..db import SessionRow

TIMEOUT = 60  # contract: every subprocess is bounded
GRACE = 20  # a resumed turn may run for hours: it must outlive the call, so only startup is awaited
ACTIVE_WINDOW = 20  # transcript written this recently means a turn is running now
BYTES_PER_TOKEN = 4  # coarse: only the >200k-token fresh-session gate reads it
HEADLESS = frozenset({"-p", "--print", "--prompt", "exec"})
HOST_ENV = "LEMELY_RECOVERY_HOST"  # agent shells must never have it, so children never get it
_FIELD = r"[\w ./:+-]{0,300}"  # ids and paths only, never a quote or newline
SHAPES = {
    name: re.compile(_FIELD.join(map(re.escape, re.split(r"\{\w+\}", text))))
    for name, text in TEMPLATES.items()
}


def check(session: SessionRow, prompt: str) -> str | None:
    """Re-validate before argv/URL use; the error code, or None when everything is safe."""
    if not spool.valid_id(session.session_id):
        return "bad_session_id"
    if not any(shape.fullmatch(prompt) for shape in SHAPES.values()):
        return "bad_prompt"
    if not session.cwd or not Path(session.cwd).is_absolute() or not Path(session.cwd).is_dir():
        return "bad_cwd"
    return None


def child_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != HOST_ENV}
    env.update(extra or {})
    return env


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()


def capture(argv: list[str], cwd: str | None, timeout: float = TIMEOUT) -> tuple[int | None, str]:
    """Run to completion (read-only queries). rc None means spawn failure or timeout."""
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd or "/",
            env=child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
    except OSError:
        return None, ""
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        proc.communicate()
        return None, ""
    return proc.returncode, out


def launch(
    argv: list[str], cwd: str, env: Mapping[str, str] | None = None, grace: float = GRACE
) -> Result:
    """Start a resumed turn and wait only for startup: running after `grace` counts as started.

    The turn is not killed on return (a turn can outlast any timeout); a thread reaps it.
    """
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=child_env(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return Result(False, "spawn_failed")
    try:
        code = proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        threading.Thread(target=proc.wait, daemon=True).start()
        return Result(True, "started")
    return Result(code == 0, "exited" if code == 0 else f"exit_{code}")


def holders(session_id: str, proc_root: str = "/proc") -> list[list[str]]:
    """Argv of other processes that name this session id (an attached TUI or a headless turn)."""
    found: list[list[str]] = []
    own = str(os.getpid())
    for entry in Path(proc_root).glob("[0-9]*"):
        if entry.name == own:
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [a for a in raw.decode("utf-8", "replace").split("\0") if a]
        if any(a == session_id or a.endswith("=" + session_id) for a in argv[1:]):
            found.append(argv)
    return found


def liveness(
    path: Path | None,
    clients: list[list[str]],
    clock: Callable[[], float] = time.time,
) -> Liveness:
    """exists/last_activity/tokens from the transcript file; running/locked from clients + mtime."""
    if path is None:
        return Liveness(False, False, False, 0, None)
    try:
        info = path.stat()
    except OSError:
        return Liveness(False, False, False, 0, None)
    headless = any(HEADLESS & set(argv[1:]) for argv in clients)
    recent = clock() - info.st_mtime < ACTIVE_WINDOW
    return Liveness(
        True,
        headless or recent,
        bool(clients),
        int(info.st_mtime),
        info.st_size // BYTES_PER_TOKEN,
    )


def first(pattern: str, root: Path) -> Path | None:
    """Most recently modified match (ids are validated, so the glob has no metacharacters)."""
    try:
        matches = sorted(root.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    return matches[0] if matches else None
