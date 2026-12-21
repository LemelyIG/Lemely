"""Shared adapter helpers (contract 5): validation, bounded subprocesses, locks, process scan.

Nothing here reads or logs prompt text, harness output or titles; details are ids and codes only.
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import re
import signal
import subprocess
import threading
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from .. import db, spool
from ..resume import TEMPLATES, Liveness, Result

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from ..db import SessionRow
    from ..resume import Adapter

log = logging.getLogger("factoryd")
TIMEOUT = 60  # contract: every query subprocess is bounded
GRACE = 20  # a resumed turn may run for hours: it must outlive the call, so only startup is awaited
REAP_SETTLE = 2  # the daemon writes its 'ok' row right after launch returns; the reaper waits
ACTIVE_WINDOW = 20  # transcript written this recently means a turn is running now
BYTES_PER_TOKEN = 4  # coarse: only the >200k-token fresh-session gate reads it
HEADLESS = frozenset({"-p", "--print", "--prompt", "exec"})
HOST_ENV = "LEMELY_RECOVERY_HOST"  # agent shells must never have it, so children never get it
# Children get an allowlist, never the daemon's whole environment (no LEMELY_*, no factory secrets).
ENV_KEEP = frozenset(
    {
        *("PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "TMPDIR", "TZ"),
        *("SSL_CERT_FILE", "SSL_CERT_DIR", "GH_TOKEN", "GITHUB_TOKEN"),
        *("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"),
    }
)
ENV_PREFIXES = ("LC_", "XDG_", "ANTHROPIC_", "CLAUDE_", "CODEX_", "OPENAI_", "GEMINI_", "GOOGLE_")
_FIELD = r"[\w ./:+-]{0,300}"  # ids and paths only, never a quote or newline
SHAPES = {
    name: re.compile(_FIELD.join(map(re.escape, re.split(r"\{\w+\}", text))))
    for name, text in TEMPLATES.items()
}
# Claude's resumed turn is unattended: acceptEdits plus this fixed list, never unrestricted Bash.
ALLOWED_TOOLS = (
    "Read", "Edit", "Write", "Glob", "Grep",
    "Bash(git:*)", "Bash(gh:*)", "Bash(python3:*)", "Bash(pytest:*)", "Bash(ruff:*)",
    "Bash(scripts/agent/:*)",
)  # fmt: skip
CONFIG = Path.home() / ".config/lemely/factory.toml"  # optional [resume] claude_allowed_tools
_TOOL = re.compile(r"[A-Za-z]\w*(?:\([\w :*./@=-]{1,100}\))?")
_UNRESTRICTED = re.compile(r"Bash(?:\(\s*:?\*?\s*\))?")


def allowed_tools(path: Path | None = None) -> tuple[str, ...]:
    """The fixed list, or the owner's override; a malformed or unrestricted override is ignored."""
    try:
        tools = tomllib.loads((path or CONFIG).read_text("utf-8"))["resume"]["claude_allowed_tools"]
    except (OSError, ValueError, KeyError, TypeError):
        return ALLOWED_TOOLS
    ok = (
        isinstance(tools, list)
        and tools
        and all(isinstance(t, str) and _TOOL.fullmatch(t) and not _UNRESTRICTED.fullmatch(t)
                for t in tools)
    )  # fmt: skip
    return tuple(tools) if ok else ALLOWED_TOOLS


def cwd_ok(cwd: str | None) -> bool:
    """An absolute existing directory under the factory's repo/worktree roots."""
    return bool(cwd and Path(cwd).is_absolute() and Path(cwd).is_dir() and db.under_roots(cwd))


def check(session: SessionRow, prompt: str) -> str | None:
    """Re-validate before argv/URL use; the error code, or None when everything is safe."""
    if not spool.valid_id(session.session_id):
        return "bad_session_id"
    if not any(shape.fullmatch(prompt) for shape in SHAPES.values()):
        return "bad_prompt"
    if SHAPES["fresh_from_state"].fullmatch(prompt):
        return "fresh_unsupported"  # no new-session path yet: never resume a >200k session instead
    return None if cwd_ok(session.cwd) else "bad_cwd"


