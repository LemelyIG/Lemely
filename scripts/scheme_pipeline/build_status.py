"""Build cells.jsonl and status.md in the workspace from det-run/results.jsonl (no model calls).

Usage: python scripts/scheme_pipeline/build_status.py [--workspace DIR] [--gap STEM ...]
--gap: in-scope stems with no PDF anywhere (default, the L8 run's: 0610_s20_ms_33).
"""

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import splicelib as sl

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("--workspace", type=Path, default=None)
_ap.add_argument("--gap", action="append", default=None)
_a = _ap.parse_args()
S = sl.Workspace(_a.workspace).root
rows = [json.loads(l) for l in (S / "det-run/results.jsonl").read_text().splitlines() if l.strip()]
MONTH = {"m": "Feb/Mar", "s": "May/Jun", "w": "Oct/Nov"}
# in-scope stems with no PDF anywhere (det-report)
GAPS = _a.gap if _a.gap is not None else ["0610_s20_ms_33"]


def meta(stem):
    code, ses, _ms, comp = stem.split("_")
    return {
        "subject": code,
        "session": ses,
        "series": MONTH[ses[0]],
        "year": 2000 + int(ses[1:]),
        "paper": int(comp[0]),
        "variant": int(comp[1]),
    }


cells = []
for r in rows:
    m = meta(r["stem"])
    for c in r["refusals"]:
        cells.append(
            {
                "stem": r["stem"],
                "question_id": c["question_id"],
                "reason": c["reason"],
                "marks": c["marks"],
                "year": m["year"],
                "month": m["series"],
                "session": m["session"],
                "paper": m["paper"],
                "variant": m["variant"],
                "subject": m["subject"],
            }
        )
with (S / "cells.jsonl").open("w") as fh:
    for c in cells:
        fh.write(json.dumps(c) + "\n")


def kind(r):
    if r["status"] == "parsed":
        return "parsed"
    if r.get("refusal_pass") == "ok" and r["refusals"]:
        return "refused"
    return "hardfail"


tab = collections.defaultdict(lambda: collections.Counter())
for r in rows:
    m = meta(r["stem"])
    key = (m["subject"], m["paper"], m["year"])
    t = tab[key]
    t["schemes"] += 1
    t[kind(r)] += 1
    t["cells"] += len(r["refusals"])
for g in GAPS:
    m = meta(g)
    t = tab[(m["subject"], m["paper"], m["year"])]
    t["schemes"] += 0
    t["gap"] += 1

out = [
    "# L8 S1 status: det run on integration branch (9f33a3cbe)\n",
    "Scope: 0610 P3/P4/P6 and 5070 P2/P4 (theory + alternative-to-practical). Practicals 0610 P5 and 5070 P3 and MCQ papers out of scope.",
    "Columns: schemes = PDFs parsed by the run; fully parsed = no refusal; with refusals = schemes with at least one refused cell; cells = refused cells; hard fail = det raised something that is not a structure refusal (no cell list); gap = in grid, no file.\n",
]


def render(title, keys):
    out.append(f"## {title}\n")
    out.append(
        "| paper | year | schemes | fully parsed | with refusals | cells | hard fail | gap |"
    )
    out.append("|---|---|---|---|---|---|---|---|")
    tot = collections.Counter()
    for k in sorted(keys):
        t = tab[k]
        out.append(
            f"| {k[0]} P{k[1]} | {k[2]} | {t['schemes']} | {t['parsed']} | {t['refused']} | {t['cells']} | {t['hardfail']} | {t['gap']} |"
        )
        tot.update(t)
    out.append(
        f"| **total** |  | {tot['schemes']} | {tot['parsed']} | {tot['refused']} | {tot['cells']} | {tot['hardfail']} | {tot['gap']} |\n"
    )
    return tot


by_paper = collections.defaultdict(collections.Counter)
for (sub, pap, yr), t in tab.items():
    by_paper[(sub, pap)].update(t)
out.append("## Per paper type\n")
out.append("| paper | schemes | fully parsed | with refusals | cells | hard fail | gap |")
out.append("|---|---|---|---|---|---|---|")
g = collections.Counter()
for k in sorted(by_paper):
    t = by_paper[k]
    out.append(
        f"| {k[0]} P{k[1]} | {t['schemes']} | {t['parsed']} | {t['refused']} | {t['cells']} | {t['hardfail']} | {t['gap']} |"
    )
    g.update(t)
out.append(
    f"| **total** | {g['schemes']} | {g['parsed']} | {g['refused']} | {g['cells']} | {g['hardfail']} | {g['gap']} |\n"
)

by_year = collections.defaultdict(collections.Counter)
for (sub, pap, yr), t in tab.items():
    by_year[yr].update(t)
out.append("## Per session year (all paper types)\n")
out.append("| year | schemes | fully parsed | with refusals | cells | hard fail | gap |")
out.append("|---|---|---|---|---|---|---|")
for y in sorted(by_year):
    t = by_year[y]
    out.append(
        f"| {y} | {t['schemes']} | {t['parsed']} | {t['refused']} | {t['cells']} | {t['hardfail']} | {t['gap']} |"
    )
out.append("")
render("Per paper type and session year", tab.keys())

rc = collections.Counter(c["reason"] for c in cells)
out.append("## Refused cells by reason code\n")
out.append("| reason | cells |")
out.append("|---|---|")
for k, v in rc.most_common():
    out.append(f"| {k} | {v} |")
out.append(f"| **total** | {len(cells)} |\n")
mk = sum(c["marks"] for c in cells)
out.append(f"Marks in refused cells: {mk}.\n")
(S / "status.md").write_text("\n".join(out) + "\n")
print("\n".join(out))
