"""`factoryd status`: build status.json, status.md and status.html (factory contract section 7).

Every source is read defensively and read-only: a missing or broken source leaves its part of the
model empty, never an exception. No LLM, no network except the local magpie quota endpoint and
`gh`. Only ids, counts, lane titles and fixed phrases reach the output: no transcript, prompt or
account text (the agy summaries `title`/`preview` columns are never selected).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

STATE_HOME = Path("~/.local/state/lemely/factory").expanduser()
STALL_SECONDS = 15 * 60
TEMPLATES = Path(__file__).resolve().parent / "templates"
MAGPIE_QUOTAS = "http://127.0.0.1:3425/v1/magpie/quotas"
GUARDRAIL = re.compile(
    r"^(\.github/|AGENTS\.md|CLAUDE\.md|scripts/check\.sh|\.claude/settings|\.codex/|\.agents/hooks\.json|\.opencode/|scripts/agent/hooks/)"
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
CAUSE_WORDS = {
    "quota": "a quota limit",
    "overload": "an overload",
    "crash": "a crash",
    "restart": "a restart",
}
EVENT_WORDS = {
    "stop_error": "Stopped on an error",
    "stop_failure": "Stopped on an error",
    "model_failed": "A model request failed",
    "session_error": "Hit a session error",
    "quota_notice": "Hit a quota limit",
    "user_cancel": "You stopped it",
    "interrupt": "You stopped it",
    "stop_noprogress": "Stopped making progress",
    "noprogress": "Stopped making progress",
    "idle_after_error": "Went idle after an error",
}


def clean(text: object, limit: int = 80) -> str:
    """Plain words only: no emails, no control characters, capped."""
    out = re.sub(
        r"\s+", " ", EMAIL.sub("", re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")))
    ).strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def iso(epoch: float | int | None) -> str | None:
    return None if not epoch else datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value: object) -> int:
    """UTC/offset ISO-8601 (nanoseconds tolerated) to epoch seconds; 0 when unparseable."""
    text = re.sub(r"(\.\d{6})\d+", r"\1", str(value or "")).replace("Z", "+00:00")
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return 0


def ref(agent: str, session_id: str) -> str:
    return f"{agent}:{session_id[:8]}"


# --- sources -------------------------------------------------------------------------------


@dataclass
class Sources:
    repo: Path
    db: Path | None = None
    agy_db: Path | None = None
    gh_prs: Callable[[], list[dict[str, Any]]] = lambda: []
    quotas: Callable[[], list[dict[str, Any]]] = lambda: []
    now: int = 0


def main_repo(start: Path) -> Path:
    try:
        common = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=start,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
        return Path(common).parent
    except (OSError, subprocess.SubprocessError):
        return start


def run_gh() -> list[dict[str, Any]]:
    fields = "number,headRefName,isDraft,state,statusCheckRollup,url,mergedAt,updatedAt,files"
    try:
        out = subprocess.check_output(
            ["gh", "pr", "list", "--state", "all", "--limit", "40", "--json", fields],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        return json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def run_quotas() -> list[dict[str, Any]]:
    try:
        with urllib.request.urlopen(MAGPIE_QUOTAS, timeout=3) as resp:  # noqa: S310
            return json.load(resp).get("data", [])
    except (OSError, ValueError, AttributeError):
        return []


def default_sources(repo: Path) -> Sources:
    home = Path.home()
    db = STATE_HOME / "factory.db"
    agy = home / ".gemini/antigravity/conversation_summaries.db"
    return Sources(
        repo=repo,
        db=db if db.exists() else None,
        agy_db=agy if agy.exists() else None,
        gh_prs=run_gh,
        quotas=run_quotas,
        now=int(time.time()),
    )


def query(path: Path | None, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    if path is None or not path.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []


# --- STATE.md --------------------------------------------------------------------------------


def cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_state(text: str, initiative: str) -> dict[str, Any]:
    """Pull the lane table, phase and 'Next step' out of a free-form STATE.md; never raises."""
    title = re.search(r"^#\s*Initiative state:\s*(.+?)(?:\s*\(|$)", text, re.M)
    phase = re.search(r"Phase:\s*([^|(\n]+)", text)
    nxt = re.search(
        r"^#+\s*Next step[s]?\s*\n+\s*(?:[-*\d.\s]*)(.+)", text, re.M | re.I
    ) or re.search(r"^\**Next step\**:\s*(.+)", text, re.M | re.I)
    lanes: list[dict[str, Any]] = []
    head: list[str] | None = None
    for line in text.splitlines():
        if not line.startswith("|"):
            head = None if lanes else head
            continue
        row = cells(line)
        low = [c.lower() for c in row]
        if low and low[0] == "lane":
            head = low
        elif head and not set(line) <= set("|-: ") and len(row) >= len(head):
            lanes.append(dict(zip(head, row, strict=False)))
    return {
        "id": initiative,
        "name": clean(title.group(1)) if title else "",
        "phase": clean(phase.group(1)) if phase else "",
        "next": clean(nxt.group(1)) if nxt else "",
        "rows": lanes,
    }


def lane_from_row(row: Mapping[str, str]) -> dict[str, Any]:
    name = row.get("lane", "")
    m = re.match(r"(P\d+)\.(\d+)\s*(.*)", name)
    pr = re.search(r"#(\d+)", row.get("pr", ""))
    owner = (row.get("owner", "") + " " + row.get("last progress", "")).lower()
    merged = "merged" in row.get("pr", "").lower()
    if merged or "done" in owner.split(" ")[-3:]:
        column = "done"
    elif pr:
        column = "review"
    elif re.search(r"started|subagent|running|lead", owner):
        column = "working"
    else:
        column = "queued"
    branch = row.get("branch", "")
    return {
        "id": f"{m.group(1)}.{m.group(2)}"
        if m
        else re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32],
        "title": clean(re.sub(r"\s*\(.*?\)\s*$", "", m.group(3) if m else name), 60),
        "column": column,
        "branch": "" if branch in ("—", "-") else branch,
        "pr": int(pr.group(1)) if pr else None,
        "ci": "none",
        "agent_ref": None,
        "phase": m.group(1) if m else "P?",
        "worktree": Path(row.get("worktree", "").replace("—", "")).name,
    }


IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


def bound_initiative(repo: Path, agent: str, session_id: str) -> str | None:
    """Read-only lookup of `recovery bind` files; agy subagents follow their parent chain."""
    base = repo / ".superpowers/sdd/.bindings"
    for _ in range(4):
        for path in (base / agent / session_id, base / ".agy-children" / session_id):
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                value = path.read_text(encoding="utf-8")[:129].strip()
            except OSError:
                continue
            if IDENT.fullmatch(value):
                if path.parent.name != ".agy-children":
                    return value
                session_id = value
                break
        else:
            return None
    return None


def read_states(repo: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted((repo / ".superpowers/sdd").glob("*/STATE.md")):
        try:
            if time.time() - path.stat().st_mtime > 14 * 86400:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")[:60_000]
        except OSError:
            continue
        out.append(parse_state(text, path.parent.name))
    return out


# --- gh, quotas, risk ------------------------------------------------------------------------


def pr_ci(rollup: list[dict[str, Any]] | None) -> str:
    if not rollup:
        return "none"
    results = [
        (c.get("conclusion") or c.get("state") or c.get("status") or "").upper() for c in rollup
    ]
    if any(r in ("FAILURE", "ERROR", "TIMED_OUT", "STARTUP_FAILURE") for r in results):
        return "red"
    if any(r in ("", "QUEUED", "IN_PROGRESS", "PENDING", "EXPECTED", "WAITING") for r in results):
        return "running"
    return "green"


def pr_risk(files: list[dict[str, Any]] | None) -> str:
    paths = [f.get("path", "") for f in files or []]
    if any(GUARDRAIL.match(p) for p in paths):
        return "R3"
    if any(p.startswith(("lemely/", "web/", "supabase/")) for p in paths):
        return "R2"
    return (
        "R0" if paths and all(p.endswith(".md") or p.startswith("docs/") for p in paths) else "R1"
    )


def shape_prs(raw: list[dict[str, Any]], lane_by_branch: Mapping[str, str]) -> list[dict[str, Any]]:
    out = []
    for p in raw:
        state = "merged" if p.get("mergedAt") else "draft" if p.get("isDraft") else "open"
        if p.get("state") == "CLOSED" and not p.get("mergedAt"):
            continue
        out.append(
            {
                "number": p["number"],
                "lane": lane_by_branch.get(p.get("headRefName", "")),
                "state": state,
                "ci": "none" if state == "merged" else pr_ci(p.get("statusCheckRollup")),
                "risk": pr_risk(p.get("files")),
                "url": p.get("url"),
                "_merged_at": p.get("mergedAt"),
            }
        )
    return out


def shape_quota(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per provider: groups only, never account names."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for acct in raw:
        wins = [
            w for w in acct.get("windows") or [] if isinstance(w.get("remaining"), (int, float))
        ]
        if wins:
            groups.setdefault(str(acct.get("provider", "")), []).append(
                min(wins, key=lambda w: w["remaining"])
            )
    out = []
    for name, tight in sorted(groups.items()):
        left = max(w["remaining"] for w in tight)
        resets = sorted(parse_ts(w.get("resetsAt")) for w in tight if w.get("resetsAt"))
        out.append(
            {
                "group": name,
                "resting": left <= 0,
                "resets_at": iso(resets[0]) if resets else None,
                "left_pct": int(left),
            }
        )
    return out


# --- model -----------------------------------------------------------------------------------


def db_agents(
    src: Sources, lane_by_worktree: Mapping[str, str]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    now = src.now
    agents: list[dict[str, Any]] = []
    for r in query(
        src.db, "SELECT * FROM sessions WHERE state != 'done' OR updated_at > ?", (now - 86400,)
    ):
        state, active = r["state"], max(r["last_progress_at"] or 0, r["updated_at"] or 0)
        stalled = state in ("live", "resuming") and now - active > STALL_SECONDS
        cause = CAUSE_WORDS.get(r["last_cause"] or "", "an error")
        text = {
            "live": "Working",
            "resuming": f"Resuming after {cause}",
            "stopped": f"Stopped after {cause}",
            "blocked": "Blocked after repeated resumes",
            "user_stopped": "Stopped by you",
            "done": "Finished",
        }.get(state, "Working")
        agents.append(
            {
                "ref": ref(r["agent"], r["session_id"]),
                "agent": r["agent"],
                "session_id": r["session_id"],
                "initiative": r["initiative"],
                "lane": lane_by_worktree.get(Path(r["cwd"] or "").name),
                "state": state,
                "now": text,
                "tool": None,
                "since": iso(active),
                "next": None,
                "light": "fail"
                if state == "blocked"
                else "warn"
                if stalled or state == "stopped"
                else "ok",
                "_cause": r["last_cause"],
            }
        )
    return agents, {}


def agy_agents(
    src: Sources, known: set[str], lane_by_worktree: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Antigravity conversations from its own summaries db: ids and run state only."""
    rows = query(
        src.agy_db,
        "SELECT conversation_id, status, killed, not_fully_idle, "
        "last_modified_time, workspace_uris "
        "FROM conversation_summaries WHERE killed = 0 ORDER BY last_modified_time DESC LIMIT 60",
    )
    out = []
    for r in rows:
        last = parse_ts(r["last_modified_time"])
        if r["conversation_id"] in known or src.now - last > 12 * 3600:
            continue
        running = r["status"].endswith("RUNNING")
        if not (running or r["not_fully_idle"]):
            continue
        cwd = re.search(r'file://([^"]+)', r["workspace_uris"] or "")
        stalled = running and src.now - last > STALL_SECONDS
        out.append(
            {
                "ref": ref("agy", r["conversation_id"]),
                "agent": "agy",
                "session_id": r["conversation_id"],
                "initiative": None,
                "lane": lane_by_worktree.get(Path(cwd.group(1)).name) if cwd else None,
                "state": "live",
                "now": "No recent activity"
                if stalled
                else "Working"
                if running
                else "Idle, waiting for input",
                "tool": None,
                "since": iso(last),
                "next": None,
                "light": "warn" if stalled else "ok",
            }
        )
    return out


