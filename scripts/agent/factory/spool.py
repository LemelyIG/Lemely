"""Spool ingest (contract section 2): hook files -> events; ingested to done/, bad to bad/."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

AGENTS = ("claude", "codex", "agy", "opencode")
KINDS = frozenset(
    {
        "claude.stop_failure",
        "claude.quota_notice",
        "claude.stop_noprogress",
        "codex.model_failed",
        "codex.interrupt",
        "agy.stop_error",
        "agy.user_cancel",
        "opencode.session_error",
        "opencode.idle_after_error",
        "stop.noprogress",
    }
)
EXCERPT_MAX = 512
READ_MAX = 64 * 1024
DONE_TTL = 7 * 24 * 3600
SECRET = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.-]+|\b(?:sk|ghp|gho|xox[a-z]|AIza)[\w-]{8,}|bearer\s+\S+|\b[A-Za-z0-9_-]{32,}\b",
    re.IGNORECASE,
)

Apply = Callable[[sqlite3.Connection, dict[str, Any]], None]


def spool_dir() -> Path:
    return Path(
        os.environ.get("LEMELY_SPOOL_DIR") or Path.home() / ".local/state/lemely/recovery/spool"
    )


def redact(text: str | None) -> str | None:
    """Defence in depth: hooks already redact; drop token/key/email shapes and cap the length."""
    return None if text is None else SECRET.sub("[redacted]", str(text))[:EXCERPT_MAX]


def write_spool(directory: Path, record: dict[str, Any]) -> Path:
    """Atomic spool write (tmp, fsync, replace) for tests and tooling; hooks carry their own."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = f"{int(time.time() * 1000)}-{record['agent']}-{secrets.token_hex(4)}.json"
    tmp = directory / f".{name}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, directory / name)
    return directory / name


def parse(raw: str) -> dict[str, Any]:
    """Validate one spool object and return the event dict; ValueError when unusable."""
    obj = json.loads(raw)
    if not isinstance(obj, dict) or obj.get("v") != 1:
        raise ValueError("schema")
    if obj.get("agent") not in AGENTS or obj.get("kind") not in KINDS:
        raise ValueError("agent or kind")
    session_id, cwd = obj.get("session_id"), obj.get("cwd")
    if not isinstance(session_id, str) or not session_id or not isinstance(cwd, str):
        raise ValueError("ids")
    ts = int(datetime.fromisoformat(str(obj["ts"])).astimezone(UTC).timestamp())
    root = obj.get("root_session_id")
    return {
        "agent": obj["agent"],
        "session_id": session_id,
        "root_session_id": root if isinstance(root, str) else None,
        "cwd": cwd,
        "ts": ts,
        "kind": obj["kind"],
        "excerpt": redact(obj.get("error_text_excerpt")),
        "hook_version": str(obj.get("hook_version", ""))[:32],
    }


def ingest(conn: sqlite3.Connection, directory: Path, apply: Apply, now: int) -> int:
    """Spool -> events once; `apply` folds each event into session state. Returns the count."""
    if not directory.is_dir():
        return 0
    done, bad = directory / "done", directory / "bad"
    count = 0
    for path in sorted(directory.glob("*.json")):  # readers ignore dot-files
        if path.name.startswith(".") or not path.is_file() or path.is_symlink():
            continue
        try:
            with path.open(encoding="utf-8") as handle:
                event = parse(handle.read(READ_MAX))
        except (OSError, ValueError, KeyError, TypeError):
            _move(path, bad)
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO events "
                "(agent, session_id, kind, ts, excerpt, hook_version, spool_file)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    event["agent"],
                    event["session_id"],
                    event["kind"],
                    event["ts"],
                    event["excerpt"],
                    event["hook_version"],
                    path.name,
                ),
            )
            if cursor.rowcount:
                apply(conn, event)
                count += 1
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        _move(path, done)
    _prune(done, now)
    return count


def _move(path: Path, target: Path) -> None:
    target.mkdir(exist_ok=True, mode=0o700)
    os.replace(path, target / path.name)


def _prune(done: Path, now: int) -> None:
    if not done.is_dir():
        return
    for path in done.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < now - DONE_TTL:
                path.unlink()
        except OSError:
            continue
