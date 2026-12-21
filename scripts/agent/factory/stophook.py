"""Bounded continuation at native Stop hooks (factory contract section 6)."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import db, spool_write

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator

GATE_MESSAGE = "The lane gate failed. Fix the failures, then run the gate again."
KEEP_GOING_MESSAGE = "Continue with the next step recorded in STATE.md."
COMPOUND_MESSAGE = "Record any reusable lesson per the compound step, then stop."
GATE_TIMEOUT = 530
# A pending `continued` flag older than this is stale (e.g. the continuation was cancelled
# before reaching the database); expiring treats the next stop as human, which fails safe.
CONTINUED_TTL = 20 * 60
RETRY, FINAL = 1, 2  # `continued` kinds: keep-going/gate retry vs. compound final message
NEXT_STEP = re.compile(r"^#{1,6}[ \t]+Next step[ \t]*\r?$", re.MULTILINE | re.IGNORECASE)
HEADING = re.compile(r"^#{1,6}[ \t]+", re.MULTILINE)


def _git(root: Path, *args: str, optional: bool = False) -> bytes:
    result = subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=1,
        check=False,
    )
    if optional and result.returncode == 1:
        return b""
    result.check_returncode()
    return result.stdout


def _gate_signature(root: Path, main_root: Path) -> int | None:
    """Distinguish committed, staged and working-tree changes in a linked checkout."""
    if root == main_root:
        return None
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    head = _git(root, "rev-parse", "HEAD").strip()
    base = _git(
        root, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/develop", optional=True
    )
    if not base:
        base = _git(main_root, "rev-parse", "HEAD")
    if not status and head == _git(root, "merge-base", "HEAD", base.decode().strip()).strip():
        return None
    digest = hashlib.sha256(os.fsencode(root) + b"\0" + head + b"\0" + status)
    if status:
        digest.update(_git(root, "diff", "--cached", "--raw", "-z", "--no-renames"))
    paths = iter(status.rstrip(b"\0").split(b"\0")) if status else iter(())
    for entry in paths:
        if b"R" in entry[:2] or b"C" in entry[:2]:
            next(paths)
        try:
            stat = (root / os.fsdecode(entry[3:])).lstat()
        except FileNotFoundError:
            continue
        digest.update(f"{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}\0".encode())
    return int.from_bytes(digest.digest()[:8]) >> 1


@contextmanager
def _gate_lock(script: Path, *, needed: bool) -> Iterator[None]:
    if not needed:
        yield
        return
    if not script.is_file() or script.resolve() != script:
        raise OSError("lane gate is unavailable")
    with script.open("rb") as handle:
        # Never wait for another hook's gate or hold a SQLite write lock during the check.
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _run_gate(script: Path, root: Path) -> bool:
    process = subprocess.Popen(
        [str(script), "--fast"],
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,  # a timeout also kills runners the gate started
    )
    try:
        return process.wait(timeout=GATE_TIMEOUT) == 0
    except BaseException:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise


def _has_next_step(state: Path) -> bool:
    with state.open(encoding="utf-8") as handle:
        text = handle.read(24_000)
    heading = NEXT_STEP.search(text)
    if not heading:
        return False
    end = HEADING.search(text, heading.end())
    return bool(text[heading.end() : end.start() if end else None].strip())


def _progress(cwd: str, state: Path, agent: str, session: str) -> int:
    from . import resume

    row = db.SessionRow(
        session, agent, None, cwd, state.parent.name, "live", None, None, None, None, 0
    )
    signature = resume.compute_sig(row, state_path=state)
    if signature is None:
        raise OSError("progress signature is unavailable")
    return int(signature, 16) >> 1


def _noprogress(agent: str, session: str, root: str | None, cwd: str) -> None:
    record = {
        "v": 1,
        "agent": agent,
        "session_id": session,
        "root_session_id": root,
        "cwd": cwd,
        "ts": spool_write.utc_iso(time.time()),
        "kind": "stop.noprogress",
        "error_text_excerpt": None,
        "hook_version": "p1.4-1",
    }
    if spool_write.write_event(record) is None:
        raise OSError("stop event could not be stored")


def _decide(
    conn: sqlite3.Connection,
    agent: str,
    session: str,
    scope: str,
    state: Path | None,
    progress: int | None,
    gate: int | None,
    gate_failed: bool,
    compound: bool,
    active: bool,
) -> tuple[str | None, bool]:
    """Evaluate and persist the ordered decisions in the caller's short transaction.

    The no-progress breaker counts only automated continuations: the previous stop in
    this scope returned a message (the one-shot `continued` flag) or the native
    continuation flag is set. A stop after a human-driven turn resets the breaker.
    """
    now = int(time.time())
    pending = db.get_budget(conn, scope, "continued")
    if pending is not None and (pending[1] or 0) < now - CONTINUED_TTL:
        pending = None
    db.reset_budget(conn, scope, "continued")
    # A stop after the compound (final) message is a normal finish, never a stuck loop.
    automated = (active or pending is not None) and (pending is None or pending[0] != FINAL)
    message, noprogress = _rules(
        conn, agent, session, scope, state, progress, gate, gate_failed, compound, automated, now
    )
    if message:
        kind = FINAL if message == COMPOUND_MESSAGE else RETRY
        db.save_budget(conn, scope, "continued", kind, now)
    return message, noprogress


def _rules(
    conn: sqlite3.Connection,
    agent: str,
    session: str,
    scope: str,
    state: Path | None,
    progress: int | None,
    gate: int | None,
    gate_failed: bool,
    compound: bool,
    automated: bool,
    now: int,
) -> tuple[str | None, bool]:
    if gate is None:
        db.reset_budget(conn, scope, "gate_sig")
    elif gate_failed:
        # Counters bound native re-entry: three gate blocks, then one noprogress stop,
        # per failing tree; a new failing tree starts its own three retries.
        # A human-driven stop also starts a fresh window: only automated stops advance the cap.
        if not automated or db.get_budget(conn, scope, "gate_fail_sig") != (1, gate):
            db.reset_budget(conn, scope, "gate_retry")
        db.save_budget(conn, scope, "gate_fail_sig", 1, gate)
        retries = db.bump_budget(conn, scope, "gate_retry", now)
        return (GATE_MESSAGE, False) if retries <= 3 else (None, retries == 4)
    elif db.get_budget(conn, scope, "gate_sig") != (1, gate):
        db.save_budget(conn, scope, "gate_sig", 1, gate)
        db.reset_budget(conn, scope, "gate_fail_sig")
        db.reset_budget(conn, scope, "gate_retry")

    if state is not None:
        initiative = f"initiative:{state.parent.name}"
        if progress is not None:
            previous = db.get_budget(conn, scope, "progress_sig")
            changed = previous != (1, progress)
            if changed:
                db.save_budget(conn, scope, "progress_sig", 1, progress)
            # A human-driven turn is not a stuck loop: it resets the count like progress.
            turns = db.observe_breaker(conn, agent, session, changed or not automated)
            if previous is not None and changed:
                if db.bump_budget(conn, initiative, "keep_going", now) <= 5:
                    return KEEP_GOING_MESSAGE, False
                db.reset_budget(conn, initiative, "keep_going")
                return None, False
            if turns >= 2:
                db.reset_budget(conn, initiative, "keep_going")
                return None, turns == 2
        db.reset_budget(conn, initiative, "keep_going")

    if compound and db.get_budget(conn, scope, "compound") is None:
        db.bump_budget(conn, scope, "compound", now)
        return COMPOUND_MESSAGE, False
    return None, False


def _evaluate(
    agent: str,
    event: dict[str, Any],
    cwd: Path,
    initiative: str | None,
    worktree_roots: Callable[[Path], tuple[Path, ...]],
    state_path: Callable[..., Path | None],
) -> str | None:
    if agent == "agy":
        # Same record as the former spool-event shim, before any validation or DB access.
        reported = spool_write.build_event(agent, event, "Stop")
        if reported and spool_write.write_event(reported) is None:
            raise OSError("agy stop event could not be stored")
        if event.get("terminationReason") in ("ERROR", "USER_CANCELED"):
            return None
        if event.get("fullyIdle") is False:
            return None
        session = event.get("conversationId") or event.get("rootConversationId")
        root_session = event.get("rootConversationId")
        active = event.get("continuationActive") is True
        paths = event.get("workspacePaths")
        workdir = event.get("cwd") or (paths[0] if isinstance(paths, list) and paths else str(cwd))
    else:
        session = event.get("sessionID" if agent == "opencode" else "session_id")
        root_session = None
        active = event.get("stop_hook_active") is True
        workdir = event.get("cwd")
    if agent == "claude" and event.get("background_tasks"):
        return None
    if not isinstance(session, str) or not spool_write.SESSION_ID.fullmatch(session):
        raise ValueError("invalid stop session")
    if active and not db.db_path().is_file():
        return None

    scope = "session:" + hashlib.sha256(f"{agent}:{session}".encode()).hexdigest()
    if not spool_write.valid_cwd(workdir) or not db.under_roots(workdir):
        raise ValueError("invalid stop working directory")
    if not isinstance(root_session, str) or not spool_write.SESSION_ID.fullmatch(root_session):
        root_session = None
    if root_session == session:
        root_session = None

    with closing(db.connect_existing()) as conn:
        roots = worktree_roots(Path(workdir))
        if roots[-1] != db.allowed_roots()[0]:
            return None
        gate = _gate_signature(roots[0], roots[-1])
        script = roots[0] / "scripts/check.sh"
        needed = gate is not None and db.get_budget(conn, scope, "gate_sig") != (1, gate)
        # An unchanged tree reuses its failed result instead of re-running the gate.
        known = needed and db.get_budget(conn, scope, "gate_fail_sig") == (1, gate)
        with _gate_lock(script, needed=needed and not known):
            if needed:
                # Probe for the write lock first: a gate whose result cannot be saved is wasted.
                with db.txn(conn):
                    pass
            gate_failed = needed and (known or not _run_gate(script, roots[0]))
            state = progress = None
            if not gate_failed:
                state = state_path(
                    Path(workdir),
                    initiative,
                    active=True,
                    sessions=((agent, root_session or session),),
                )
                if state and _has_next_step(state):
                    progress = _progress(workdir, state, agent, session)
            # Compound only for initiative work: a bound STATE or a lane, never an agy subagent.
            compound = (state is not None or roots[0] != roots[-1]) and root_session is None
            with db.txn(conn):
                message, noprogress = _decide(
                    conn,
                    agent,
                    session,
                    scope,
                    state,
                    progress,
                    gate,
                    gate_failed,
                    compound,
                    active,
                )
    if noprogress:
        _noprogress(agent, session, root_session, workdir)
    return message


def main(
    agent: str,
    cwd: Path,
    initiative: str | None,
    worktree_roots: Callable[[Path], tuple[Path, ...]],
    state_path: Callable[..., Path | None],
) -> int:
    """Read native JSON and write only a complete decision. Internal errors allow a stop."""
    try:
        event = json.loads(sys.stdin.read(spool_write.STDIN_MAX))
        if not isinstance(event, dict):
            return 0
        message = _evaluate(agent, event, cwd, initiative, worktree_roots, state_path)
        if agent == "agy":
            print(json.dumps({"decision": "continue", "message": message} if message else {}))
        elif agent == "opencode" and message:
            print(json.dumps({"message": message}))
        elif message:
            print(json.dumps({"decision": "block", "reason": message}))
    except Exception:
        return 0
    return 0
