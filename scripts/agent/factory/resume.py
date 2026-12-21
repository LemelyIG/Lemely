"""Cause classifier, due_at scheduling, resume budget, circuit breaker, quotas (contract 4-5)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol

from . import db, spool
from .db import SessionRow

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable

log = logging.getLogger("factoryd")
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
MAX_RESUMES_PER_TICK = 3  # a stale burst (daemon was down) must not fan out
STARTED_STALE = 600  # a write-ahead 'started' row older than this was interrupted
LOCKED_RETRY = 120
NO_ADAPTER_RETRY = 600  # live without an adapter: re-queue until adapters ship (P1.2)
NO_RETRY = frozenset({"fresh_unsupported"})  # adapter results that need a human, not a retry
USER_STOP_KINDS = frozenset({"agy.user_cancel", "codex.interrupt"})
NOPROGRESS_KINDS = frozenset({"stop.noprogress", "claude.stop_noprogress"})
# Claude user interrupts emit no spool event: resume Claude only on an explicit error/quota notice.
RESUME_ONLY_ON = {"claude": frozenset({"claude.stop_failure", "claude.quota_notice"})}
INITIATIVE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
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
# P1.8 supplies a PR-head lookup (needs gh); it joins progress_sig when set.
PR_HEAD_PROVIDER: Callable[[SessionRow], str | None] | None = None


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

    def probe(self, session: SessionRow) -> Liveness:
        """Read-only and side-effect free: it also runs in dry-run."""
        ...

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
    """The session's lane binding under .superpowers/sdd/.bindings (never the daemon's env)."""
    for parent in (Path(cwd), *Path(cwd).parents) if cwd else ():
        try:
            name = (parent / ".superpowers/sdd/.bindings" / agent / session_id).read_text("utf-8")
        except OSError:
            continue
        return name.strip() if INITIATIVE.fullmatch(name.strip()) else None
    return None


def _user_active_since(conn: sqlite3.Connection, s: SessionRow) -> bool:
    """A typed owner turn (feedback_index, P1.7) after the stop: the session is in use again."""
    return (
        conn.execute(
            "SELECT 1 FROM feedback_index WHERE agent=? AND session_id=? AND ts>? LIMIT 1",
            (s.agent, s.session_id, s.updated_at),
        ).fetchone()
        is not None
    )


def apply_event(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    """Fold one ingested event into the session row (called inside spool.ingest's transaction)."""
    agent, sid, ts, kind = event["agent"], event["session_id"], event["ts"], event["kind"]
    old = db.get_session(conn, agent, sid)
    cause = classify(kind, event["excerpt"])
    root = event["root_session_id"] or (old.root_session_id if old else None)
    initiative = (old.initiative if old else None) or resolve_initiative(event["cwd"], agent, sid)
    row = old or SessionRow(
        sid, agent, root, event["cwd"], initiative, "stopped", cause, None, None, None, ts
    )
    row = row._replace(root_session_id=root, cwd=event["cwd"], initiative=initiative)
    if row.state in ("blocked", "user_stopped"):
        # Terminal (updated_at keeps the stop time) until `breaker reset` or a typed owner turn.
        if not _user_active_since(conn, row):
            db.save_session(conn, row)
            return
        row = row._replace(state="stopped", progress_sig=None)
    row = row._replace(updated_at=ts)
    if cause == "user_stop":
        row = row._replace(state="user_stopped", last_cause=cause, due_at=None)
    elif cause == "needs_human":
        row = row._replace(state="blocked", last_cause=cause, due_at=None)
        db.add_alert(conn, ts, "page", cause, sid)
    elif cause == "noprogress":
        _trip(conn, row._replace(last_cause=cause), ts)
        return
    elif agent in RESUME_ONLY_ON and kind not in RESUME_ONLY_ON[agent]:
        pass  # logged only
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
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - loopback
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
    """Resumes started in the last 24 h (budget input), since the last `breaker reset`.

    Rows that never ran (not_live, locked) and dry-run rows do not count; 'started' rows do.
    """
    row = conn.execute(
        "SELECT reset_at FROM breaker WHERE agent=? AND session_id=?", (s.agent, s.session_id)
    ).fetchone()
    floor = max(now - DAY, (row[0] or 0) if row else 0)
    return conn.execute(
        "SELECT COUNT(*) FROM resumes WHERE agent=? AND session_id=? AND started_at>? "
        "AND result NOT IN ('not_live','locked','dry_run')",
        (s.agent, s.session_id, floor),
    ).fetchone()[0]


def compute_sig(s: SessionRow, *, state_path: Path | None = None) -> str | None:
    """Progress signature: git HEAD + STATE.md mtime (+ PR head when P1.8 supplies one).

    None when it cannot be known (not a git checkout): the breaker then stays out of the way.
    """
    try:
        head = subprocess.run(
            ["git", "-C", s.cwd or ".", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if head.returncode != 0 or not head.stdout.strip():
        return None
    state = (
        state_path or Path(s.cwd or ".") / ".superpowers/sdd" / (s.initiative or "-") / "STATE.md"
    )
    try:
        mtime = str(state.stat().st_mtime_ns)
    except OSError:
        mtime = "no-state"
    pr = ""
    if PR_HEAD_PROVIDER is not None:
        try:
            pr = PR_HEAD_PROVIDER(s) or ""
        except Exception:
            pr = ""
    return hashlib.sha256(f"{head.stdout.strip()}|{mtime}|{pr}".encode()).hexdigest()[:16]


def _trip(conn: sqlite3.Connection, s: SessionRow, now: int) -> None:
    conn.execute(
        "INSERT INTO breaker (agent, session_id, noprogress_turns, tripped_at) VALUES (?,?,?,?) "
        "ON CONFLICT(agent, session_id) DO UPDATE SET noprogress_turns=?, tripped_at=?",
        (s.agent, s.session_id, BREAKER_TURNS, now, BREAKER_TURNS, now),
    )
    db.save_session(conn, s._replace(state="blocked", due_at=None, updated_at=now))
    db.add_alert(conn, now, "page", "blocked", s.session_id)


def _turns_if_resumed(conn: sqlite3.Connection, s: SessionRow, sig: str | None) -> int:
    """No-progress count a resume now would make; read-only, so waiting ticks never move it."""
    if sig is None or sig != s.progress_sig:
        return 0
    row = conn.execute(
        "SELECT noprogress_turns FROM breaker WHERE agent=? AND session_id=?",
        (s.agent, s.session_id),
    ).fetchone()
    return (row[0] if row else 0) + 1


def reset_breaker(conn: sqlite3.Connection, session_id: str, now: int) -> int:
    """Owner clears `blocked`/`user_stopped`, the breaker and the resume budget (reset_at floor)."""
    with db.txn(conn):
        conn.execute(
            "INSERT INTO breaker (agent, session_id, noprogress_turns, reset_at) "
            "SELECT agent, session_id, 0, ? FROM sessions "
            "WHERE session_id=? AND state IN ('blocked','user_stopped') "
            "ON CONFLICT(agent, session_id) DO UPDATE SET noprogress_turns=0, reset_at=?",
            (now, session_id, now),
        )
        return conn.execute(
            "UPDATE sessions SET state='live', due_at=NULL, progress_sig=NULL, updated_at=? "
            "WHERE session_id=? AND state IN ('blocked','user_stopped')",
            (now, session_id),
        ).rowcount


def recover_started(conn: sqlite3.Connection, now: int) -> None:
    """After a crash mid-resume: close stale write-ahead rows as failed (still counted)."""
    stale = conn.execute(
        "SELECT agent, session_id FROM resumes WHERE result='started' AND started_at<?",
        (now - STARTED_STALE,),
    ).fetchall()
    with db.txn(conn):
        conn.execute(
            "UPDATE resumes SET result='failed', detail='interrupted' "
            "WHERE result='started' AND started_at<?",
            (now - STARTED_STALE,),
        )
        for agent, session_id in stale:
            conn.execute(
                "UPDATE sessions SET state='live', due_at=NULL WHERE agent=? AND session_id=? "
                "AND state='resuming'",
                (agent, session_id),
            )


# --- the tick ----------------------------------------------------------------------------------


class Plan(NamedTuple):
    action: str  # resume | wait | block | skip
    reason: str
    state: str
    due: int | None = None
    template: str = "reconcile_first"
    result: str | None = None  # resumes.result to record when no resume is attempted
    page: bool = False
    turns: int = 0
    sig: str | None = None


def in_scope(s: SessionRow) -> bool:
    return bool(s.cwd) and db.under_roots(s.cwd)


def process_due(
    conn: sqlite3.Connection,
    adapters: dict[str, Adapter],
    *,
    live: bool,
    now: int,
    quotas: Callable[[], list[dict[str, Any]] | None] = fetch_quotas,
    sig_fn: Callable[[SessionRow], str | None] = compute_sig,
) -> list[dict[str, Any]]:
    """Act on due sessions; only `live` (--live and the host env) runs resume(), probe() always."""
    recover_started(conn, now)
    out: list[dict[str, Any]] = []
    attempts = 0
    for s in db.due_sessions(conn, now):
        if attempts >= MAX_RESUMES_PER_TICK:
            break
        try:
            record = _act(conn, s, adapters.get(s.agent), live, now, quotas, sig_fn)
        except Exception as exc:
            log.error("session %s: %s", s.session_id, type(exc).__name__)
            conn.execute(
                "UPDATE sessions SET due_at=? WHERE agent=? AND session_id=?",
                (now + 300, s.agent, s.session_id),
            )
            continue
        attempts += record["would_action"] == "resume"
        out.append(record)
    return out


def _decide(
    conn: sqlite3.Connection,
    s: SessionRow,
    adapter: Adapter | None,
    now: int,
    quotas: Callable[[], list[dict[str, Any]] | None],
    sig_fn: Callable[[SessionRow], str | None],
) -> tuple[Plan, Liveness | None]:
    """Everything that is read-only: scope, quota, budget, breaker, liveness."""
    cause = s.last_cause or "crash"
    if not in_scope(s):
        return Plan("skip", "out_of_scope", "done"), None
    if cause == "quota":
        resting, reset = provider_reset(quotas(), s.agent, now)
        if resting and reset:
            return Plan("wait", "quota_resting", s.state, due_for("quota", now, reset=reset)), None
    if _recent(conn, s, now) >= RESUME_BUDGET:
        return Plan("block", "resume_budget", "blocked", page=True), None
    sig = sig_fn(s)
    turns = _turns_if_resumed(conn, s, sig)
    if turns >= BREAKER_TURNS:
        return Plan("block", "no_progress", "blocked", page=True), None
    if adapter is None:
        return Plan("wait", "no_adapter", s.state, now + NO_ADAPTER_RETRY), None
    info = adapter.probe(s)
    if not info.exists:
        return Plan("block", "session_missing", "blocked", result="failed"), info
    if info.locked:
        return Plan("wait", "locked", s.state, now + LOCKED_RETRY, result="locked"), info
    if info.running:
        return Plan("wait", "running", "live", result="not_live"), info
    fresh = now - info.last_activity > FRESH_GAP and (info.transcript_tokens or 0) > FRESH_TOKENS
    template = "fresh_from_state" if fresh else "reconcile_first"
    return Plan("resume", "due", "resuming", template=template, turns=turns, sig=sig), info


def _act(
    conn: sqlite3.Connection,
    s: SessionRow,
    adapter: Adapter | None,
    live: bool,
    now: int,
    quotas: Callable[[], list[dict[str, Any]] | None],
    sig_fn: Callable[[SessionRow], str | None],
) -> dict[str, Any]:
    plan, info = _decide(conn, s, adapter, now, quotas, sig_fn)
    cause = s.last_cause or "crash"
    used = _recent(conn, s, now)

    def shadow(reason: str, due: int | None) -> dict[str, Any]:
        record = {
            "v": 1,
            "ts": now,
            "agent": s.agent,
            "session_id": s.session_id,
            "cwd": s.cwd,
            "initiative": s.initiative,
            "cause": cause,
            "would_action": plan.action,
            "template": plan.template,
            "due_at": due,
            "budget_used": used,
            "reason": reason,
            "probe": None if info is None else info._asdict(),
        }
        db.shadow(conn, "resume", record, now)
        return record

    if plan.action == "resume" and live and adapter is not None:
        return _resume(conn, s, adapter, plan, cause, used, shadow, now)
    state, due, result, page = plan.state, plan.due, plan.result, plan.page
    if not live:
        # Dry-run decides and records but changes nothing else: no budget, breaker, state or page.
        result = "dry_run" if plan.action == "resume" else None
        page = False
        if plan.action in ("block", "resume") or plan.reason == "no_adapter":
            state, due = "stopped", None
    with db.txn(conn):
        if result:
            conn.execute(
                "INSERT INTO resumes (agent, session_id, cause, template, due_at, started_at, "
                "result, detail) VALUES (?,?,?,?,?,?,?,?)",
                (s.agent, s.session_id, cause, plan.template, s.due_at, now, result, plan.reason),
            )
        db.save_session(conn, s._replace(state=state, due_at=due, updated_at=now))
        if page:
            db.add_alert(conn, now, "page", "blocked", s.session_id)
        return shadow("dry_run" if result == "dry_run" else plan.reason, due)


def _resume(
    conn: sqlite3.Connection,
    s: SessionRow,
    adapter: Adapter,
    plan: Plan,
    cause: str,
    used: int,
    shadow: Callable[[str, int | None], dict[str, Any]],
    now: int,
) -> dict[str, Any]:
    """Write-ahead: 'started' row, state and breaker commit BEFORE the adapter runs."""
    path = f".superpowers/sdd/{s.initiative}/STATE.md" if s.initiative else "STATE.md"
    prompt = TEMPLATES[plan.template].format(
        cause=cause, state_path=path, initiative=s.initiative, worktree=s.cwd
    )
    with db.txn(conn):
        rid = conn.execute(
            "INSERT INTO resumes (agent, session_id, cause, template, due_at, started_at, result) "
            "VALUES (?,?,?,?,?,?,'started')",
            (s.agent, s.session_id, cause, plan.template, s.due_at, now),
        ).lastrowid
        conn.execute(
            "INSERT INTO breaker (agent, session_id, noprogress_turns) VALUES (?,?,?) "
            "ON CONFLICT(agent, session_id) DO UPDATE SET noprogress_turns=?",
            (s.agent, s.session_id, plan.turns, plan.turns),
        )
        sig = plan.sig or s.progress_sig
        db.save_session(
            conn, s._replace(state="resuming", due_at=None, progress_sig=sig, updated_at=now)
        )
    try:
        result = adapter.resume(s, prompt)
    except Exception as exc:
        result = Result(False, type(exc).__name__)
    detail = result.detail[:120]
    with db.txn(conn):
        verdict = "ok" if result.ok else "failed"
        conn.execute("UPDATE resumes SET result=?, detail=? WHERE id=?", (verdict, detail, rid))
        if not result.ok and result.detail in NO_RETRY:
            blocked = s._replace(state="blocked", last_cause="needs_human", due_at=None)
            db.save_session(conn, blocked._replace(progress_sig=sig))
            db.add_alert(conn, now, "page", "needs_human", s.session_id)
        elif not result.ok:
            retry = due_for("overload", now, used + 1)
            db.save_session(conn, s._replace(state="stopped", due_at=retry, progress_sig=sig))
        elif spool.valid_id(result.new_session_id):
            db.save_session(conn, s._replace(state="done", due_at=None, progress_sig=sig))
            fresh = s._replace(session_id=result.new_session_id, state="live", due_at=None)
            db.save_session(conn, fresh._replace(progress_sig=sig, updated_at=now))
        return shadow(detail or verdict, None)
