"""Admission controller, SHADOW only (contract section 10, decision D9).

Every tick it reads magpie quotas, derives per-group 5 h headroom and the weekly pace line, and
writes what it WOULD decide to `decisions_shadow` (module='admit'). It never enforces: no magpie
config change, no process control. Magpie unreachable fails open (log, allow, never block work).
Records carry ids and numbers only: no account names, prompts or repo text.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
import urllib.request
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from . import db

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Sequence

try:
    from zoneinfo import ZoneInfo

    CAIRO = ZoneInfo("Africa/Cairo")
except Exception:
    CAIRO = timezone(timedelta(hours=2))

log = logging.getLogger("factoryd.admit")

# One table for the whole policy. Each line cites decision D9 (contract section 10).
POLICY: dict[str, Any] = {
    "reserve_pct": 30,  # D9: keep 30% of every 5 h window for the owner
    "swarm_cap_pct": 50,  # D9: 5 h headroom below this caps the swarm...
    "swarm_cap": 3,  # D9: ...at 3 lanes
    "swarm_max": 6,  # AGENTS.md: at most six heavy lanes otherwise
    "pace_slack_pct": 5,  # D9 weekly pace line: tolerated lead over the straight line
    "night_start": (0, 30),  # D9: night drain 00:30-07:00 Africa/Cairo, draft PRs only
    "night_end": (7, 0),
    "burn_lookback_s": 3600,  # last-hour burn from our own earlier ticks
    "five_h": "5 hours",  # exact magpie window names; "7 days . Fable" is NOT the weekly line
    "weekly": "7 days",
    # D9: never Codex credits or paid overage: only subscription accounts are read; these kinds
    # and words are never counted as headroom.
    "kinds": ("subscription",),
    "blocked_words": ("credit", "overage", "balance"),
    # Ladder, highest first: (magpie group, tier, providers whose accounts back it).
    # ASSUMPTION: provider membership mirrors the live magpie groups; edit here if they change.
    "ladder": (
        ("plan-first-opus", "T2", ("claude",)),
        ("plan-first-med", "T1", ("codex", "claude")),
        ("plan-first-low", "T0", ("codex",)),
    ),
}

WEEK_S = 7 * 24 * 3600


def magpie_url() -> str:
    return os.environ.get("LEMELY_MAGPIE_URL", "http://127.0.0.1:3425").rstrip("/")


def fetch_json(path: str, timeout: float = 3.0) -> dict | None:
    """GET a magpie endpoint; None on any failure (callers fail open). Never logs the body."""
    try:
        with urllib.request.urlopen(magpie_url() + path, timeout=timeout) as resp:  # noqa: S310
            body = json.load(resp)
    except (OSError, ValueError) as exc:
        log.warning("magpie unreachable (%s): failing open", type(exc).__name__)
        return None
    return body if isinstance(body, dict) else None


def iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def in_night_drain(now: int) -> bool:
    """True 00:30-07:00 Africa/Cairo local time (zoneinfo handles Egypt's DST)."""
    local = datetime.fromtimestamp(now, CAIRO)
    minutes = local.hour * 60 + local.minute
    start = POLICY["night_start"][0] * 60 + POLICY["night_start"][1]
    end = POLICY["night_end"][0] * 60 + POLICY["night_end"][1]
    return start <= minutes < end


def _window(account: dict, name: str) -> dict | None:
    for win in account.get("windows") or []:
        if win.get("name") == name and "notReadSince" not in win:  # stale reads are not data
            return win
    return None


def _usable(account: dict) -> bool:
    if account.get("kind") not in POLICY["kinds"]:
        return False
    text = f"{account.get('kind', '')} {account.get('plan', '')}".lower()
    return not any(word in text for word in POLICY["blocked_words"])


def group_status(quotas: dict, providers: Sequence[str], now: int) -> dict:
    """Best 5 h headroom among the group's accounts (failover reaches any), plus the pace line.

    Returns {headroom_pct, weekly_pace_ok}; headroom is None when nothing readable.
    """
    best: tuple[float, dict] | None = None
    for account in quotas.get("data") or []:
        if account.get("provider") not in providers or not _usable(account):
            continue
        win = _window(account, POLICY["five_h"])
        if win is None or not isinstance(win.get("remaining"), int | float):
            continue
        if best is None or win["remaining"] > best[0]:
            best = (float(win["remaining"]), account)
    if best is None:
        return {"headroom_pct": None, "weekly_pace_ok": True}
    return {"headroom_pct": best[0], "weekly_pace_ok": pace_ok(best[1], now)}


def pace_ok(account: dict, now: int) -> bool:
    """Weekly used% must not lead the straight line through the week by more than the slack."""
    win = _window(account, POLICY["weekly"])
    if win is None or "resetsAt" not in win or not isinstance(win.get("used"), int | float):
        return True  # unknown: fail open
    try:
        resets = datetime.fromisoformat(win["resetsAt"]).timestamp()
    except ValueError:
        return True
    elapsed = min(max(1 - (resets - now) / WEEK_S, 0.0), 1.0) * 100
    return win["used"] <= elapsed + POLICY["pace_slack_pct"]


def burn_per_hour(conn: sqlite3.Connection, group: str, headroom: float, now: int) -> float:
    """Headroom points lost per hour over our own last-hour ticks; resets restart the baseline."""
    rows = conn.execute(
        "SELECT ts, record FROM decisions_shadow WHERE module='admit' AND ts>=? ORDER BY ts, id",
        (now - POLICY["burn_lookback_s"],),
    ).fetchall()
    samples: list[tuple[int, float]] = []
    for row in rows:
        rec = json.loads(row["record"])
        if rec.get("group") != group or not str(rec.get("subject", "")).startswith("tick:"):
            continue
        if not isinstance(rec.get("headroom_pct"), int | float):
            continue
        if samples and rec["headroom_pct"] > samples[-1][1] + 0.05:
            samples.clear()  # the window reset: older samples are another window
        samples.append((row["ts"], float(rec["headroom_pct"])))
    if samples and headroom > samples[-1][1] + 0.05:
        samples.clear()
    if not samples or now - samples[0][0] < 120:
        return 0.0
    return round(max(samples[0][1] - headroom, 0.0) / (now - samples[0][0]) * 3600, 1)


def _lower_available(index: int, headrooms: list[float | None]) -> int | None:
    """Index of the first tier below `index` still above the reserve (unreadable counts as ok)."""
    for below in range(index + 1, len(headrooms)):
        if headrooms[below] is None or headrooms[below] >= POLICY["reserve_pct"]:
            return below
    return None


def decide(index: int, headrooms: list[float | None], pace: bool) -> tuple[str, str, str]:
    """(decision, would_tier, reason) for ladder tier `index`. Degrade before stopping."""
    ladder = POLICY["ladder"]
    tier = ladder[index][1]
    headroom = headrooms[index]
    if headroom is None:
        return "allow", tier, "no readable 5h window: allow (fail open)"
    reserve = POLICY["reserve_pct"]
    if headroom < reserve:
        lower = _lower_available(index, headrooms)
        if lower is None:
            return "defer", tier, f"headroom {headroom:g}% below the {reserve}% owner reserve"
        return "degrade", ladder[lower][1], f"reserve breach ({headroom:g}% < {reserve}%): degrade"
    if not pace:
        lower = _lower_available(index, headrooms)
        if lower is not None:
            return "degrade", ladder[lower][1], "over the weekly pace line: degrade"
        return "allow", tier, "over the weekly pace line, lowest tier left: allow"
    return "allow", tier, "within reserve and pace"


def evaluate(
    conn: sqlite3.Connection, quotas: dict | None, swarm_size: int, now: int
) -> list[dict]:
    """The section 10 records for one tick: one per group, plus cap_swarm when it applies."""
    ladder = POLICY["ladder"]
    night = in_night_drain(now)
    suffix = "; night drain: draft PRs only" if night else ""
    base = {
        "v": 1,
        "ts": iso(now),
        "window": "5h",
        "reserve_pct": POLICY["reserve_pct"],
        "night_drain": night,
        "swarm_size": swarm_size,
    }
    if quotas is None:  # magpie unreachable: fail open
        return [
            {
                **base,
                "group": group,
                "headroom_pct": None,
                "burn_pct_per_h": 0.0,
                "weekly_pace_ok": True,
                "swarm_cap": POLICY["swarm_max"],
                "decision": "allow",
                "subject": f"tick:{group}",
                "would_tier": tier,
                "reason": "magpie unreachable: fail open" + suffix,
            }
            for group, tier, _ in ladder
        ]
    status = [group_status(quotas, providers, now) for _, _, providers in ladder]
    headrooms = [s["headroom_pct"] for s in status]
    known = [h for h in headrooms if h is not None]
    low = min(known) if known else None
    capped = low is not None and low < POLICY["swarm_cap_pct"]
    swarm_cap = POLICY["swarm_cap"] if capped else POLICY["swarm_max"]
    records = []
    for index, (group, _, _) in enumerate(ladder):
        decision, tier, reason = decide(index, headrooms, status[index]["weekly_pace_ok"])
        headroom = headrooms[index]
        burn = burn_per_hour(conn, group, headroom, now) if headroom is not None else 0.0
        records.append(
            {
                **base,
                "group": group,
                "headroom_pct": headroom,
                "burn_pct_per_h": burn,
                "weekly_pace_ok": status[index]["weekly_pace_ok"],
                "swarm_cap": swarm_cap,
                "decision": decision,
                "subject": f"tick:{group}",
                "would_tier": tier,
                "reason": reason + suffix,
            }
        )
    if capped and swarm_size > swarm_cap:
        limit = headrooms.index(low)
        records.append(
            {
                **records[limit],
                "decision": "cap_swarm",
                "subject": "swarm",
                "would_tier": ladder[limit][1],
                "reason": f"headroom below {POLICY['swarm_cap_pct']}%: cap swarm at {swarm_cap}"
                + suffix,
            }
        )
    return records


def live_sessions(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM sessions WHERE state='live'").fetchone()[0]


def tick(
    conn: sqlite3.Connection,
    *,
    now: int | None = None,
    fetch: Callable[[str], dict | None] = fetch_json,
) -> list[dict]:
    """One shadow pass: read quotas, write one decisions_shadow row per record. Never raises."""
    now = int(time.time()) if now is None else now
    try:
        records = evaluate(conn, fetch("/v1/magpie/quotas"), live_sessions(conn), now)
        for rec in records:
            conn.execute(
                "INSERT INTO decisions_shadow (ts, module, record) VALUES (?, 'admit', ?)",
                (now, json.dumps(rec, sort_keys=True)),
            )
    except Exception:
        log.exception("admit tick failed: failing open")
        return []
    return records


def calibrate(quotas: dict, usage: dict, window: str | None = None) -> list[dict]:
    """P1.8: magpie quota `holds.cost` vs the usage ledger, per provider, for one window.

    `usage` is GET /v1/magpie/usage for the matching period (7d for the weekly window). The
    ratio is holds.cost / usage cost; a ratio far from 1 means window % cannot yet be read as
    dollars, so the window % stays the budget unit. Also reports routed share and $ per 1%.
    """
    window = window or POLICY["weekly"]
    ledger = {p.get("id"): p.get("cost") for p in usage.get("providers") or []}
    out = []
    for account in quotas.get("data") or []:
        win = _window(account, window)
        holds = (win or {}).get("holds")
        if not holds or not isinstance(holds.get("cost"), int | float):
            continue
        provider = account.get("provider")
        cost = ledger.get(provider)
        routed = (holds.get("routed") or {}).get("cost")
        out.append(
            {
                "provider": provider,
                "window": window,
                "holds_cost": round(holds["cost"], 2),
                "holds_since": holds.get("since"),
                "usage_since": usage.get("since"),
                "usage_cost": None if cost is None else round(cost, 2),
                "ratio_holds_to_usage": round(holds["cost"] / cost, 2) if cost else None,
                "routed_share": round(routed / holds["cost"], 2)
                if isinstance(routed, int | float) and holds["cost"]
                else None,
                "usd_per_window_pct": round(holds["cost"] / holds["used"], 2)
                if holds.get("used")
                else None,
            }
        )
    return out


def main(args: argparse.Namespace) -> int:
    """`factoryd admit [--shadow] [--loop]` or `calibrate`: shadow only."""
    top = argparse.ArgumentParser(prog="factoryd admit")
    sub = top.add_subparsers(dest="mode")
    run = sub.add_parser("run", help="one shadow tick (default)")
    for p in (top, run):
        p.add_argument("--shadow", action="store_true", help="the only mode; accepted for clarity")
        p.add_argument("--loop", action="store_true", help="repeat every 60 s")
    cal = sub.add_parser("calibrate", help="holds.cost vs usage ledger over one window")
    cal.add_argument("--period", default="7d", help="usage period matching the window")
    cal.add_argument("--window", default=None)
    opts = top.parse_args(list(getattr(args, "rest", None) or []))
    if opts.mode == "calibrate":
        quotas, usage = (
            fetch_json("/v1/magpie/quotas"),
            fetch_json(f"/v1/magpie/usage?period={opts.period}"),
        )
        if quotas is None or usage is None:
            print("calibrate: magpie unreachable")
            return 0
        print(json.dumps(calibrate(quotas, usage, opts.window), indent=2))
        return 0
    conn = db.connect()
    while True:
        records = tick(conn)
        print(f"admit: {len(records)} shadow record(s)", flush=True)
        if not opts.loop:
            return 0
        time.sleep(60)
