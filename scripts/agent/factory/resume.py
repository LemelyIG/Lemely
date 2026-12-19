"""Cause classifier, due_at scheduling, resume budget, circuit breaker, quotas (contract 4-5)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from . import db
from .db import SessionRow

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

QUOTA_URL = "http://127.0.0.1:3425/v1/magpie/quotas"
PROVIDERS = {
    "claude": "claude",
    "codex": "codex",
    "agy": "gemini",
}  # opencode has no single provider
DAY = 24 * 3600
RESUME_BUDGET = 5
BREAKER_TURNS = 2
QUOTA_SLACK = 300
FRESH_GAP, FRESH_TOKENS = 3600, 200_000
USER_STOP_KINDS = frozenset({"agy.user_cancel", "codex.interrupt"})
NOPROGRESS_KINDS = frozenset({"stop.noprogress", "claude.stop_noprogress"})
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
NEEDS_HUMAN = re.compile(
    r"unauthori[sz]ed|auth\w* (?:expired|failed)|credits?_required|permission prompt|policy|refus",
    re.I,
)
QUOTA = re.compile(r"\b(?:429|402)\b|rate.?limit|resets? in|not asked again before|quota", re.I)
OVERLOAD = re.compile(r"\b5\d\d\b|overload|busy|unavailable", re.I)
RESETS_IN = re.compile(r"resets? in\s+(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", re.I)


class Liveness(NamedTuple):
    exists: bool
    running: bool
    locked: bool
    last_activity: int
    transcript_tokens: int | None


class Result(NamedTuple):
    ok: bool
    detail: str
    new_session_id: str | None = None


class Adapter(Protocol):
    agent: str

    def probe(self, session: SessionRow) -> Liveness: ...

    def resume(self, session: SessionRow, prompt_template: str) -> Result: ...


class FakeAdapter:
    """Test double (real adapters are P1.2). Records every call."""

    def __init__(
        self, agent: str, liveness: Liveness | None = None, result: Result | None = None
    ) -> None:
        self.agent = agent
        self.liveness = liveness or Liveness(True, False, False, 0, None)
        self.result = result or Result(True, "ok")
        self.calls: list[tuple[str, str]] = []

    def probe(self, session: SessionRow) -> Liveness:
        self.calls.append(("probe", session.session_id))
        return self.liveness

    def resume(self, session: SessionRow, prompt_template: str) -> Result:
        self.calls.append(("resume", prompt_template))
        return self.result


# --- classification and scheduling -------------------------------------------------------------


def classify(kind: str, excerpt: str | None) -> str:
    """Spool hint -> cause. Later inputs (store, magpie, liveness) override it at action time."""
    if kind in USER_STOP_KINDS:
        return "user_stop"
    if kind in NOPROGRESS_KINDS:
        return "noprogress"
    text = excerpt or ""
    if NEEDS_HUMAN.search(text):
        return "needs_human"
    if kind == "claude.quota_notice" or QUOTA.search(text):
        return "quota"
    if OVERLOAD.search(text):
        return "overload"
    return "crash"


def excerpt_reset(excerpt: str | None, ts: int) -> int | None:
    """Absolute reset time from 'Resets in 2h10m' relative to the event time."""
    match = RESETS_IN.search(excerpt or "")
    if not match or not (match.group(1) or match.group(2)):
        return None
    return ts + int(match.group(1) or 0) * 3600 + int(match.group(2) or 0) * 60


def due_for(cause: str, now: int, attempts: int = 0, reset: int | None = None) -> int | None:
    """Absolute due_at epoch seconds; None when nothing should be scheduled."""
    if cause == "quota":
        return (reset if reset and reset > now else now) + QUOTA_SLACK
    if cause == "overload":
        return now + 60 * 2 ** min(attempts, 5)
    return {"crash": now + 60, "restart": now + 120}.get(cause)


def resolve_initiative(cwd: str, agent: str, session_id: str) -> str | None:
    """Env, then the lane binding file under the repo's .superpowers/sdd/.bindings."""
    if os.environ.get("LEMELY_AGENT_INITIATIVE"):
        return os.environ["LEMELY_AGENT_INITIATIVE"]
    for parent in Path(cwd).parents if cwd else ():
        binding = parent / ".superpowers/sdd/.bindings" / agent / session_id
        try:
            return binding.read_text(encoding="utf-8").strip()[:128] or None
        except OSError:
            continue
    return None


