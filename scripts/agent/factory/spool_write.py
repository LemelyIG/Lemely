"""Write-only spool writer for factory recovery hooks (docs/agents/factory-contracts.md section 2).

A hook maps its native payload to one spool event and appends it as a file. It
never resumes, prompts, pages, execs or touches the network, and it fails open:
every error ends in exit 0 with no output. Stdlib only.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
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

_SECRET_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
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
)
_HOME = re.compile(r"(/home|/Users)/[^/\s]+")
_SPACE = re.compile(r"\s+")


def excerpt(value: object) -> str | None:
    """Redacted, whitespace-collapsed free text capped at 512 chars, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = _HOME.sub(lambda m: m.group(1) + "/[user]", value)
    for pattern in _SECRET_PATTERNS:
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
    if event != "StopFailure":
        return None
    session = _text(payload, "session_id", "sessionId")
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
    if event not in (None, "Stop"):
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
    if not session:
        return None
    return {
        "v": SCHEMA_VERSION,
        "agent": agent,
        "session_id": session,
        "root_session_id": root,
        "cwd": _text(payload, "cwd", "workingDirectory", "workspaceRoot") or os.getcwd(),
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
        if directory.stat().st_mode & 0o077:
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
