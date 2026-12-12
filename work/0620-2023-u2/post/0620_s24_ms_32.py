"""Post-assembly relabel for 0620_s24_ms_32 Q6 (verifier 17536df6, blocking 1).

The scheme misprints two labels: its '6(e)(ii)' row (catalytic converter) answers QP 6(d)(ii)
'State one way of reducing the emissions of nitrogen dioxide in cars [1]', and its '6(f)' row
(diffusion) answers QP 6(e) [3]; the QP has no 6(f). det built a 0-mark group 6e holding 6e_ii,
plus a leaf 6f. A replace overlay cannot move a leaf between parents, so this script moves
6e_ii into group 6d as 6d_ii and turns leaf 6f into leaf 6e. Text and marks are unchanged.
usage: python3 post/0620_s24_ms_32.py <scheme.json>   (idempotent)"""
import json, sys

path = sys.argv[1]
d = json.load(open(path, encoding="utf-8"))
q6 = next(q for q in d["questions"] if q["id"] == "6")
parts = q6["parts"]
ids = [p["id"] for p in parts]
if "6f" in ids:
    g6d = next(p for p in parts if p["id"] == "6d")
    g6e = next(p for p in parts if p["id"] == "6e")
    leaf = next(p for p in g6e["parts"] if p["id"] == "6e_ii")
    assert len(g6e["parts"]) == 1 and g6e["marks"] == 0
    leaf["id"], leaf["parent_id"] = "6d_ii", "6d"
    leaf["notes"] = ((leaf.get("notes") or "") + "\nThe scheme prints this row as 6(e)(ii); it answers QP 6(d)(ii) "
                     "'State one way of reducing the emissions of nitrogen dioxide in cars' [1].").strip()
    g6d["parts"].append(leaf)
    f = next(p for p in parts if p["id"] == "6f")
    f["id"] = "6e"
    f["notes"] = ((f.get("notes") or "") + "\nThe scheme prints this row as 6(f); it answers QP 6(e) [3] "
                  "(evaporation and spreading of nitrogen dioxide, Fig. 6.2). The QP has no 6(f).").strip()
    q6["parts"] = [p for p in parts if p is not g6e]
json.dump(d, open(path, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
open(path, "a", encoding="utf-8").write("\n")
