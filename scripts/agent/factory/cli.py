"""factoryd command line (contract section 1): run, ingest, breaker reset; others lazily."""

from __future__ import annotations

import argparse
import fcntl
import importlib
import json
import logging
import os
import sys
import time
from contextlib import closing
from typing import TYPE_CHECKING

from . import alerts, db, resume, spool

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Sequence

TICK_SECONDS = 60
MAX_INGEST = 200  # per tick; a stale spool burst drains over several ticks
LATER = {"status": "P1.8", "admit": "P1.9", "dispatch": "Phase 3"}


def stopped() -> bool:
    return (db.state_dir() / "STOP").exists()


def live_allowed(requested: bool) -> bool:
    """Acting needs --live and LEMELY_RECOVERY_HOST=1 (set only in the systemd unit)."""
    return requested and os.environ.get("LEMELY_RECOVERY_HOST") == "1"


def tick(
    conn: sqlite3.Connection,
    adapters: dict[str, resume.Adapter],
    *,
    live: bool,
    now: int | None = None,
) -> list[dict]:
    """One pass: ingest spool, then act on due sessions. A STOP file makes it a no-op."""
    if stopped():
        return []
    now = int(time.time()) if now is None else now
    spool.ingest(conn, spool.spool_dir(), resume.apply_event, now, limit=MAX_INGEST)
    return resume.process_due(conn, adapters, live=live, now=now)


def heartbeat(live: bool, decisions: int, error: str | None) -> None:
    """Liveness file for P1.8 status and the dead-man's switch: written every tick, even in STOP."""
    path = db.state_dir() / "heartbeat.json"
    body = {
        "v": 1,
        "ts": int(time.time()),
        "dry_run": not live,
        "decisions": decisions,
        "error": error,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(body), encoding="utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, path)


def alert_config() -> alerts.Config:
    """`~/.config/lemely/factory.toml`; `LEMELY_FACTORY_CONFIG` overrides it (tests, admit)."""
    return alerts.load_config(os.environ.get("LEMELY_FACTORY_CONFIG") or None)


def send_alerts(conn: sqlite3.Connection) -> int:
    """Send alert rows queued by resume (channel NULL, sent 0); return how many were delivered.

    Pages are sent live even while resumes are dry-run (owner decision 2026-12-21): they only
    inform. A queued row stays queued until it is delivered, has used MAX_ATTEMPTS failed sends,
    or is older than the 6 h dedupe window; `alerts._allowed` spaces the retries (5/15/60 min)
    and rows skipped by the per-tick send budget are simply tried again next tick.
    """
    # No LIMIT: rows backing off must not starve new pages; the 6 h expiry bounds the queue.
    rows = conn.execute(
        "SELECT id, ts, cause, session_id FROM alerts "
        "WHERE channel IS NULL AND sent = 0 ORDER BY id",
    ).fetchall()
    if not rows:
        return 0
    channels = alerts.build_channels(alert_config(), alerts.urllib_transport)  # before any write
    now = int(time.time())

    def outcome(ts: int, cause: str, sid: str | None) -> str | None:
        """Why the queued row is finished (done/failed/expired/skipped), or None if still due."""
        alert = alerts.classify({"cause": cause, "ts": ts, "session_id": sid}, now)
        if alert is None or alert.klass != "page":
            return "skipped"
        key = alert.dedupe_key
        if conn.execute(
            "SELECT 1 FROM alerts WHERE dedupe_key = ? AND sent = 1 AND ts >= ? LIMIT 1",
            (key, min(ts, now - alerts.PAGE_DEDUPE_SECONDS)),
        ).fetchone():
            return "done"
        fails = conn.execute(
            "SELECT COUNT(DISTINCT ts) FROM alerts WHERE dedupe_key = ? AND sent = -1 AND ts >= ?",
            (key, ts),
        ).fetchone()[0]
        if fails >= alerts.MAX_ATTEMPTS:
            return "failed"
        return "expired" if now - ts > alerts.PAGE_DEDUPE_SECONDS else None

    def retire() -> list[tuple[int, int, str, str | None]]:
        """Mark finished rows `queue_<outcome>`; return the rows still due."""
        due = []
        for row_id, ts, cause, sid in rows:
            done = outcome(ts, cause, sid)
            if done:
                conn.execute(
                    "UPDATE alerts SET channel = ? WHERE id = ?", (f"queue_{done}", row_id)
                )
            else:
                due.append((row_id, ts, cause, sid))
        conn.commit()
        return due

    rows = retire()
    signals = [{"cause": cause, "ts": ts, "session_id": sid} for _, ts, cause, sid in rows]
    delivered = len(alerts.dispatch(signals, conn, channels, live=True, now=now))
    pending = len(retire())
    if delivered or pending:
        logging.getLogger("factoryd").info("alerts: %d delivered, %d pending", delivered, pending)
    return delivered


def adapters_for_run() -> dict[str, resume.Adapter]:
    """Real adapters (P1.2, `factory.adapters`); a missing package means nothing can be resumed."""
    try:
        return importlib.import_module("factory.adapters").build()
    except ModuleNotFoundError as exc:  # a broken adapter module must surface, not vanish
        if exc.name != "factory.adapters":
            raise
        return {}


def run(args: argparse.Namespace) -> int:
    if args.live and not live_allowed(True):
        print("refusing --live: LEMELY_RECOVERY_HOST=1 is not set", file=sys.stderr)
        return 2
    live = live_allowed(args.live)
    db.state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="factoryd %(levelname)s %(message)s"
    )
    with (db.state_dir() / "factoryd.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another factoryd is running", file=sys.stderr)
            return 1
        with closing(db.connect()) as conn:
            adapters = adapters_for_run()
            # Off-host dead-man's switch (contract section 9): pinged from this loop only.
            beat = alerts.Heartbeat(
                alerts.heartbeat_url_getter(alert_config), alerts.urllib_transport
            )
            while True:
                decisions: list[dict] = []
                error = None
                try:
                    decisions = tick(conn, adapters, live=live)
                except Exception as exc:
                    error = type(exc).__name__
                    logging.getLogger("factoryd").error("tick failed: %s", error)
                if args.admit:  # shadow admission writes decisions_shadow only
                    from . import admit

                    try:  # a shadow failure must not stop the loop or its heartbeat
                        admit.tick(conn)
                    except Exception as exc:
                        logging.getLogger("factoryd").error("admit failed: %s", type(exc).__name__)
                heartbeat(live, len(decisions), error)
                beat.beat()  # never raises; independent of alert sends
                try:
                    send_alerts(conn)
                except Exception as exc:
                    logging.getLogger("factoryd").error("alerts failed: %s", type(exc).__name__)
                mode = "live" if live else "dry-run"
                print(f"tick: {len(decisions)} decision(s), {mode}", flush=True)
                if args.once:
                    return 1 if error else 0
                time.sleep(TICK_SECONDS)