def build_model(src: Sources) -> dict[str, Any]:
    now = src.now
    states = read_states(src.repo)
    lane_by_worktree: dict[str, str] = {}
    lane_by_branch: dict[str, str] = {}
    inits: list[dict[str, Any]] = []
    for st in states:
        phases: dict[str, dict[str, Any]] = {}
        taken: set[str] = set()
        for row in st["rows"]:
            lane = lane_from_row(row)
            while lane["id"] in taken:
                lane["id"] += "-2"
            taken.add(lane["id"])
            if lane["worktree"]:
                lane_by_worktree[lane["worktree"]] = lane["id"]
            if lane["branch"]:
                lane_by_branch[lane["branch"]] = lane["id"]
            ph = phases.setdefault(
                lane["phase"],
                {
                    "id": lane["phase"],
                    "title": "Lanes" if lane["phase"] == "P?" else f"Phase {lane['phase'][1:]}",
                    "lanes": [],
                },
            )
            ph["lanes"].append({k: v for k, v in lane.items() if k not in ("phase", "worktree")})
        inits.append(
            {
                "id": st["id"],
                "name": st["name"],
                "state": st,
                "phases": sorted(phases.values(), key=lambda p: p["id"]),
            }
        )

    prs = shape_prs(src.gh_prs(), lane_by_branch)
    pr_by_num = {p["number"]: p for p in prs}
    agents, _ = db_agents(src, lane_by_worktree)
    agents += agy_agents(src, {a["session_id"] for a in agents}, lane_by_worktree)
    for a in agents:
        a["initiative"] = a["initiative"] or bound_initiative(src.repo, a["agent"], a["session_id"])
    lane_agent = {a["lane"]: a["ref"] for a in agents if a["lane"]}

    waiting: list[dict[str, Any]] = []
    for init in inits:
        for ph in init["phases"]:
            for lane in ph["lanes"]:
                p = pr_by_num.get(lane["pr"]) if lane["pr"] else None
                if p:
                    lane["ci"] = p["ci"]
                    if p["state"] == "merged":
                        lane["column"] = "done"
                    elif lane["column"] in ("queued", "working"):
                        lane["column"] = "review"
                    if p["state"] != "merged" and p["risk"] == "R3" and p["ci"] == "green":
                        lane["column"] = "waiting"
                        waiting.append(
                            {
                                "id": f"w-merge-{p['number']}",
                                "kind": "merge",
                                "title": f"Merge PR #{p['number']} (R3)",
                                "options": ["A", "B", "C"],
                                "recommended": "A",
                                "link": p.get("url"),
                                "initiative": init["id"],
                                "lane": lane["id"],
                            }
                        )
                lane["agent_ref"] = lane_agent.get(lane["id"])
    for a in agents:
        if a["state"] == "blocked" or a.get("_cause") == "needs_human":
            waiting.append(
                {
                    "id": f"w-{a['ref']}",
                    "kind": "auth" if a.get("_cause") == "needs_human" else "decision",
                    "title": f"{a['agent']} session {a['session_id'][:8]} needs you",
                    "options": [],
                    "recommended": None,
                    "link": None,
                }
            )

    for init in inits:
        lanes = [lane for ph in init["phases"] for lane in ph["lanes"]]
        done = sum(lane["column"] == "done" for lane in lanes)
        cur = next(
            (p for p in init["phases"] if any(lane["column"] != "done" for lane in p["lanes"])),
            (init["phases"] or [{}])[-1],
        )
        for ph in init["phases"]:
            ph["exit_criteria_total"] = len(ph["lanes"])
            ph["exit_criteria_met"] = sum(lane["column"] == "done" for lane in ph["lanes"])
        count = f"{done} of {len(lanes)} lanes merged"
        titled = len(init["phases"]) > 1 or cur.get("id") != "P?"
        init["headline"] = clean(f"{cur['title']}: {count}" if titled and cur else count)
        if init["state"]["next"]:
            for a in agents:
                if a["initiative"] == init["id"] and not a["lane"] and not a["next"]:
                    a["next"] = init["state"]["next"]
        init["name"] = init["name"] or re.sub(r"^\d{4}-\d{2}-\d{2}-", "", init["id"]).replace(
            "-", " "
        )
        del init["state"]

    breakers = query(
        src.db,
        "SELECT COUNT(*) AS n FROM breaker "
        "WHERE tripped_at IS NOT NULL AND COALESCE(reset_at, 0) < tripped_at",
    )
    resumes = query(src.db, "SELECT result FROM resumes WHERE started_at > ?", (now - 86400,))
    tick = query(src.db, "SELECT MAX(ts) AS t FROM decisions_shadow")
    events = query(
        src.db, "SELECT agent, session_id, kind, ts FROM events ORDER BY ts DESC LIMIT 20"
    )
    feed = [
        {
            "ts": iso(r["ts"]),
            "agent_ref": ref(r["agent"], r["session_id"]),
            "text": EVENT_WORDS.get(r["kind"].split(".")[-1], "Something happened"),
            "kind": "stall"
            if "error" in r["kind"] or "noprogress" in r["kind"]
            else "stop"
            if "cancel" in r["kind"] or "interrupt" in r["kind"]
            else "retry",
        }
        for r in events
    ]
    feed += [
        {
            "ts": p["_merged_at"],
            "agent_ref": None,
            "text": f"Merged #{p['number']} into develop",
            "kind": "merge",
            "lane": p["lane"],
            "by": "GitHub",
        }
        for p in prs
        if p["state"] == "merged" and p.get("_merged_at")
    ]
    feed = sorted(feed, key=lambda e: e["ts"] or "", reverse=True)[:30]
    for p in prs:
        p.pop("_merged_at", None)

    stalled = sum(
        a["light"] != "ok" and a["state"] in ("live", "resuming", "stopped", "blocked")
        for a in agents
    )
    working = {
        a["initiative"] for a in agents if a["state"] in ("live", "resuming") and a["initiative"]
    }
    plural = "" if len(working) == 1 else "s"
    headline = f"{len(working)} initiative{plural} working, {len(waiting)} waiting on you"
    for a in agents:
        a.pop("_cause", None)
    return {
        "v": 1,
        "generated_at": iso(now),
        "headline": headline,
        "initiatives": inits,
        "agents": agents,
        "waiting_on_you": waiting,
        "feed": feed,
        "health": {
            "stalled_lanes": stalled,
            "breakers_tripped": breakers[0]["n"] if breakers else 0,
            "resumes_24h": sum(r["result"] != "dry_run" for r in resumes),
            "quota": shape_quota(src.quotas()),
            "daemon": {
                "last_tick": iso(tick[0]["t"]) if tick and tick[0]["t"] else None,
                "dry_run": not resumes or any(r["result"] == "dry_run" for r in resumes),
            },
        },
        "prs": prs,
    }


