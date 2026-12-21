"""SQLite store (contract section 3): paths, migrations, session rows, shadow rows, alerts."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterator

SIX_HOURS = 6 * 3600

MIGRATIONS: list[tuple[str, ...]] = [
    (
        """CREATE TABLE sessions (
            session_id TEXT NOT NULL, agent TEXT NOT NULL, root_session_id TEXT, cwd TEXT,
            initiative TEXT, state TEXT NOT NULL, last_cause TEXT, last_progress_at INTEGER,
            progress_sig TEXT, due_at INTEGER, updated_at INTEGER NOT NULL,
            PRIMARY KEY (agent, session_id))""",
        "CREATE INDEX sessions_due ON sessions (state, due_at)",
        """CREATE TABLE events (
            id INTEGER PRIMARY KEY, agent TEXT NOT NULL, session_id TEXT NOT NULL,
            kind TEXT NOT NULL, ts INTEGER NOT NULL, excerpt TEXT, hook_version TEXT,
            spool_file TEXT UNIQUE)""",
        """CREATE TABLE resumes (
            id INTEGER PRIMARY KEY, agent TEXT NOT NULL, session_id TEXT NOT NULL,
            cause TEXT, template TEXT, due_at INTEGER, started_at INTEGER, result TEXT,
            detail TEXT)""",
        "CREATE INDEX resumes_session ON resumes (agent, session_id, started_at)",
        """CREATE TABLE budgets (
            scope TEXT NOT NULL, kind TEXT NOT NULL, window_start INTEGER,
            count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (scope, kind))""",
        """CREATE TABLE breaker (
            agent TEXT NOT NULL, session_id TEXT NOT NULL,
            noprogress_turns INTEGER NOT NULL DEFAULT 0, tripped_at INTEGER, reset_at INTEGER,
            PRIMARY KEY (agent, session_id))""",
        """CREATE TABLE decisions_shadow (
            id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, module TEXT NOT NULL,
            record TEXT NOT NULL)""",
        """CREATE TABLE metrics_runs (
            id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, name TEXT NOT NULL,
            window_from INTEGER, window_to INTEGER, out_path TEXT)""",
        """CREATE TABLE feedback_index (
            event_id TEXT PRIMARY KEY, ts INTEGER NOT NULL, agent TEXT, session_id TEXT,
            turn_class TEXT, classified_at INTEGER)""",
        """CREATE TABLE alerts (
            id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, "class" TEXT NOT NULL, cause TEXT,
            session_id TEXT, channel TEXT, dedupe_key TEXT, sent INTEGER NOT NULL DEFAULT 0)""",
        "CREATE INDEX alerts_dedupe ON alerts (dedupe_key, ts)",
    ),
]


class SessionRow(NamedTuple):
    session_id: str
    agent: str
    root_session_id: str | None
    cwd: str | None
    initiative: str | None
    state: str  # live | stopped | resuming | blocked | done | user_stopped
    last_cause: str | None
    last_progress_at: int | None
    progress_sig: str | None
    due_at: int | None
    updated_at: int


COLUMNS = ",".join(SessionRow._fields)


def state_dir() -> Path:
    return Path(
        os.environ.get("LEMELY_FACTORY_STATE") or Path.home() / ".local/state/lemely/factory"
    )


def db_path() -> Path:
    return state_dir() / "factory.db"


def allowed_roots() -> list[Path]:
    """Where a session cwd may live: the repo (and its worktrees) plus OpenCode worktrees."""
    extra = os.environ.get("LEMELY_FACTORY_EXTRA_ROOTS")
    extras = (
        extra.split(os.pathsep)
        if extra is not None
        else [str(Path.home() / ".local/share/opencode/worktree")]
    )
    root = os.environ.get("LEMELY_FACTORY_ROOT") or str(Path.home() / "Code/Lemely")
    return [Path(os.path.realpath(p)) for p in (root, *extras) if p]


def under_roots(cwd: str) -> bool:
    """True when the real path of `cwd` is under an allowed root (by path components)."""
    real = Path(os.path.realpath(cwd))
    return any(real.is_relative_to(root) for root in allowed_roots())


@contextmanager
def txn(conn: sqlite3.Connection) -> Iterator[None]:
    """One write transaction on the autocommit connection: commit, or roll back on error."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def migrate(conn: sqlite3.Connection) -> None:
    """Apply MIGRATIONS[i] for i >= user_version, one transaction each."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for index in range(version, len(MIGRATIONS)):
        with txn(conn):
            for statement in MIGRATIONS[index]:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {index + 1}")


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fresh = not path.exists()
    conn = sqlite3.connect(path, isolation_level=None, timeout=5)
    if fresh:
        path.chmod(0o600)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    migrate(conn)
    return conn


def connect_existing() -> sqlite3.Connection:
    """Open an initialized store without creating files or waiting on a writer."""
    path = db_path().absolute().as_uri()
    conn = sqlite3.connect(f"{path}?mode=rw", uri=True, isolation_level=None, timeout=0.02)
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != len(MIGRATIONS):
            raise sqlite3.DatabaseError("factory database has an unsupported schema")
    except BaseException:
        conn.close()
        raise
    return conn


def get_budget(conn: sqlite3.Connection, scope: str, kind: str) -> tuple[int, int | None] | None:
    row = conn.execute(
        "SELECT count, window_start FROM budgets WHERE scope=? AND kind=?", (scope, kind)
    ).fetchone()
    return (row[0], row[1]) if row else None


def save_budget(conn: sqlite3.Connection, scope: str, kind: str, count: int, start: int) -> None:
    conn.execute(
        "INSERT INTO budgets (scope, kind, count, window_start) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(scope, kind) DO UPDATE SET "
        "count=excluded.count, window_start=excluded.window_start",
        (scope, kind, count, start),
    )


def bump_budget(conn: sqlite3.Connection, scope: str, kind: str, now: int) -> int:
    """Increment atomically, joining the caller's transaction when one is open."""
    with nullcontext() if conn.in_transaction else txn(conn):
        return conn.execute(
            "INSERT INTO budgets (scope, kind, count, window_start) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(scope, kind) DO UPDATE SET count=count+1 RETURNING count",
            (scope, kind, now),
        ).fetchone()[0]


