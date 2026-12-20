"""Admission controller, SHADOW only (contract section 10, decision D9).

Every tick it reads magpie quotas and group members, derives per-provider 5 h headroom and the
weekly pace line, and writes what it WOULD decide to `decisions_shadow` (module='admit'). It
never enforces: no magpie config change, no process control. Magpie unreachable, or any error,
fails open (log, write an allow row, never block work). Records carry ids and numbers only: no
account names, prompts or repo text.

Record fields (contract section 10): `headroom_pct` is the lowest 5 h headroom among the group's
readable member providers (owner account where one is set) and is null when none is readable
(fail open, decision allow). Providers with no "5 hours" window (agy-cli, free tiers, balance
accounts) are unreadable and ignored; the reason says so.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import time
import tomllib
import urllib.request
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import db

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Sequence

log = logging.getLogger("factoryd.admit")

try:
    from zoneinfo import ZoneInfo

    CAIRO = ZoneInfo("Africa/Cairo")
except Exception:
    CAIRO = timezone(timedelta(hours=2))
    log.warning("no tz database: night window uses fixed UTC+2 and is wrong during Egypt DST")

# One table for the whole policy. Lines cite decision D9 (contract section 10) unless marked
# TUNABLE, which is our own assumption to be reviewed with the shadow-week evidence.
POLICY: dict[str, Any] = {
    "reserve_pct": 30,  # D9: keep 30% of each owner 5 h window
    "swarm_cap_pct": 50,  # D9: owner 5 h headroom below this caps the swarm...
    "swarm_cap": 3,  # D9: ...at 3 lanes
    "swarm_max": 6,  # AGENTS.md: at most six heavy lanes otherwise
    "pace_slack_pct": 5,  # TUNABLE (not D9): tolerated lead over the straight weekly line
    "night_start": (0, 30),  # D9: night drain 00:30-07:00 Africa/Cairo, draft PRs only
    "night_end": (7, 0),
    "burn_lookback_s": 3600,  # last-hour burn from our own earlier ticks
    "five_h": "5 hours",  # exact magpie window names; "7 days . Fable" is NOT the weekly line
    "weekly": "7 days",
    # D9: never Codex credits or paid overage: only subscription accounts are read; these kinds
    # and words are never counted as headroom.
    "kinds": ("subscription",),
    "blocked_words": ("credit", "overage", "balance"),
    "owner_provider": "claude",  # default owner account is chosen among this provider's
    "groups_ttl_s": 300,  # `magpie groups` is re-read at most this often
    # Ladder, highest first: (magpie group, tier, FALLBACK providers). The real members are read
    # from `magpie groups` each tick; this table only applies when that read fails or lacks a group.
    "ladder": (
        ("plan-first-opus", "T2", ("claude", "codex")),
        ("plan-first-med", "T1", ("claude", "codex")),
        ("plan-first-low", "T0", ("claude", "codex")),
    ),
}

WEEK_S = 7 * 24 * 3600
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_groups_cache: dict[str, Any] = {"at": 0.0, "value": None}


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


def parse_groups(text: str) -> dict[str, tuple[str, ...]]:
    """`magpie groups` text -> {group id: member providers}. Nested `group/...` members skipped."""
    out: dict[str, tuple[str, ...]] = {}
    for line in _ANSI.sub("", text).splitlines():
        cols = [c for c in re.split(r"\s{2,}", line.strip()) if c]
        ident = next((c for c in cols if re.fullmatch(r"group/[\w.-]+", c)), None)
        if ident is None or len(cols) < 4:
            continue
        members = next((c for c in cols[cols.index(ident) + 1 :] if "/" in c), "")
        providers: list[str] = []
        for member in members.split(" · "):
            match = re.match(r"([a-z0-9][\w-]*)/", member.strip())
            if match and match.group(1) != "group" and match.group(1) not in providers:
                providers.append(match.group(1))
        out[ident.removeprefix("group/")] = tuple(providers)
    return out


def load_groups(now: float | None = None) -> dict[str, tuple[str, ...]] | None:
    """Group members from the magpie CLI (no HTTP endpoint has them); cached, None on failure."""
    now = time.time() if now is None else now
    if _groups_cache["value"] is not None and now - _groups_cache["at"] < POLICY["groups_ttl_s"]:
        return _groups_cache["value"]
    binary = os.environ.get("LEMELY_MAGPIE_BIN") or shutil.which("magpie")
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "groups"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("magpie groups unavailable (%s): using fallback ladder", type(exc).__name__)
        return None
    groups = parse_groups(proc.stdout) if proc.returncode == 0 else {}
    if not groups:
        return None
    _groups_cache.update(at=now, value=groups)
    return groups


def config_path() -> Path:
    return Path(
        os.environ.get("LEMELY_FACTORY_CONFIG") or Path.home() / ".config/lemely/factory.toml"
    )


def owner_pins_from_config() -> list[str]:
    """`[admit] owner_accounts = ["claude/<id>", ...]` in factory.toml (pins, never emails)."""
    try:
        data = tomllib.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    pins = (data.get("admit") or {}).get("owner_accounts")
    return [p for p in pins if isinstance(p, str)] if isinstance(pins, list) else []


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


def owner_accounts(quotas: dict, pins: Sequence[str] | None = None) -> list[dict]:
    """The owner's accounts: configured pins, else the default owner.

    Default: the last-served owner-provider account (magpie's `last` flag; a proxy, it cannot
    tell factory traffic from the owner's), else the first account of that provider.
    """
    accounts = [a for a in quotas.get("data") or [] if _usable(a)]
    pins = owner_pins_from_config() if pins is None else list(pins)
    chosen = [a for a in accounts if a.get("pin") in pins]
    if chosen:
        return chosen
    if pins:
        log.warning("admit owner_accounts matched no account: using the default owner")
    same = [a for a in accounts if a.get("provider") == POLICY["owner_provider"]]
    last = [a for a in same if a.get("last")]
    return (last or same)[:1]


def provider_status(quotas: dict, owners: Sequence[dict], now: int) -> dict[str, dict]:
    """{provider: {headroom, pace_ok, owner}}.

    With owner accounts the reserve is judged on the owner window(s) only (lowest of them);
    other accounts never mask an owner breach. Providers without an owner account use their
    best account (factory capacity). Unreadable: headroom None.
    """
    owner_ids = {id(a) for a in owners}
    by_provider: dict[str, list[dict]] = {}
    for account in quotas.get("data") or []:
        if _usable(account) and isinstance(account.get("provider"), str):
            by_provider.setdefault(account["provider"], []).append(account)
    out: dict[str, dict] = {}
    for provider, accounts in by_provider.items():
        mine = [a for a in accounts if id(a) in owner_ids]
        pool = mine or accounts
        wins = [(a, _window(a, POLICY["five_h"])) for a in pool]
        readable = [(a, w) for a, w in wins if w and isinstance(w.get("remaining"), int | float)]
        if not readable:
            out[provider] = {"headroom": None, "pace_ok": True, "owner": bool(mine)}
            continue
        pick = min if mine else max
        low = pick(readable, key=lambda aw: aw[1]["remaining"])
        paces = [pace_ok(a, now) for a, _ in readable if (not mine) or id(a) in owner_ids]
        out[provider] = {
            "headroom": float(low[1]["remaining"]),
            "pace_ok": all(paces) if mine else pace_ok(low[0], now),
            "owner": bool(mine),
        }
    return out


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


def group_view(providers: Sequence[str], status: dict[str, dict]) -> dict:
    """Readable member providers of a group and how they stand against the reserve."""
    reserve = POLICY["reserve_pct"]
    readable = {p: status[p] for p in providers if status.get(p, {}).get("headroom") is not None}
    unreadable = [p for p in providers if p not in readable]
    safe = [p for p, s in readable.items() if s["headroom"] >= reserve]
    return {
        "readable": readable,
        "unreadable": unreadable,
        "headroom": min((s["headroom"] for s in readable.values()), default=None),
        "clean": bool(readable) and len(safe) == len(readable),  # no member can hit a breach
        "usable": bool(safe),  # at least one member route protects the owner reserve
        "paced": all(s["pace_ok"] for s in readable.values()),
        "breached": [p for p in readable if p not in safe],
    }


def decide(index: int, views: list[dict]) -> tuple[str, str, str]:
    """(decision, would_tier, reason) for ladder tier `index`. Degrade before stopping.

    A group is breached when ANY readable member provider is under the reserve (magpie may route
    there). Prefer a clean lower tier. If every lower tier still contains a breached provider,
    prefer pinning to safe providers at the current tier, then at a lower tier. Defer when no
    safe route remains.
    """
    ladder = POLICY["ladder"]
    view, tier = views[index], ladder[index][1]
    note = f"; unreadable (ignored): {','.join(view['unreadable'])}" if view["unreadable"] else ""
    if not view["readable"]:
        return "allow", tier, "no readable 5h window: allow (fail open)" + note
    reserve = POLICY["reserve_pct"]
    if not view["clean"]:
        why = f"{','.join(view['breached'])} under the {reserve}% reserve"
        below = range(index + 1, len(ladder))
        for j in below:
            if views[j]["clean"]:
                return "degrade", ladder[j][1], f"{why}: degrade{note}"
        if view["usable"]:
            return "degrade", tier, f"{why}: pin to safe providers{note}"
        for j in below:
            if views[j]["usable"]:
                return "degrade", ladder[j][1], f"{why}: degrade and pin to safe providers{note}"
        return "defer", tier, f"{why}, no safe route{note}"
    if not view["paced"]:
        for j in range(index + 1, len(ladder)):
            if views[j]["clean"] and views[j]["paced"] and views[j]["readable"]:
                return "degrade", ladder[j][1], f"over the weekly pace line: degrade{note}"
        return "allow", tier, f"over the weekly pace line, no lower tier: allow{note}"
    return "allow", tier, "within reserve and pace" + note


def evaluate(
    conn: sqlite3.Connection,
    quotas: dict | None,
    swarm_size: int,
    now: int,
    *,
    groups: dict[str, tuple[str, ...]] | None = None,
    owner_pins: Sequence[str] | None = None,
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
    members = [tuple((groups or {}).get(group) or fallback) for group, _, fallback in ladder]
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
    owners = owner_accounts(quotas, owner_pins)
    status = provider_status(quotas, owners, now)
    views = [group_view(providers, status) for providers in members]
    owner_heads = [
        w["remaining"]
        for a in owners
        if (w := _window(a, POLICY["five_h"])) and isinstance(w.get("remaining"), int | float)
    ]
    owner_low = min(owner_heads) if owner_heads else None
    capped = owner_low is not None and owner_low < POLICY["swarm_cap_pct"]
    swarm_cap = POLICY["swarm_cap"] if capped else POLICY["swarm_max"]
    records = []
    for index, (group, _, _) in enumerate(ladder):
        decision, tier, reason = decide(index, views)
        headroom = views[index]["headroom"]
        burn = burn_per_hour(conn, group, headroom, now) if headroom is not None else 0.0
        records.append(
            {
                **base,
                "group": group,
                "headroom_pct": headroom,
                "burn_pct_per_h": burn,
                "weekly_pace_ok": views[index]["paced"],
                "swarm_cap": swarm_cap,
                "decision": decision,
                "subject": f"tick:{group}",
                "would_tier": tier,
                "reason": reason + suffix,
            }
        )
    if capped and swarm_size > swarm_cap:
        records.append(
            {
                **records[0],
                "group": "swarm",
                "headroom_pct": owner_low,
                "decision": "cap_swarm",
                "subject": "swarm",
                "reason": f"owner 5h headroom below {POLICY['swarm_cap_pct']}%: "
                f"cap swarm at {swarm_cap}" + suffix,
            }
        )
    return records


def error_record(now: int, error: str) -> dict:
    """The fail-open row written when a tick breaks, so the shadow log never has silent gaps."""
    return {
        "v": 1,
        "ts": iso(now),
        "group": "admit",
        "window": "5h",
        "headroom_pct": None,
        "burn_pct_per_h": 0.0,
        "reserve_pct": POLICY["reserve_pct"],
        "weekly_pace_ok": True,
        "night_drain": in_night_drain(now),
        "swarm_size": 0,
        "swarm_cap": POLICY["swarm_max"],
        "decision": "allow",
        "subject": "tick:error",
        "would_tier": POLICY["ladder"][0][1],
        "reason": f"admit error ({error}): fail open",
    }


def live_sessions(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM sessions WHERE state='live'").fetchone()[0]


def tick(
    conn: sqlite3.Connection,
    *,
    now: int | None = None,
    fetch: Callable[[str], dict | None] = fetch_json,
    groups: Callable[[], dict[str, tuple[str, ...]] | None] = load_groups,
    owner_pins: Sequence[str] | None = None,
) -> list[dict]:
    """One shadow pass: read quotas, write one decisions_shadow row per record. Never raises.

    Any error writes a single fail-open error row instead, so go/no-go evidence shows the gap.
    """
    now = int(time.time()) if now is None else now
    try:
        records = evaluate(
            conn,
            fetch("/v1/magpie/quotas"),
            live_sessions(conn),
            now,
            groups=groups(),
            owner_pins=owner_pins,
        )
    except Exception as exc:
        log.exception("admit tick failed: failing open")
        records = [error_record(now, type(exc).__name__)]
    try:
        for rec in records:
            conn.execute(
                "INSERT INTO decisions_shadow (ts, module, record) VALUES (?, 'admit', ?)",
                (now, json.dumps(rec, sort_keys=True)),
            )
    except Exception:
        log.exception("admit could not write shadow rows")
        return []
    return records


def calibrate(quotas: dict, usage: dict, window: str | None = None) -> list[dict]:
    """P1.8: magpie quota `holds` vs the usage ledger, per account, for one window.

    The usage ledger only sees magpie-routed traffic while `holds` covers the whole window, so
    holds.cost / usage cost is NOT a calibration and is no go/no-go input; dollars are not
    comparable. Window % stays the budget unit. `routed_share` (holds.routed.cost / holds.cost)
    is the factory-vs-owner split: how much of the window burn went through magpie (the
    factory) rather than direct owner use. `usage_cost` is kept for reference only.
    """
    window = window or POLICY["weekly"]
    ledger = {p.get("id"): p.get("cost") for p in usage.get("providers") or []}
    out = []
    for account in quotas.get("data") or []:
        win = _window(account, window)
        holds = (win or {}).get("holds")
        if not holds or not isinstance(holds.get("cost"), int | float):
            continue
        routed = (holds.get("routed") or {}).get("cost")
        cost = ledger.get(account.get("provider"))
        out.append(
            {
                "provider": account.get("provider"),
                "window": window,
                "holds_cost": round(holds["cost"], 2),
                "routed_share": round(routed / holds["cost"], 2)
                if isinstance(routed, int | float) and holds["cost"]
                else None,
                "usd_per_window_pct": round(holds["cost"] / holds["used"], 2)
                if holds.get("used")
                else None,
                "usage_cost_reference_only": None if cost is None else round(cost, 2),
                "note": "routed_share = factory share of window burn; ratio to usage is not a gate",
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
    cal = sub.add_parser("calibrate", help="routed share of window burn (holds vs usage)")
    cal.add_argument("--period", default="7d", help="usage period matching the window")
    cal.add_argument("--window", default=None)
    opts = top.parse_args(list(getattr(args, "rest", None) or []))
    if opts.mode == "calibrate":
        quotas = fetch_json("/v1/magpie/quotas")
        usage = fetch_json(f"/v1/magpie/usage?period={opts.period}")
        if quotas is None or usage is None:
            print("calibrate: magpie unreachable")
            return 0
        print(json.dumps(calibrate(quotas, usage, opts.window), indent=2))
        return 0
    with closing(db.connect()) as conn:
        while True:
            records = tick(conn)
            print(f"admit: {len(records)} shadow record(s)", flush=True)
            if not opts.loop:
                return 0
            time.sleep(60)
