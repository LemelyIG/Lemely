"""Write-only spool writer for factory recovery hooks (docs/agents/factory-contracts.md section 2).

A hook maps its native payload to one spool event and appends it as a file. It
never resumes, prompts, pages, execs or touches the network, and it fails open:
every error ends in exit 0 with no output. Stdlib only.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Any

HOOK_VERSION = "p1.3-1"
SCHEMA_VERSION = 1
AGENTS = ("claude", "codex", "agy", "opencode")
EXCERPT_MAX = 512
STDIN_MAX = 1 << 20
REDACTED = "[redacted]"

_SECRET_SOURCES = (
    r"(?i)\b[\w-]*(?:token|key|secret|passw(?:or)?d|auth(?:orization)?|credential)[\w-]*\s*[=:]\s*(?:bearer\s+|basic\s+)?\S+",
    r"(?i)\b(?:bearer|basic)\s+[\w.~+/=-]{8,}",
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    r"\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    r"\b(?:sk|pk|rk)-[\w-]{8,}",
    r"\b(?:gh[pousr]_|github_pat_|xox[abprs]-|glpat-|npm_)[\w-]{8,}",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}",
    r"\bAIza[\w-]{20,}",
    r"\b[A-Za-z0-9_-]{32,}={0,2}",
)
# Stricter than [A-Za-z0-9._:-]{1,128}: no leading "-" so an id can never read as a flag.
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
CWD_MAX = 4096
_HOME = re.compile(r"(/home|/Users)/[^/\s]+")
_SPACE = re.compile(r"\s+")


@functools.cache
def _secret_patterns() -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(source) for source in _SECRET_SOURCES)


def excerpt(value: object) -> str | None:
    """Redacted, whitespace-collapsed free text capped at 512 chars, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = _HOME.sub(lambda m: m.group(1) + "/[user]", value)
    for pattern in _secret_patterns():
        text = pattern.sub(REDACTED, text)
    text = _SPACE.sub(" ", text).strip()
    return text[:EXCERPT_MAX] or None


# (kind, session_id, root_session_id, error text) or None when the event is not spooled.
Mapped = tuple[str, str | None, str | None, str | None] | None


def _text(payload: dict[str, Any], *names: str) -> str | None:
    for name in names:
        value = payload.get(name)
        if isinstance(value, str) and value:
            return value
    return None


def _joined(*parts: str | None) -> str | None:
    kept = [part for part in parts if part]
    return ": ".join(kept) if kept else None


def _claude(payload: dict[str, Any], event: str | None) -> Mapped:
    session = _text(payload, "session_id", "sessionId")
    if event == "Notification":
        kind = _text(payload, "notification_type") or ""
        if kind.startswith("quota_auto_resume"):
            return ("claude.quota_notice", session, None, _text(payload, "message"))
        return None
    if event != "StopFailure":
        return None
    error = _joined(_text(payload, "error"), _text(payload, "error_details", "error_detail"))
    return ("claude.stop_failure", session, None, error)


def _codex(payload: dict[str, Any], event: str | None) -> Mapped:
    session = _text(payload, "session_id", "sessionId")
    if event == "PostModelRequest" and payload.get("status") == "failed":
        return ("codex.model_failed", session, None, _text(payload, "error"))
    if event == "Interrupt":
        return ("codex.interrupt", session, None, None)
    return None


def _agy(payload: dict[str, Any], event: str | None) -> Mapped:
    if event != "Stop":
        return None
    reason = payload.get("terminationReason")
    session = _text(payload, "conversationId", "session_id") or _text(payload, "rootConversationId")
    root = _text(payload, "rootConversationId")
    root = root if root and root != session else None
    if reason == "ERROR":
        return ("agy.stop_error", session, root, _text(payload, "error"))
    if reason == "USER_CANCELED":
        return ("agy.user_cancel", session, root, None)
    return None


_MAPPERS = {"claude": _claude, "codex": _codex, "agy": _agy}


def valid_cwd(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= CWD_MAX
        and "\0" not in value
        and os.path.isabs(value)
        and os.path.normpath(value) in (value, value.rstrip("/"))
    )


def _cwd(payload: dict[str, Any]) -> str | None:
    """The agent's working directory: `cwd`, else the first agy `workspacePaths`, else ours."""
    given = payload.get("cwd")
    if given is None:
        paths = payload.get("workspacePaths")
        given = paths[0] if isinstance(paths, list) and paths else os.getcwd()
    return given if valid_cwd(given) else None


def utc_iso(now: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def build_event(
    agent: str,
    payload: object,
    event: str | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Map a native hook payload to a spool event, or None when it is not one."""
    mapper = _MAPPERS.get(agent)
    if mapper is None or not isinstance(payload, dict):
        return None
    event = event or _text(payload, "hook_event_name", "hookEventName")
    mapped = mapper(payload, event)
    if mapped is None:
        return None
    kind, session, root, error = mapped
    cwd = _cwd(payload)
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session) or cwd is None:
        return None
    if root is not None and not SESSION_ID.fullmatch(root):
        root = None
    return {
        "v": SCHEMA_VERSION,
        "agent": agent,
        "session_id": session,
        "root_session_id": root,
        "cwd": cwd,
        "ts": utc_iso(time.time() if now is None else now),
        "kind": kind,
        "error_text_excerpt": excerpt(error),
        "hook_version": HOOK_VERSION,
    }


def spool_dir() -> Path:
    override = os.environ.get("LEMELY_SPOOL_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "state" / "lemely" / "recovery" / "spool"


def write_event(
    event: dict[str, Any],
    directory: Path | None = None,
    now: float | None = None,
    rand: str | None = None,
) -> Path | None:
    """Atomically write one spool file (tmp, fsync, replace). None on any failure."""
    directory = directory or spool_dir()
    stamp = time.time() if now is None else now
    name = f"{int(stamp * 1000)}-{event['agent']}-{rand or os.urandom(4).hex()}.json"
    tmp = directory / f".{name}.tmp"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(directory)  # refuse a symlinked or foreign-owned spool dir
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return None
        if info.st_mode & 0o077:
            os.chmod(directory, 0o700)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(event, separators=(",", ":"), ensure_ascii=False))
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        final = directory / name
        os.replace(tmp, final)
        return final
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        return None


def main(argv: list[str]) -> int:
    """`spool-event <agent> [native-event-name]`; payload JSON on stdin. Always 0."""
    try:
        agent = argv[1] if len(argv) > 1 else ""
        event = argv[2] if len(argv) > 2 else None
        raw = sys.stdin.read(STDIN_MAX)
        built = build_event(agent, json.loads(raw), event)
        if built:
            write_event(built)
    except Exception:  # noqa: S110 - hooks fail open
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