def reset_budget(conn: sqlite3.Connection, scope: str, kind: str) -> None:
    conn.execute("DELETE FROM budgets WHERE scope=? AND kind=?", (scope, kind))


def observe_breaker(conn: sqlite3.Connection, agent: str, session: str, changed: bool) -> int:
    """Record progress or another unchanged turn, preserving the daemon's trip metadata."""
    count = 0 if changed else 1
    return conn.execute(
        "INSERT INTO breaker (agent, session_id, noprogress_turns) VALUES (?, ?, ?) "
        "ON CONFLICT(agent, session_id) DO UPDATE SET "
        "noprogress_turns=CASE WHEN excluded.noprogress_turns=0 THEN 0 "
        "ELSE min(noprogress_turns+1, 3) END RETURNING noprogress_turns",
        (agent, session, count),
    ).fetchone()[0]


def get_session(conn: sqlite3.Connection, agent: str, session_id: str) -> SessionRow | None:
    row = conn.execute(
        f"SELECT {COLUMNS} FROM sessions WHERE agent=? AND session_id=?",  # noqa: S608
        (agent, session_id),
    ).fetchone()
    return SessionRow(*row) if row else None


def save_session(conn: sqlite3.Connection, row: SessionRow) -> None:
    marks = ",".join("?" * len(SessionRow._fields))
    conn.execute(f"INSERT OR REPLACE INTO sessions ({COLUMNS}) VALUES ({marks})", row)  # noqa: S608


def due_sessions(conn: sqlite3.Connection, now: int) -> list[SessionRow]:
    rows = conn.execute(
        f"SELECT {COLUMNS} FROM sessions "  # noqa: S608
        "WHERE state='stopped' AND due_at IS NOT NULL AND due_at<=? ORDER BY due_at",
        (now,),
    ).fetchall()
    return [SessionRow(*row) for row in rows]


def shadow(conn: sqlite3.Connection, module: str, record: dict[str, Any], now: int) -> None:
    conn.execute(
        "INSERT INTO decisions_shadow (ts, module, record) VALUES (?,?,?)",
        (now, module, json.dumps(record, sort_keys=True)),
    )


def add_alert(conn: sqlite3.Connection, now: int, cls: str, cause: str, session_id: str) -> bool:
    """Queue an alert row (sent=0); one per (cause, session_id) per 6 h. True if queued."""
    key = f"{cause}:{session_id}"
    recent = conn.execute(
        'SELECT 1 FROM alerts WHERE dedupe_key=? AND "class"=? AND ts>?',
        (key, cls, now - SIX_HOURS),
    ).fetchone()
    if recent:
        return False
    conn.execute(
        'INSERT INTO alerts (ts, "class", cause, session_id, dedupe_key, sent) '
        "VALUES (?,?,?,?,?,0)",
        (now, cls, cause, session_id, key),
    )
    return True
