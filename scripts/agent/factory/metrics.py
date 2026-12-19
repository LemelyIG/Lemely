"""Weekly factory metrics: speed, quality and owner burden, reported together.

Joins `gh` (merged PRs, CI runs), PR text trailers and typed owner prompts read
by `scripts/agent/session-mining`. Stdlib only. Output holds numbers and PR ids
only: no prompt text, no titles, no user identifiers.
"""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIX_RE = re.compile(r"^fix(\(|:|!)", re.I)
REVERT_RE = re.compile(r"^revert\b", re.I)
CLOSES_RE = re.compile(r"\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#\d+", re.I)
TRAILER_RE = re.compile(r"^(Agent|Lane|Issue):[ \t]*\S+", re.I | re.M)
NUDGE_RE = re.compile(
    r"^\W*(continue|go on|keep going|carry on|try again|retry|resume|status\??|progress\??"
    r"|any update\??|are you (still )?(there|working)\??)\W*$",
    re.I,
)
# Paths whose volume is data, not code: PRs touching only these are exempt from the size cap.
DATA_PREFIXES = (
    "corpus/",
    "outputs/",
    "BUILD/",
    "eval/",
    "exam-dates/",
    "lemely/data/",
    "graphify-out/",
)
SIZE_LIMIT = 800
OUT_DIR = Path("~/.local/state/lemely/factory/metrics").expanduser()
DB_PATH = Path("~/.local/state/lemely/factory/factory.db").expanduser()
MINING = Path(__file__).resolve().parents[1] / "session-mining"
PR_FIELDS = "number,title,createdAt,mergedAt,additions,deletions,body,files"
RUN_FIELDS = "headSha,createdAt,updatedAt,event,conclusion"