# --- renderers -------------------------------------------------------------------------------


def row(*cols: object) -> str:
    return "| " + " | ".join(str(c) if c not in (None, "") else "-" for c in cols) + " |"


def render_md(m: Mapping[str, Any]) -> str:
    """The 'progress?' answer: headline, what waits on the owner, lanes, agents, health."""
    lines = [
        f"# Factory status: {m['headline']}",
        f"Updated {m['generated_at']}",
        "",
        "## Waiting on you",
    ]
    for w in m["waiting_on_you"]:
        opts = ", ".join(map(str, w.get("options") or [])) or "none"
        rec = f", recommended {w['recommended']}" if w.get("recommended") else ""
        lines.append(
            f"- {w['title']} ({w['kind']}), options {opts}{rec} {w.get('link') or ''}".rstrip()
        )
    lines += [] if m["waiting_on_you"] else ["Nothing."]
    for i in m["initiatives"]:
        lines += ["", f"## {i.get('name') or i['id']}: {i['headline']}", ""]
        lines += [row("Lane", "Title", "Column", "PR", "CI", "Agent"), row(*["---"] * 6)]
        for ln in (ln for p in i["phases"] for ln in p["lanes"]):
            pr = f"#{ln['pr']}" if ln.get("pr") else None
            lines.append(
                row(ln["id"], ln["title"], ln["column"], pr, ln.get("ci"), ln.get("agent_ref"))
            )
    lines += ["", "## Agents", ""]
    lines += [
        row("Agent", "Initiative", "Lane", "State", "Now", "Since", "Next"),
        row(*["---"] * 7),
    ]
    for a in m["agents"]:
        state = f"{a['state']} ({a['light']})"
        lines.append(
            row(
                a["ref"],
                a.get("initiative"),
                a.get("lane"),
                state,
                a["now"],
                a["since"],
                a.get("next"),
            )
        )
    h, d = m["health"], m["health"]["daemon"]
    lines += ["", "## Health"]
    lines.append(
        f"- Stalled lanes {h['stalled_lanes']}, breakers tripped {h['breakers_tripped']}, "
        f"resumes in 24 h {h['resumes_24h']}"
    )
    lines.append(
        f"- Recovery service: last tick {d['last_tick'] or 'never'}, "
        f"{'dry-run' if d['dry_run'] else 'live'}"
    )
    for q in h["quota"]:
        resets = f", resets {q['resets_at']}" if q.get("resets_at") else ""
        lines.append(f"- Quota {q['group']}: {'resting' if q['resting'] else 'available'}{resets}")
    lines += ["", "## Recent activity"] + [f"- {e['ts']} {e['text']}" for e in m["feed"][:10]]
    return "\n".join(lines) + "\n"