def child_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k != HOST_ENV and (k in ENV_KEEP or k.startswith(ENV_PREFIXES))
    }
    env.update(extra or {})
    return env


@contextlib.contextmanager
def session_lock(session: SessionRow) -> Iterator[bool]:
    """Non-blocking per-session flock; False when held (or unobtainable: fail closed)."""
    fd = None
    try:
        folder = db.state_dir() / "locks"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(
            folder / f"{session.agent}-{session.session_id}.lock", os.O_CREAT | os.O_RDWR, 0o600
        )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        got = True
    except OSError:
        got = False
    try:
        yield got
    finally:
        if fd is not None:
            os.close(fd)  # releases the lock; children never inherit it (close_fds)


def guarded(adapter: Adapter, session: SessionRow, prompt: str, go: Callable[[], Result]) -> Result:
    """Validate, lock, re-probe (the race since the daemon's probe), then `go`."""
    problem = check(session, prompt)
    if problem:
        return Result(False, problem)
    with session_lock(session) as got:
        if not got:
            return Result(False, "locked")
        info = adapter.probe(session)
        if not info.exists:
            return Result(False, "session_missing")
        if info.running or info.locked:
            return Result(False, "locked")
        return go()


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
            cwd=cwd if cwd_ok(cwd) else "/",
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


def _reap(proc: subprocess.Popen, session: SessionRow) -> None:
    """Record a late exit on the resume row (the daemon only sees the first `GRACE` seconds)."""
    code = proc.wait()
    time.sleep(REAP_SETTLE)
    log.info("resumed turn of %s exited with code %s", session.session_id, code)
    verdict, detail = ("ok", "exited_0") if code == 0 else ("failed", f"exit_{code}")
    try:
        conn = db.connect()
        try:
            conn.execute(
                "UPDATE resumes SET result=?, detail=? WHERE id=(SELECT MAX(id) FROM resumes "
                "WHERE agent=? AND session_id=? AND result='ok' "
                "AND detail IN ('started','started_unknown'))",
                (verdict, detail, session.agent, session.session_id),
            )
        finally:
            conn.close()
    except Exception as exc:
        log.error("recording exit of %s: %s", session.session_id, type(exc).__name__)


def launch(
    argv: list[str],
    session: SessionRow,
    env: Mapping[str, str] | None = None,
    grace: float = GRACE,
) -> Result:
    """Start a resumed turn in the session cwd; wait only `grace` s for startup.

    The turn is not killed on return (it can outlast any timeout): a thread reaps it and records
    the exit code on the resume row.
    """
    if not session.cwd or not Path(session.cwd).is_absolute():
        return Result(False, "bad_cwd")
    cwd = os.path.realpath(session.cwd)
    if not cwd_ok(cwd):
        return Result(False, "bad_cwd")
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
        threading.Thread(target=_reap, args=(proc, session), daemon=True).start()
        return Result(True, "started")
    return Result(code == 0, "exited" if code == 0 else f"exit_{code}")


def processes(proc_root: str = "/proc") -> Iterator[tuple[list[str], str]]:
    """(argv, real cwd) of every readable process except this one."""
    own = str(os.getpid())
    for entry in Path(proc_root).glob("[0-9]*"):
        if entry.name == own:
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [a for a in raw.decode("utf-8", "replace").split("\0") if a]
        try:
            cwd = os.path.realpath(os.readlink(entry / "cwd"))
        except OSError:
            cwd = ""
        yield argv, cwd


def holders(session_id: str, proc_root: str = "/proc") -> list[list[str]]:
    """Argv of other processes that name this session id (an attached TUI or a headless turn)."""
    return [
        argv
        for argv, _ in processes(proc_root)
        if any(a == session_id or a.endswith("=" + session_id) for a in argv[1:])
    ]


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