# --------------------------------------------------------------------------- helpers


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    xs = sorted(values)
    k = (len(xs) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _round(x: float | None, n: int = 2) -> float | None:
    return None if x is None else round(x, n)


def _share(num: int, den: int) -> float | None:
    return num / den if den else None


# --------------------------------------------------------------------------- metrics


def lead_time(prs: list[dict]) -> dict:
    hours = [(ts(p["mergedAt"]) - ts(p["createdAt"])).total_seconds() / 3600 for p in prs]
    return {
        "n": len(hours),
        "median_h": _round(statistics.median(hours)) if hours else None,
        "p90_h": _round(percentile(hours, 90)),
    }


def title_share(prs: list[dict], pattern: re.Pattern) -> float | None:
    return _share(sum(1 for p in prs if pattern.search(p["title"])), len(prs))


def _is_data_only(p: dict) -> bool:
    paths = [f["path"] for f in p.get("files") or []]
    return bool(paths) and all(x.startswith(DATA_PREFIXES) for x in paths)


def size_compliance(prs: list[dict]) -> dict:
    code = [p for p in prs if not _is_data_only(p)]
    over = [p for p in code if p["additions"] + p["deletions"] > SIZE_LIMIT]
    return {
        "code_prs": len(code),
        "over_limit": len(over),
        "over_share": _share(len(over), len(code)),
        "over_prs": sorted(p["number"] for p in over),
    }


def traceability(prs: list[dict]) -> dict:
    body = [p.get("body") or "" for p in prs]
    return {
        "closes_share": _share(sum(1 for b in body if CLOSES_RE.search(b)), len(prs)),
        "trailer_share": _share(
            sum(1 for b in body if len(set(TRAILER_RE.findall(b))) == 3), len(prs)
        ),
    }


def ci_wall_clock(runs: list[dict]) -> dict:
    """Per head sha: first pull_request run start to last such run end, in minutes."""
    spans: dict[str, list[datetime]] = {}
    for r in runs:
        if r.get("event") != "pull_request":
            continue
        lo, hi = spans.setdefault(r["headSha"], [ts(r["createdAt"]), ts(r["updatedAt"])])
        spans[r["headSha"]] = [min(lo, ts(r["createdAt"])), max(hi, ts(r["updatedAt"]))]
    mins = [(hi - lo).total_seconds() / 60 for lo, hi in spans.values()]
    return {
        "n": len(mins),
        "median_min": _round(statistics.median(mins)) if mins else None,
        "p90_min": _round(percentile(mins, 90)),
    }


def count_nudges(prompts: list[str]) -> int:
    return sum(1 for t in prompts if len(t) <= 60 and NUDGE_RE.match(t.strip()))


def owner_turns_per_pr(prompts: int, merged: int) -> float | None:
    return _round(prompts / merged) if merged else None


# --------------------------------------------------------------------------- report


def build_report(
    prs: list[dict],
    runs: list[dict],
    prompts_by_tool: dict[str, list[str]],
    since: datetime,
    until: datetime,
) -> dict:
    n_prompts = sum(len(v) for v in prompts_by_tool.values())
    nudges = {k: count_nudges(v) for k, v in prompts_by_tool.items()}
    trace = traceability(prs)
    size = size_compliance(prs)
    return {
        "v": 1,
        "window": {
            "from": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": until.strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "merged_prs": len(prs),
        "groups": {
            "speed": {"lead_time": lead_time(prs), "ci_wall_clock": ci_wall_clock(runs)},
            "quality": {
                "fix_pr_share": _round(title_share(prs, FIX_RE), 3),
                "revert_share": _round(title_share(prs, REVERT_RE), 3),
                "pr_size": {**size, "over_share": _round(size["over_share"], 3)},
                "closes_share": _round(trace["closes_share"], 3),
                "trailer_share": _round(trace["trailer_share"], 3),
            },
            "owner_burden": {
                "owner_prompts": n_prompts,
                "owner_turns_per_merged_pr": owner_turns_per_pr(n_prompts, len(prs)),
                "nudges": sum(nudges.values()),
                "nudges_by_tool": nudges,
            },
        },
    }


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _n(x: float | None, unit: str = "") -> str:
    return "n/a" if x is None else f"{x}{unit}"


def render_md(r: dict) -> str:
    g = r["groups"]
    s, q, o = g["speed"], g["quality"], g["owner_burden"]
    w = r["window"]
    lt, ci, sz = s["lead_time"], s["ci_wall_clock"], q["pr_size"]
    lines = [
        f"# Factory metrics {w['from'][:10]} to {w['to'][:10]}",
        "",
        f"Merged PRs: {r['merged_prs']}. Read speed, quality and owner burden together.",
        "",
        "## Speed",
        f"- Lead time (open to merge): median {_n(lt['median_h'], ' h')}, "
        f"p90 {_n(lt['p90_h'], ' h')} (n={lt['n']})",
        f"- PR CI wall clock: median {_n(ci['median_min'], ' min')}, "
        f"p90 {_n(ci['p90_min'], ' min')} (n={ci['n']})",
        "",
        "## Quality",
        f"- Fix-PR share: {_pct(q['fix_pr_share'])}; revert share: {_pct(q['revert_share'])}",
        f"- PR size over {SIZE_LIMIT} lines (non-data): {_pct(sz['over_share'])} "
        f"({sz['over_limit']} of {sz['code_prs']})",
        f"- Traceability: `Closes #N` {_pct(q['closes_share'])}; "
        f"Agent/Lane/Issue trailers {_pct(q['trailer_share'])}",
        "",
        "## Owner burden",
        f"- Owner turns per merged PR: {_n(o['owner_turns_per_merged_pr'])} "
        f"({o['owner_prompts']} typed prompts; upper-bound proxy)",
        f"- Nudges (continue / try again / resume / status): {o['nudges']} "
        f"{json.dumps(o['nudges_by_tool'], sort_keys=True)}",
        "",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- inputs


def gh_json(args: list[str]) -> list[dict]:
    out = subprocess.run(["gh", *args], capture_output=True, text=True, check=True, timeout=300)
    return json.loads(out.stdout)


def load_prs(path: str | None, since: datetime, until: datetime, repo: str | None) -> list[dict]:
    if path:
        prs = json.loads(Path(path).read_text())
    else:
        cmd = [
            "pr",
            "list",
            "--state",
            "merged",
            "--base",
            "develop",
            "--limit",
            "500",
            "--json",
            PR_FIELDS,
        ]
        prs = gh_json(cmd + (["--repo", repo] if repo else []))
    return [p for p in prs if p.get("mergedAt") and since <= ts(p["mergedAt"]) <= until]


def load_runs(path: str | None, since: datetime, repo: str | None) -> list[dict]:
    if path:
        runs = json.loads(Path(path).read_text())
    else:
        cmd = ["run", "list", "--limit", "500", "--json", RUN_FIELDS]
        runs = gh_json(cmd + (["--repo", repo] if repo else []))
    return [r for r in runs if ts(r["createdAt"]) >= since]


def load_prompts(since: datetime, home: Path) -> dict[str, list[str]]:
    """Typed owner prompts per tool via session-mining; subagent sessions are skipped."""
    loader = importlib.machinery.SourceFileLoader("session_mining", str(MINING))
    spec = importlib.util.spec_from_loader("session_mining", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["session_mining"] = mod  # dataclasses resolves annotations via sys.modules
    loader.exec_module(mod)
    out: dict[str, list[str]] = {}
    for tool, collect in mod.COLLECTORS.items():
        try:
            sessions = collect(home, since)
        except Exception as exc:  # one broken store must not sink the report
            print(f"factory-metrics: {tool} failed: {exc!r}", file=sys.stderr)
            continue
        out[tool] = [
            text
            for s in sessions
            if not s.sub
            for when, text in s.prompts
            if when is None or when >= since
        ]
    return out


# --------------------------------------------------------------------------- output


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)


def log_run(db: Path, name: str, since: datetime, until: datetime, out_path: Path) -> bool:
    """Insert one metrics_runs row. Never creates the db or table (P1.1 owns them)."""
    if not db.exists():
        return False
    con = sqlite3.connect(f"file:{db}?mode=rw", uri=True, timeout=5)
    try:
        if not con.execute("select 1 from sqlite_master where name='metrics_runs'").fetchone():
            return False
        con.execute(
            "insert into metrics_runs(ts, name, window_from, window_to, out_path)"
            " values (?,?,?,?,?)",
            (
                int(datetime.now(UTC).timestamp()),
                name,
                int(since.timestamp()),
                int(until.timestamp()),
                str(out_path),
            ),
        )
        con.commit()
        return True
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Weekly factory metrics report.")
    ap.add_argument("--days", type=int, default=7, help="window length (default 7)")
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--repo", help="owner/name for gh (default: current repo)")
    ap.add_argument("--home", default=os.path.expanduser("~"), help=argparse.SUPPRESS)
    ap.add_argument("--prs-json", help="fixture: merged PR list instead of calling gh")
    ap.add_argument("--runs-json", help="fixture: CI run list instead of calling gh")
    ap.add_argument("--no-sessions", action="store_true", help="skip owner-prompt metrics")
    args = ap.parse_args(argv)

    until = datetime.now(UTC)
    since = until - timedelta(days=args.days)
    prs = load_prs(args.prs_json, since, until, args.repo)
    runs = load_runs(args.runs_json, since, args.repo)
    prompts = {} if args.no_sessions else load_prompts(since, Path(args.home))
    report = build_report(prs, runs, prompts, since, until)

    stem = f"metrics-{until:%Y-%m-%d}"
    out_dir = Path(args.out_dir)
    write_private(out_dir / f"{stem}.md", render_md(report))
    write_private(out_dir / f"{stem}.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
    logged = log_run(Path(args.db), "weekly", since, until, out_dir / f"{stem}.md")
    print(f"{out_dir / (stem + '.md')} ({len(prs)} PRs, run logged: {logged})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
