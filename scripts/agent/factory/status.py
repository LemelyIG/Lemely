"""`factoryd status`: status.json, status.md and status.html (factory contract section 7).

This module renders a status model; the live view is the locked mock's page (templates/), one
self-contained file that reads only the model. Collectors that build the model arrive in the next
P1.8 PR; until then `--from-json` renders any status.json (fixtures, previews).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

STATE_HOME = Path("~/.local/state/lemely/factory").expanduser()


TEMPLATES = Path(__file__).resolve().parent / "templates"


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="factoryd status")
    ap.add_argument("--format", choices=("json", "md", "html"), default="json")
    ap.add_argument("--out", type=Path, default=STATE_HOME)
    ap.add_argument("--from-json", type=Path, required=True, help="render an existing status.json")
    args = ap.parse_args(argv)
    if (STATE_HOME / "STOP").exists() and args.out == STATE_HOME:
        return 0
    model = json.loads(args.from_json.read_text(encoding="utf-8"))
    print(write_all(model, args.out)[args.format])
    return 0


if __name__ == "__main__":
    sys.exit(main())