def ingest(_: argparse.Namespace) -> int:
    with closing(db.connect()) as conn:
        count = spool.ingest(conn, spool.spool_dir(), resume.apply_event, int(time.time()))
    print(f"ingested {count}")
    return 0


def breaker_reset(args: argparse.Namespace) -> int:
    with closing(db.connect()) as conn:
        cleared = resume.reset_breaker(conn, args.session_id, int(time.time()))
    print(f"cleared {cleared}")
    return 0 if cleared else 1


def later(args: argparse.Namespace) -> int:
    """Commands owned by other lanes: import their module when present, else say so (exit 0)."""
    try:
        module = importlib.import_module(f"factory.{args.cmd}")
    except ImportError:
        print(f"{args.cmd}: not implemented ({LATER[args.cmd]})")
        return 0
    return int(module.main(args) or 0) if hasattr(module, "main") else 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog="factoryd", description="Resume stopped agent sessions (dry-run by default)."
    )
    sub = top.add_subparsers(dest="cmd", required=True)
    cmd = sub.add_parser("run", help="main loop")
    cmd.add_argument("--live", action="store_true", help="act (needs LEMELY_RECOVERY_HOST=1)")
    cmd.add_argument("--once", action="store_true", help="one tick, then exit")
    cmd.add_argument("--admit", action="store_true", help="also run a shadow admission tick (P1.9)")
    cmd.set_defaults(func=run)
    sub.add_parser("ingest", help="spool to events once").set_defaults(func=ingest)
    breaker = sub.add_parser("breaker", help="circuit breaker").add_subparsers(
        dest="action", required=True
    )
    reset = breaker.add_parser("reset", help="clear a blocked session")
    reset.add_argument("session_id")
    reset.set_defaults(func=breaker_reset)
    for name in LATER:
        other = sub.add_parser(name, help=f"{LATER[name]}")
        other.add_argument("rest", nargs=argparse.REMAINDER)
        other.set_defaults(func=later)
    return top


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in LATER:  # argparse REMAINDER rejects a leading option: pass it through
        return later(argparse.Namespace(cmd=argv[0], rest=argv[1:]))
    args = parser().parse_args(argv)
    return args.func(args)
