"""Post-assembly step for 0620_w25_ms_33.

The det table refusals at 4(e)(i) and 5(c) swallowed the rest of Q4 and Q5, so det never made
the group nodes 4f, 5d and 5e.  assemble.py can only add a leaf under an existing parent, so the
overlays create those leaves under 4 / 5 and this step moves them under new group nodes shaped
like det's own group nodes (marks 0, no answer points).  Usage: python3 post/<stem>.py <scheme.json>
"""
import copy, json, sys

GROUPS = {"4f": ("4", ["4f_i", "4f_ii"]), "5d": ("5", ["5d_i", "5d_ii"]), "5e": ("5", ["5e_i", "5e_ii", "5e_iii"])}
ORDER = {"4": ["4a", "4b", "4c", "4d", "4e", "4f", "4g", "4h"], "5": ["5a", "5b", "5c", "5d", "5e", "5f", "5g"]}

path = sys.argv[1]
d = json.load(open(path))
top = {q["id"]: q for q in d["questions"]}
template = next(p for p in top["4"]["parts"] if p["id"] == "4e")
for gid, (pid, kids) in GROUPS.items():
    parent = top[pid]
    moved = [p for p in parent["parts"] if p["id"] in kids]
    assert [p["id"] for p in moved] == kids or sorted(p["id"] for p in moved) == sorted(kids), (gid, moved)
    node = copy.deepcopy(template)
    node.update({"id": gid, "parent_id": pid, "marks": 0, "parts": []})
    for k in kids:
        leaf = next(p for p in moved if p["id"] == k)
        leaf["parent_id"] = gid
        node["parts"].append(leaf)
    parent["parts"] = [p for p in parent["parts"] if p["id"] not in kids] + [node]
for pid, order in ORDER.items():
    parts = {p["id"]: p for p in top[pid]["parts"]}
    assert sorted(parts) == sorted(order), (pid, sorted(parts))
    top[pid]["parts"] = [parts[i] for i in order]
json.dump(d, open(path, "w"), indent=2, ensure_ascii=False)
open(path, "a").write("\n")
print("post: grouped", ", ".join(GROUPS))
