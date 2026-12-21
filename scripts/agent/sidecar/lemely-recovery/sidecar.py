#!/usr/bin/env python3
"""lemely-recovery: the Antigravity sidecar that performs agy desktop resumes (factory P1.5).

`factoryd` cannot post into a desktop conversation (`agentapi send-message --as-user` works
only inside a sidecar), so it writes a request row into `resumes` (agent `agy`, absolute
`due_at`, result and started_at NULL). This process claims a due row by setting started_at,
re-checks liveness, sends one fixed template and writes an enumerated result back to the same
row (`dry_run`, without calling agentapi, unless LEMELY_RECOVERY_LIVE=1). Its clock is
`due_at` in SQLite, never sidecar ticks, which the Language Server skips while it restarts.

Stdlib only. No shell: every agentapi call is an argv list with validated ids. Logs carry
row ids and results only, never conversation ids or prompt text.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple

log = logging.getLogger("lemely-recovery")

POLL = 30  # seconds between ticks; scheduling itself is due_at in SQLite
TIMEOUT: float = 60  # every agentapi call (contract 5)
MAX_PER_TICK = 3  # same fan-out cap as factoryd
EXPIRE = 6 * 3600  # a request this far past due (app was off) is closed, not replayed
STALE = 600  # a claim with no result after this long was interrupted (factoryd STARTED_STALE)
FRESH_MODEL = "group/plan-first-med"  # explicit group: tiers do not map to groups (p0-spikes g)
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
INITIATIVE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
CAUSE = re.compile(r"[a-z_]{1,32}")
RUNNING = "CASCADE_RUN_STATUS_RUNNING"
# Byte-for-byte copy of factory.resume.TEMPLATES; a test keeps them equal.
TEMPLATES = {
    "reconcile_first": (
        "Recovery resume after {cause}. Before repeating any side effect, reconcile git status, "
        "open PRs and "
        'STATE.md ({state_path}), then continue from STATE.md "Next step". Report what was redone.'
    ),
    "continue_turn": (
        "Continue the interrupted turn. Reconcile first if any command may have half-run."
    ),
    "fresh_from_state": (
        "New session continuing initiative {initiative}. Read {state_path} and any HANDOFF.md "
        "in {worktree}; "
        "reconcile git, PRs and DB; continue the next step."
    ),
}


class Outcome(NamedTuple):
    """One agentapi call: ok, a short ids-only detail, and the parsed JSON body."""

    ok: bool
    detail: str
    body: dict[str, Any] | None


class Request(NamedTuple):
    """A due `resumes` request row joined with its `sessions` row."""

    id: int
    session_id: str
    cause: str | None
    template: str | None
    due_at: int
    cwd: str | None
    initiative: str | None


# --- paths and gates -----------------------------------------------------------------------------


def _home(rel: str) -> Path:
    return Path.home() / rel


def state_dir() -> Path:
    """Where factoryd keeps factory.db and the STOP kill switch."""
    return Path(os.environ.get("LEMELY_FACTORY_STATE") or _home(".local/state/lemely/factory"))


def summaries_path() -> Path:
    """The desktop's conversation index (read-only)."""
    default = _home(".gemini/antigravity/conversation_summaries.db")
    return Path(os.environ.get("LEMELY_AGY_SUMMARIES") or default)


def spool_dir() -> Path:
    """Pending hook events not yet ingested by factoryd."""
    default = _home(".local/state/lemely/recovery/spool")
    return Path(os.environ.get("LEMELY_SPOOL_DIR") or default)


def presence_dir() -> Path:
    """Per-conversation presence locks written by the desktop."""
    default = _home(".gemini/antigravity/presence")
    return Path(os.environ.get("LEMELY_AGY_PRESENCE") or default)


def agentapi_path() -> str | None:
    """The agentapi binary: override, PATH, then the desktop's bundled copy."""
    override = os.environ.get("LEMELY_AGENTAPI")
    if override:
        return override if os.access(override, os.X_OK) else None
    found = shutil.which("agentapi")
    if found:
        return found
    bundled = _home(".gemini/antigravity/bin/agentapi")
    return str(bundled) if os.access(bundled, os.X_OK) else None


def project_root() -> Path:
    """Session cwds must resolve under this root (the repo and its worktrees)."""
    root = os.environ.get("LEMELY_FACTORY_ROOT") or str(_home("Code/Lemely"))
    return Path(os.path.realpath(root))


