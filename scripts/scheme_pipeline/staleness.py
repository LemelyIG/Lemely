#!/usr/bin/env python3
"""staleness.py: does each hand-overlay entry still fit the NEW det output (det-run/)?  Offline, read-only.
Usage: PYTHONPATH=. python scripts/scheme_pipeline/staleness.py [--workspace DIR] [--out DIR]
       -> staleness.json + staleness.md (default --out: the workspace)"""

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import splicelib as sl
from assemble import changed_fields, old_base_leaf

ap = argparse.ArgumentParser()
ap.add_argument("--workspace", type=Path, default=None)
ap.add_argument("--out", type=Path, default=None)
a = ap.parse_args()
ws = sl.Workspace(a.workspace)
a.out = a.out or ws.root
overlays, guidance = sl.load_overlays(ws.overlays)
det_stems = {
    json.loads(l)["stem"]
    for l in (ws.det_run / "results.jsonl").read_text().splitlines()
    if l.strip()
}
rows = []
for stem in sorted(set(overlays) | set(guidance)):
    info = sl.stem_info(stem)
    base = {"stem": stem, "year": info["year"], "paper": f"{info['code']} P{info['paper']}"}
    if stem in guidance:
        for g in guidance[stem]:
            rows.append(
                {
                    **base,
                    "question_id": g["question_id"],
                    "mode": "guidance",
                    "class": "C6",
                    "state": "out_of_window" if not info["in_window"] else "practical_out_of_scope",
                }
            )
    ents = overlays.get(stem, [])
    if not info["in_window"]:
        for e in ents:
            rows.append(
                {
                    **base,
                    "question_id": e["question_id"],
                    "mode": e["mode"],
                    "class": e.get("class"),
                    "state": "out_of_window",
                    "base_kind": sl.base_kind(e.get("base_source")),
                }
            )
        continue
    if stem not in det_stems:
        for e in ents:
            rows.append(
                {
                    **base,
                    "question_id": e["question_id"],
                    "mode": e["mode"],
                    "class": e.get("class"),
                    "state": "practical_out_of_scope",
                }
            )
        continue
    part = sl.load_partial(stem, ws.det_run, ws.ms_in, cache_dir=ws.partial_cache)
    tree = part["questions"]
    refused = {r["question_id"] for r in part["refusals"]}
    for e in ents:
        qid, sha, bk = (
            e["question_id"],
            e.get("base_leaf_sha256"),
            sl.base_kind(e.get("base_source")),
        )
        r = {
            **base,
            "question_id": qid,
            "mode": e["mode"],
            "class": e.get("class"),
            "base_kind": bk,
            "doubt": e["status"] != "ok",
            "stem_state": "parsed" if part["full"] else "has_refusals",
        }
        cands = sl.find_candidates(tree, qid, e.get("selector"))
        if e["mode"] == "notes_append":
            r["state"] = (
                "applicable"
                if cands
                else ("applicable_when_refused_cell_filled" if qid in refused else "target_missing")
            )
        elif sha is None:
            pid = e.get("parent_id")
            if cands:
                r["state"] = "conflict_leaf_present"
                r["current_sha"] = sl.canon_sha(cands[0])
                r["current_marks"] = cands[0]["marks"]
            elif qid in refused:
                r["state"] = "creates_refused_cell"
            elif pid and not any(q["id"] == pid for q in sl.walk(tree)):
                r["state"] = "target_absent_parent_missing"
            else:
                r["state"] = "target_absent_not_refused"
        elif cands:
            new = sl.canon_sha(cands[0])
            r["current_sha"] = new
            if new == sha:
                r["state"] = "fresh"
            else:
                r["state"] = (
                    "stale_base_changed" if bk != "ai_read" else "stale_ai_base_now_det_parsed"
                )
                r["changed_fields"] = changed_fields(old_base_leaf(e), cands[0])
        elif qid in refused:
            r["state"] = (
                "ai_base_pending" if bk == "ai_read" else "det_base_now_refused_ai_base_pending"
            )
        else:
            r["state"] = "leaf_gone"
        rows.append(r)
(a.out / "staleness.json").write_text(json.dumps(rows, indent=1))
inw = [r for r in rows if r["state"] not in ("out_of_window",)]
cnt = collections.Counter(r["state"] for r in inw)
L = [
    "# Overlay staleness against the new det run (det-run/, parser eccff4303)",
    "",
    f"Overlay entries in total: {len(rows)} ({sum(1 for r in rows if r['mode'] != 'guidance')} replace/notes + {sum(1 for r in rows if r['mode'] == 'guidance')} guidance). "
    f"Out of window (series before 2023): {sum(r['state'] == 'out_of_window' for r in rows)}. "
    f"In window: {len(inw)}, of which practicals out of scope (0610 P5, 5070 P3, never in the det run): {cnt.get('practical_out_of_scope', 0)}.",
    "",
    "## In-window entries on in-scope papers, by state",
    "",
    "| state | entries |",
    "|---|---|",
]
scope = [r for r in inw if r["state"] != "practical_out_of_scope"]
sc = collections.Counter(r["state"] for r in scope)
for k, v in sc.most_common():
    L.append(f"| {k} | {v} |")
L.append(f"| **total** | {len(scope)} |")


def table(title, pred, extra=None):
    sel = [r for r in scope if pred(r)]
    L.extend(
        [
            "",
            f"## {title} ({len(sel)})",
            "",
            "| stem | leaf | class | base | detail |",
            "|---|---|---|---|---|",
        ]
    )
    for r in sel:
        d = ", ".join(r.get("changed_fields", [])) if r.get("changed_fields") is not None else ""
        L.append(
            f"| {r['stem']} | {r['question_id']} | {r['class']} | {r['base_kind']} | {d}{' (doubt)' if r.get('doubt') else ''} |"
        )


table(
    "FAILED loudly: base leaf changed (stale)",
    lambda r: r["state"] in ("stale_base_changed", "stale_ai_base_now_det_parsed", "leaf_gone"),
)
table(
    "Base is an AI-read leaf, target still refused: base not available until the AI read lands",
    lambda r: r["state"] in ("ai_base_pending", "det_base_now_refused_ai_base_pending"),
)
table(
    "Still fit (fresh sha, or create/notes entries whose target is in place)",
    lambda r: (
        r["state"]
        in ("fresh", "creates_refused_cell", "applicable", "applicable_when_refused_cell_filled")
    ),
)
table(
    "Conflicts / absent targets",
    lambda r: (
        r["state"]
        in (
            "conflict_leaf_present",
            "target_absent_parent_missing",
            "target_absent_not_refused",
            "target_missing",
        )
    ),
)
(a.out / "staleness.md").write_text("\n".join(L) + "\n")
print(
    json.dumps(
        {
            "total": len(rows),
            "in_window_scope": dict(sc),
            "practical_out_of_scope": cnt.get("practical_out_of_scope", 0),
            "out_of_window": sum(r["state"] == "out_of_window" for r in rows),
        },
        indent=1,
    )
)
