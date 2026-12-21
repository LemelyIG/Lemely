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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

log = logging.getLogger("lemely-recovery")

POLL = 30  # seconds between ticks; scheduling itself is due_at in SQLite
TIMEOUT: float = 60  # every agentapi call (contract 5)
MAX_PER_TICK = 3  # same fan-out cap as factoryd
EXPIRE = 6 * 3600  # a request this far past due (app was off) is closed, not replayed
SWARM_MAX = 5  # members revived per root (swarm max 6 lanes including the root)
RESUME_BUDGET = 5  # resumes per session per rolling 24 h (contract 4)
DAY = 24 * 3600
STALE = 600  # a claim with no result after this long was interrupted (factoryd STARTED_STALE)
FRESH_MODEL = "group/plan-first-med"  # explicit group: tiers do not map to groups (p0-spikes g)
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
INITIATIVE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
CAUSE = re.compile(r"[a-z_]{1,32}")
SAFE_PATH = re.compile(r"/[A-Za-z0-9._/-]{1,255}")  # cwd text that may appear in a prompt
RUNNING = "CASCADE_RUN_STATUS_RUNNING"
# Byte-for-byte copy of factory.resume.TEMPLATES; a test keeps them equal.
TEMPLATES = {
    "reconcile_first": (
        "Recovery resume after {cause}. Before repeating any side effect, reconcile git status, "
        "open PRs and STATE.md"
        ' ({state_path}), then continue from STATE.md "Next step". Report what was redone.'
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


class Outcome(NamedTuple):  # one agentapi call: ok, ids-only detail, parsed JSON body
    ok: bool
    detail: str
    body: dict[str, Any] | None


class Request(NamedTuple):  # a due `resumes` request row joined with its `sessions` row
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


def _path(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or _home(default))


def state_dir() -> Path:  # factory.db and the STOP kill switch
    return _path("LEMELY_FACTORY_STATE", ".local/state/lemely/factory")


def summaries_path() -> Path:  # the desktop's conversation index (read-only)
    return _path("LEMELY_AGY_SUMMARIES", ".gemini/antigravity/conversation_summaries.db")


def spool_dir() -> Path:  # hook events not yet ingested by factoryd
    return _path("LEMELY_SPOOL_DIR", ".local/state/lemely/recovery/spool")


def presence_dir() -> Path:  # per-conversation presence locks written by the desktop
    return _path("LEMELY_AGY_PRESENCE", ".gemini/antigravity/presence")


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
    if done.returncode != 0:
        return Outcome(False, f"agentapi_rc_{done.returncode}", body)
    if body is None:
        return Outcome(False, "bad_output", None)
    if "error" in body:  # any error key, even falsy, is a failure
        return Outcome(False, "agentapi_error", body)
    return Outcome(True, "ok", body)


def _error_text(outcome: Outcome) -> str:
    error = (outcome.body or {}).get("error")
    return error if isinstance(error, str) else ""


def send(session_id: str, prompt: str) -> Outcome:
    """Continue a desktop conversation as the user."""
    return run_agentapi(["send-message", "--as-user", "--", session_id, prompt])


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
    """None when resumable, else (result, detail). Fails closed: an unknown state never sends."""
    meta = run_agentapi(["get-conversation-metadata", session_id])
    if not meta.ok:
        if "not_found" in _error_text(meta):
            return "failed", "session_missing"
        return "failed", "metadata_error" if meta.detail == "agentapi_error" else meta.detail
    info = summary(session_id)
    if info is None:
        return "not_live", "unknown"
    status, busy, killed, _parent = info
    if killed:
        return "failed", "killed"
    if status == RUNNING or busy:
        return "not_live", "running"
    return None


def user_cancelled(session_id: str) -> bool:
    """True when the newest pending spool event (by its `ts`) for this conversation is a cancel."""
    directory = spool_dir()
    try:
        names = [n for n in os.listdir(directory) if n.endswith(".json") and not n.startswith(".")]
    except OSError:
        return False
    events: list[tuple[float, str, object]] = []
    for name in names:
        try:
            event = json.loads((directory / name).read_text(encoding="utf-8"))
            if not isinstance(event, dict) or event.get("session_id") != session_id:
                continue
            ts = datetime.fromisoformat(str(event.get("ts")))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
        except (OSError, ValueError):
            continue
        events.append((ts.timestamp(), name, event.get("kind")))
    return bool(events) and max(events)[2] == "agy.user_cancel"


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
    worktree = safe_cwd(req.cwd)
    if worktree is None:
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
        worktree=worktree,
    )


def safe_cwd(cwd: str | None) -> str | None:
    """The realpath of an existing directory under the project root, in a plain path charset."""
    if not cwd or not os.path.isabs(cwd) or not os.path.isdir(cwd):
        return None
    real = os.path.realpath(cwd)
    if not Path(real).is_relative_to(project_root()) or not SAFE_PATH.fullmatch(real):
        return None
    return real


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


# --- swarm revive --------------------------------------------------------------------------------


def _recent(conn: sqlite3.Connection, session_id: str, now: int) -> int:
    """Resumes in the last 24 h plus open rows (pending or claimed) for this session."""
    return conn.execute(
        "SELECT COUNT(*) FROM resumes WHERE agent='agy' AND session_id=? "
        "AND (started_at>? OR result IS NULL)",
        (session_id, now - DAY),
    ).fetchone()[0]


def revive_swarm(conn: sqlite3.Connection, root: str, now: int) -> int:
    """After a root resumes, queue its stopped members as pending request rows.

    Queued rows go through the same path as factoryd's requests on a later tick: claim, user
    cancel, liveness probe, the per-tick cap and one result row each. A member with an open
    row is skipped, so it is never sent twice.
    """
    members = conn.execute(
        "SELECT session_id FROM sessions WHERE agent='agy' AND root_session_id=? "
        "AND session_id<>? AND state='stopped' ORDER BY updated_at, session_id",
        (root, root),
    ).fetchall()
    queued = 0
    for (member,) in members:
        if queued >= SWARM_MAX:
            break
        if not valid_id(member) or _recent(conn, member, now) >= RESUME_BUDGET:
            continue
        open_row = conn.execute(
            "SELECT 1 FROM resumes WHERE agent='agy' AND session_id=? AND result IS NULL",
            (member,),
        ).fetchone()
        if open_row:
            continue
        conn.execute(
            "INSERT INTO resumes (agent, session_id, cause, template, due_at) "
            "VALUES ('agy',?,'swarm_revive','continue_turn',?)",
            (member, now),
        )
        queued += 1
    if queued:
        log.info("swarm members queued: %s", queued)
    return queued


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
            if result == "ok" and req.template != "fresh_from_state":
                revive_swarm(conn, req.session_id, now)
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