def gated() -> bool:
    """True when this tick must do nothing: no host opt-in, or the factory kill switch."""
    if os.environ.get("LEMELY_RECOVERY_HOST") != "1":
        return True
    return (state_dir() / "STOP").exists()


def live() -> bool:
    """Dry-run unless the host opts in; dry-run never calls agentapi."""
    return os.environ.get("LEMELY_RECOVERY_LIVE") == "1"


def child_env() -> dict[str, str]:
    """The sidecar's injected env for agentapi, minus the host opt-in."""
    env = dict(os.environ)
    env.pop("LEMELY_RECOVERY_HOST", None)
    env.pop("LEMELY_RECOVERY_LIVE", None)
    return env


# --- agentapi ------------------------------------------------------------------------------------


def run_agentapi(args: list[str]) -> Outcome:
    """Run agentapi with argv only. Errors can come back as JSON on exit 0: check the key."""
    binary = agentapi_path()
    if binary is None:
        return Outcome(False, "agentapi_missing", None)
    try:
        done = subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            env=child_env(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Outcome(False, "timeout", None)
    except OSError:
        return Outcome(False, "agentapi_missing", None)
    try:
        body = json.loads(done.stdout or "null")
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = None
    error = body.get("error") if body else None
    if done.returncode != 0:
        return Outcome(False, f"agentapi_rc_{done.returncode}", body)
    if body is None:
        return Outcome(False, "bad_output", None)
    if error:
        return Outcome(False, "agentapi_error", body)
    return Outcome(True, "ok", body)


def _error_text(outcome: Outcome) -> str:
    error = (outcome.body or {}).get("error")
    return error if isinstance(error, str) else ""


def send(session_id: str, prompt: str) -> Outcome:
    """Continue a desktop conversation as the user."""
    return run_agentapi(["send-message", "--as-user", session_id, prompt])


def fresh(prompt: str) -> Outcome:
    """Start a new conversation; ok only with a valid `.response.newConversation.conversationId`."""
    outcome = run_agentapi(["new-conversation", f"--model={FRESH_MODEL}", "--", prompt])
    if not outcome.ok:
        return outcome
    response = (outcome.body or {}).get("response")
    new = response.get("newConversation") if isinstance(response, dict) else None
    cid = new.get("conversationId") if isinstance(new, dict) else None
    if not valid_id(cid):
        return Outcome(False, "no_conversation_id", outcome.body)
    return Outcome(True, f"fresh:{cid}", outcome.body)


# --- liveness ------------------------------------------------------------------------------------


def valid_id(value: object) -> bool:
    """Same id rule as the spool: no leading dash, so an id is never read as a flag."""
    return isinstance(value, str) and ID.fullmatch(value) is not None


def summary(session_id: str) -> tuple[str, bool, bool, str] | None:
    """(status, busy, killed, parent) from the desktop index, or None when unknown."""
    path = summaries_path()
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute(
                "SELECT status, not_fully_idle, killed, parent_conversation_id "
                "FROM conversation_summaries WHERE conversation_id=?",
                (session_id,),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    return str(row[0] or ""), bool(row[1]), bool(row[2]), str(row[3] or "")


def probe(session_id: str) -> tuple[str, str] | None:
    """None when resumable, else (result, detail) for the row."""
    meta = run_agentapi(["get-conversation-metadata", session_id])
    if not meta.ok:
        if "not_found" in _error_text(meta):
            return "failed", "session_missing"
        return "failed", "metadata_error" if meta.detail == "agentapi_error" else meta.detail
    info = summary(session_id)
    if info is not None:
        status, busy, killed, _parent = info
        if killed:
            return "failed", "killed"
        if status == RUNNING or busy:
            return "not_live", "running"
    return None


def user_cancelled(session_id: str) -> bool:
    """True when the newest pending spool event for this conversation is a user cancel."""
    directory = spool_dir()
    try:
        names = sorted(
            n for n in os.listdir(directory) if n.endswith(".json") and not n.startswith(".")
        )
    except OSError:
        return False
    latest = None
    for name in names:
        try:
            event = json.loads((directory / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(event, dict) and event.get("session_id") == session_id:
            latest = event.get("kind")
    return latest == "agy.user_cancel"


# --- request rows --------------------------------------------------------------------------------


def connect() -> sqlite3.Connection | None:
    """factory.db when factoryd has created it; the sidecar never creates or migrates it."""
    path = state_dir() / "factory.db"
    if not path.exists():
        return None
    conn = sqlite3.connect(path, isolation_level=None, timeout=5)
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def due_requests(conn: sqlite3.Connection, now: int) -> list[Request]:
    """Due agy request rows, oldest first, with session cwd and initiative."""
    rows = conn.execute(
        "SELECT r.id, r.session_id, r.cause, r.template, r.due_at, s.cwd, s.initiative "
        "FROM resumes r LEFT JOIN sessions s ON s.agent=r.agent AND s.session_id=r.session_id "
        "WHERE r.agent='agy' AND r.result IS NULL AND r.started_at IS NULL AND r.due_at<=? "
        "ORDER BY r.due_at, r.id",
        (now,),
    ).fetchall()
    return [Request(*row) for row in rows]


def claim(conn: sqlite3.Connection, rid: int, now: int) -> bool:
    """Claim a pending row once by setting started_at; the result stays NULL until finish()."""
    cur = conn.execute(
        "UPDATE resumes SET started_at=? WHERE id=? AND started_at IS NULL AND result IS NULL",
        (now, rid),
    )
    return cur.rowcount == 1


def close_stale(conn: sqlite3.Connection, now: int) -> int:
    """Claims left without a result by a crash are closed as failed (they still count)."""
    return conn.execute(
        "UPDATE resumes SET result='failed', detail='interrupted' WHERE agent='agy' "
        "AND result IS NULL AND started_at IS NOT NULL AND started_at<?",
        (now - STALE,),
    ).rowcount


def finish(conn: sqlite3.Connection, rid: int, result: str, detail: str) -> None:
    """Write the Result back to the request row."""
    conn.execute("UPDATE resumes SET result=?, detail=? WHERE id=?", (result, detail[:120], rid))


def prompt_for(req: Request) -> str | None:
    """The fixed template filled with ids and paths only, or None when the row is not valid."""
    if not valid_id(req.session_id) or req.template not in TEMPLATES:
        return None
    if req.cause is not None and not CAUSE.fullmatch(req.cause):
        return None
    if not req.cwd or not os.path.isabs(req.cwd):
        return None
    if not Path(os.path.realpath(req.cwd)).is_relative_to(project_root()):
        return None
    if req.initiative is not None and not INITIATIVE.fullmatch(req.initiative):
        return None
    if req.template == "fresh_from_state" and req.initiative is None:
        return None
    state_path = f".superpowers/sdd/{req.initiative}/STATE.md" if req.initiative else "STATE.md"
    return TEMPLATES[req.template].format(
        cause=req.cause or "crash",
        state_path=state_path,
        initiative=req.initiative,
        worktree=req.cwd,
    )


def perform(req: Request) -> tuple[str, str]:
    """Liveness check then the one agentapi action; returns (result, detail)."""
    prompt = prompt_for(req)
    if prompt is None:
        return "failed", "invalid_request"
    if user_cancelled(req.session_id):
        return "failed", "user_stop"
    if not live():
        return "dry_run", str(req.template)
    blocked = probe(req.session_id)
    if blocked is not None:
        return blocked
    outcome = fresh(prompt) if req.template == "fresh_from_state" else send(req.session_id, prompt)
    return ("ok" if outcome.ok else "failed"), outcome.detail


# --- the tick ------------------------------------------------------------------------------------


def tick(now: int | None = None) -> list[tuple[int, str]]:
    """One pass over due request rows; returns (row id, result) pairs."""
    now = int(time.time()) if now is None else now
    if gated() or not presence_dir().is_dir():  # no presence dir: the desktop never ran here
        return []
    conn = connect()
    if conn is None:
        return []
    done: list[tuple[int, str]] = []
    try:
        close_stale(conn, now)
        for req in due_requests(conn, now):
            if len(done) >= MAX_PER_TICK:
                break
            if not claim(conn, req.id, now):
                continue
            if now - req.due_at > EXPIRE:
                result, detail = "failed", "expired"
            else:
                try:
                    result, detail = perform(req)
                except Exception as exc:
                    result, detail = "failed", type(exc).__name__
            finish(conn, req.id, result, detail)
            log.info("request row %s: %s", req.id, result)
            done.append((req.id, result))
    finally:
        conn.close()
    return done


def main(argv: list[str] | None = None) -> int:
    """`sidecar.py` loops forever (restart_policy always); `--once` runs one tick."""
    parser = argparse.ArgumentParser(prog="lemely-recovery")
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    while True:
        try:
            tick()
        except (sqlite3.Error, OSError) as exc:
            log.warning("tick failed: %s", type(exc).__name__)
        if args.once:
            return 0
        time.sleep(POLL)


if __name__ == "__main__":
    sys.exit(main())
