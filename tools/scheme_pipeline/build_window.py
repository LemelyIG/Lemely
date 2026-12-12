"""Add in_window (series year >= 2023) to cells.jsonl and an in-window section to status.md. Idempotent."""
import collections
import json
from pathlib import Path

S = Path("/home/sico/.cache/lemely-synth/scratch/l8r/s")
IN = Path("/home/sico/.cache/lemely-synth/scratch/l8/ms-in")
WINDOW = 2023
rows = [json.loads(l) for l in (S / "det-run/results.jsonl").read_text().splitlines() if l.strip()]


def year(stem):
    return 2000 + int(stem.split("_")[1][1:])


def kind(r):
    if r["status"] == "parsed":
        return "parsed"
    return "refused" if r.get("refusal_pass") == "ok" and r["refusals"] else "hardfail"


cells = [json.loads(l) for l in (S / "cells.jsonl").read_text().splitlines() if l.strip()]
for c in cells:
    c["in_window"] = c["year"] >= WINDOW
(S / "cells.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))

# expected grid (det-report: Feb/Mar variant 2 only, M/J and O/N variants 1..3 for 0610, 1..2 for 5070,
# 5070 has no Feb/Mar series) for the in-scope papers in the window, to name in-window gaps
have = {p.stem for p in IN.glob("*.pdf")}
sessions = [f"{m}{y}" for y in range(23, 27) for m in "msw" if not (y == 26 and m == "w")]
expected = []
for ses in sessions:
    for code, papers, nvar in (("0610", (3, 4, 6), 3), ("5070", (2, 4), 2)):
        if code == "5070" and ses.startswith("m"):
            continue
        for p in papers:
            for v in ([2] if ses.startswith("m") else range(1, nvar + 1)):
                expected.append(f"{code}_{ses}_ms_{p}{v}")
gaps = sorted(set(expected) - have)
extras = sorted(s for s in {r["stem"] for r in rows} if year(s) >= WINDOW and s not in expected)

tab = collections.defaultdict(collections.Counter)
for r in rows:
    code, ses, _m, comp = r["stem"].split("_")
    w = "in-window (2023+)" if year(r["stem"]) >= WINDOW else "older (2019-2022)"
    for key in ((w, f"{code} P{comp[0]}"), (w, "total")):
        t = tab[key]
        t["schemes"] += 1
        t[kind(r)] += 1
        t["cells"] += len(r["refusals"])
        t["marks"] += sum(c["marks"] for c in r["refusals"])

out = ["", "## In-window (series 2023 onwards, owner decision 149) vs older", "",
       "In-window = year >= 2023 (m23 to m26). `cells.jsonl` rows carry `in_window`.", "",
       "| window | paper | schemes | fully parsed | with refusals | hard fail | cells | marks in cells |",
       "|---|---|---|---|---|---|---|---|"]
for w in ("in-window (2023+)", "older (2019-2022)"):
    for k in sorted(k for (ww, k) in tab if ww == w and k != "total") + ["total"]:
        t = tab[(w, k)]
        name = f"**{k}**" if k == "total" else k
        out.append(f"| {w} | {name} | {t['schemes']} | {t['parsed']} | {t['refused']} | {t['hardfail']} | {t['cells']} | {t['marks']} |")
rc = collections.Counter(c["reason"] for c in cells if c["in_window"])
out += ["", "In-window cells by reason: " + ", ".join(f"{k} {v}" for k, v in rc.most_common()) + ".", ""]
hf = sorted(r["stem"] for r in rows if kind(r) == "hardfail")
out.append(f"In-window hard-fail stems: {', '.join(s for s in hf if year(s) >= WINDOW) or 'none'}. All hard-fail stems: {', '.join(hf) or 'none'}.")
out.append(f"In-window gaps (expected in-scope stem, no PDF anywhere on disk): {', '.join(gaps) or 'none'}.")
out.append(f"In-window stems on disk outside the expected grid: {', '.join(extras) or 'none'}.")
out.append("In-window expected stems for the in-scope papers: %d; PDFs found: %d." % (len(expected), len(set(expected) & have)))
out.append("Not in this table: 5070 has no Feb/Mar series, so there is no 5070 m23 to m26; 5070 s26 ms_31 (the in-window gap in the det-report) is a P3 practical, not a window paper; MCQ papers (0610 P1/P2, 5070 P1) are already on develop.")

txt = (S / "status.md").read_text()
txt = txt.split("\n## In-window (series 2023")[0].rstrip("\n")
(S / "status.md").write_text(txt + "\n" + "\n".join(out) + "\n")
print("\n".join(out))