def apply_event(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    """Fold one ingested event into the session row (called inside spool.ingest's transaction)."""
    agent, sid, ts = event["agent"], event["session_id"], event["ts"]
    old = db.get_session(conn, agent, sid)
    cause = classify(event["kind"], event["excerpt"])
    root = event["root_session_id"] or (old.root_session_id if old else None)
    initiative = (old.initiative if old else None) or resolve_initiative(event["cwd"], agent, sid)
    row = old or SessionRow(
        sid, agent, root, event["cwd"], initiative, "stopped", cause, None, None, None, ts
    )
    row = row._replace(root_session_id=root, cwd=event["cwd"], initiative=initiative, updated_at=ts)
    if row.state in (
        "blocked",
        "user_stopped",
    ):  # terminal until `breaker reset`; the event is only logged
        db.save_session(conn, row)
        return
    if cause == "user_stop":
        row = row._replace(state="user_stopped", last_cause=cause, due_at=None)
    elif cause == "needs_human":
        row = row._replace(state="blocked", last_cause=cause, due_at=None)
        db.add_alert(conn, ts, "page", cause, sid)
    elif cause == "noprogress":
        _trip(conn, row._replace(last_cause=cause), ts)
        return
    else:
        reset = excerpt_reset(event["excerpt"], ts) if cause == "quota" else None
        row = row._replace(
            state="stopped",
            last_cause=cause,
            due_at=due_for(cause, ts, _recent(conn, row, ts), reset),
        )
    db.save_session(conn, row)


# --- quotas ------------------------------------------------------------------------------------


def fetch_quotas(url: str = QUOTA_URL, timeout: float = 3) -> list[dict[str, Any]] | None:
    """Magpie accounts with their windows; None when magpie is unreachable (never block on it)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - fixed loopback URL
            data = json.load(response).get("data")
    except (OSError, ValueError, AttributeError):
        return None
    return data if isinstance(data, list) else None


def _epoch(value: object) -> int | None:
    try:
        return int(datetime.fromisoformat(str(value)).timestamp())
    except ValueError:
        return None


def provider_reset(
    data: list[dict[str, Any]] | None, agent: str, now: int
) -> tuple[bool, int | None]:
    """(every member resting, earliest return). A member rests while a window has 0 left."""
    provider = PROVIDERS.get(agent)
    resets: list[int] = []
    for account in data or ():
        windows = account.get("windows") or []
        if account.get("provider") != provider or not windows:
            continue
        back = [_epoch(w.get("resetsAt")) for w in windows if w.get("remaining") == 0]
        back = [r for r in back if r and r > now]
        if not back:
            return False, None  # at least one member is usable
        resets.append(max(back))
    return (True, min(resets)) if resets else (False, None)


# --- budget, breaker, progress ----------------------------------------------------------------


def _recent(conn: sqlite3.Connection, s: SessionRow, now: int) -> int:
    """Resumes started in the last 24 h (budget input); rows that never started do not count."""
    return conn.execute(
        "SELECT COUNT(*) FROM resumes WHERE agent=? AND session_id=? AND started_at>? "
        "AND result NOT IN ('not_live','locked')",
        (s.agent, s.session_id, now - DAY),
    ).fetchone()[0]


def compute_sig(s: SessionRow) -> str:
    """Progress signature: git HEAD of the session cwd + STATE.md mtime (PR head: later)."""
    parts = []
    try:
        head = subprocess.run(
            ["git", "-C", s.cwd or ".", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        parts.append(head.stdout.strip())
        parts.append(
            str(
                (Path(s.cwd or ".") / ".superpowers/sdd" / (s.initiative or "-") / "STATE.md")
                .stat()
                .st_mtime
            )
        )
    except (OSError, subprocess.SubprocessError):
        pass
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _trip(conn: sqlite3.Connection, s: SessionRow, now: int) -> None:
    conn.execute(
        "INSERT INTO breaker (agent, session_id, noprogress_turns, tripped_at) VALUES (?,?,?,?) "
        "ON CONFLICT(agent, session_id) DO UPDATE SET noprogress_turns=?, tripped_at=?",
        (s.agent, s.session_id, BREAKER_TURNS, now, BREAKER_TURNS, now),
    )
    db.save_session(conn, s._replace(state="blocked", due_at=None, updated_at=now))
    db.add_alert(conn, now, "page", "blocked", s.session_id)


def _noprogress(conn: sqlite3.Connection, s: SessionRow, sig: str, now: int) -> int:
    """Consecutive resumed turns with an unchanged signature, persisted in `breaker`."""
    row = conn.execute(
        "SELECT noprogress_turns FROM breaker WHERE agent=? AND session_id=?",
        (s.agent, s.session_id),
    ).fetchone()
    turns = (row[0] if row else 0) + 1 if s.progress_sig and s.progress_sig == sig else 0
    conn.execute(
        "INSERT INTO breaker (agent, session_id, noprogress_turns) VALUES (?,?,?) "
        "ON CONFLICT(agent, session_id) DO UPDATE SET noprogress_turns=?",
        (s.agent, s.session_id, turns, turns),
    )
    return turns


def reset_breaker(conn: sqlite3.Connection, session_id: str, now: int) -> int:
    """Owner clears `blocked`. Returns the number of sessions cleared."""
    conn.execute(
        "UPDATE breaker SET noprogress_turns=0, reset_at=? WHERE session_id=?", (now, session_id)
    )
    return conn.execute(
        "UPDATE sessions SET state='live', due_at=NULL, progress_sig=NULL, updated_at=? "
        "WHERE session_id=? AND state='blocked'",
        (now, session_id),
    ).rowcount


# --- the tick ----------------------------------------------------------------------------------


def in_scope(s: SessionRow) -> bool:
    root = os.environ.get("LEMELY_FACTORY_ROOT") or str(Path.home() / "Code/Lemely")
    return bool(s.initiative) or (s.cwd or "").startswith(root)


def process_due(
    conn: sqlite3.Connection,
    adapters: dict[str, Adapter],
    *,
    live: bool,
    now: int,
    quotas: Callable[[], list[dict[str, Any]] | None] = fetch_quotas,
    sig_fn: Callable[[SessionRow], str] = compute_sig,
) -> list[dict[str, Any]]:
    """Act on due sessions. `live` needs --live and LEMELY_RECOVERY_HOST=1; else no adapter call."""
    out = []
    for s in db.due_sessions(conn, now):
        out.append(_act(conn, s, adapters, live, now, quotas, sig_fn))
    return out


def _act(
    conn: sqlite3.Connection,
    s: SessionRow,
    adapters: dict[str, Adapter],
    live: bool,
    now: int,
    quotas: Callable[[], list[dict[str, Any]] | None],
    sig_fn: Callable[[SessionRow], str],
) -> dict[str, Any]:
    cause = s.last_cause or "crash"
    used = _recent(conn, s, now)
    template = "reconcile_first"
    action, reason, due, state = "resume", "due", None, s.state

    def finish(result: str | None) -> dict[str, Any]:
        if result:
            conn.execute(
                "INSERT INTO resumes (agent, session_id, cause, template, due_at, started_at, "
                "result, detail) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (s.agent, s.session_id, cause, template, s.due_at, now, result, reason[:200]),
            )
        record = {
            "v": 1,
            "ts": now,
            "agent": s.agent,
            "session_id": s.session_id,
            "cause": cause,
            "would_action": action,
            "template": template,
            "due_at": due,
            "budget_used": used,
            "reason": reason,
        }
        db.shadow(conn, "resume", record, now)
        return record

    def save(sig: str | None = None) -> None:
        db.save_session(
            conn,
            s._replace(state=state, due_at=due, progress_sig=sig or s.progress_sig, updated_at=now),
        )

    if not in_scope(s):
        action, reason, state = "skip", "out_of_scope", "done"
        save()
        return finish(None)
    if cause == "quota":
        resting, reset = provider_reset(quotas(), s.agent, now)
        if resting and reset:
            action, reason, due = "wait", "quota_resting", due_for("quota", now, reset=reset)
            save()
            return finish(None)
    if used >= RESUME_BUDGET:
        action, reason, state = "block", "resume_budget", "blocked"
        db.add_alert(conn, now, "page", "blocked", s.session_id)
        save()
        return finish(None)
    sig = sig_fn(s)
    if _noprogress(conn, s, sig, now) >= BREAKER_TURNS:
        action, reason, state = "block", "no_progress", "blocked"
        conn.execute(
            "UPDATE breaker SET tripped_at=? WHERE agent=? AND session_id=?",
            (now, s.agent, s.session_id),
        )
        db.add_alert(conn, now, "page", "blocked", s.session_id)
        save()
        return finish(None)
    adapter = adapters.get(s.agent)
    if not live or adapter is None:
        action, reason, state = "resume", "dry_run" if not live else "no_adapter", "stopped"
        save(sig)
        return finish("dry_run" if not live else None)
    liveness = adapter.probe(s)
    if not liveness.exists:
        action, reason, state = "block", "session_missing", "blocked"
        save()
        return finish("failed")
    if liveness.running or liveness.locked:
        busy = "locked" if liveness.locked else "not_live"
        action, reason, state = (
            "wait",
            busy,
            "live" if liveness.running and not liveness.locked else "stopped",
        )
        due = now + 120 if liveness.locked else None
        save()
        return finish(busy)
    if (
        now - liveness.last_activity > FRESH_GAP
        and (liveness.transcript_tokens or 0) > FRESH_TOKENS
    ):
        template = "fresh_from_state"
    path = f".superpowers/sdd/{s.initiative}/STATE.md" if s.initiative else "STATE.md"
    prompt = TEMPLATES[template].format(
        cause=cause, state_path=path, initiative=s.initiative, worktree=s.cwd
    )
    result = adapter.resume(s, prompt)
    action, reason = "resume", result.detail[:120]
    if result.ok:
        state = "resuming"
        if result.new_session_id:
            db.save_session(
                conn,
                s._replace(
                    session_id=result.new_session_id,
                    state="live",
                    due_at=None,
                    progress_sig=sig,
                    updated_at=now,
                ),
            )
    else:
        state, due = "stopped", due_for("overload", now, used + 1)
    save(sig)
    return finish("ok" if result.ok else "failed")