def render_html(m: Mapping[str, Any]) -> str:
    """One self-contained file: the locked mock's CSS, the model inline, the renderer script."""
    data = (
        json.dumps(m, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    page = (TEMPLATES / "live_view.html").read_text(encoding="utf-8")
    for key, name in (("__CSS__", "live_view.css"), ("__JS__", "live_view.js")):
        page = page.replace(key, (TEMPLATES / name).read_text(encoding="utf-8"))
    return page.replace("__DATA__", data)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_all(model: Mapping[str, Any], out: Path) -> dict[str, Path]:
    files = {"json": out / "status.json", "md": out / "status.md", "html": out / "status.html"}
    write_atomic(files["json"], json.dumps(model, ensure_ascii=False, indent=1) + "\n")
    write_atomic(files["md"], render_md(model))
    write_atomic(files["html"], render_html(model))
    return files


def main(argv: object = None) -> int:
    """Argv list, or the Namespace `factoryd status ...` passes (its `rest`)."""
    import argparse

    if isinstance(argv, argparse.Namespace):
        argv = list(getattr(argv, "rest", None) or [])

    ap = argparse.ArgumentParser(prog="factoryd status")
    ap.add_argument("--format", choices=("json", "md", "html"), default="json")
    ap.add_argument("--out", type=Path, default=STATE_HOME)
    ap.add_argument(
        "--from-json", type=Path, help="render an existing status.json (fixtures, previews)"
    )
    args = ap.parse_args(argv)
    if (STATE_HOME / "STOP").exists() and args.out == STATE_HOME:
        return 0
    if args.from_json:
        model = json.loads(args.from_json.read_text(encoding="utf-8"))
    else:
        model = build_model(default_sources(main_repo(Path(__file__).resolve().parent)))
    print(write_all(model, args.out)[args.format])
    return 0


if __name__ == "__main__":
    sys.exit(main())
