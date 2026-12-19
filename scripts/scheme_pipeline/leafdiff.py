"""leafdiff.py: post-assemble leaf checks (offline, read-only).

python scripts/scheme_pipeline/leafdiff.py OLD.json NEW.json
    Diff two versions of one scheme: are the leaf ids the same (and in the same order), which
    leaves changed, is the metadata the same. Prints two lines; always exits 0.

python scripts/scheme_pipeline/leafdiff.py --multi-mark SCHEME.json [SCHEME.json ...]
    Multi-mark check: list every leaf worth 2 marks or more that holds a single answer point. The
    marker awards a point all or nothing, so a printed `;;` row stored as one 2-mark point gives a
    partly right answer 0 (the most common defect found by the verifiers). Each hit prints
    `MULTI-MARK <stem> <qid> marks=<n>`; exits 1 when there is any hit. A leaf whose single point is
    genuinely all-or-nothing (one printed tariff, no per-row marks) is a legitimate hit: say so in
    the run report.
"""

import json
import sys
from pathlib import Path


def leaves(qs):
    for q in qs:
        if q["parts"]:
            yield from leaves(q["parts"])
        else:
            yield q


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def diff(old_path, new_path):
    a = {q["id"]: q for q in leaves(_load(old_path)["questions"])}
    B = _load(new_path)
    b = {q["id"]: q for q in leaves(B["questions"])}
    print("ids same", list(a) == list(b), "changed", [k for k in b if a.get(k) != b[k]])
    print("meta same", _load(old_path)["metadata"] == B["metadata"])


def multi_mark_hits(scheme: dict) -> list[tuple[str, int]]:
    """(qid, marks) of every leaf with marks >= 2 and exactly one answer point."""
    return [
        (q["id"], q.get("marks", 0))
        for q in leaves(scheme["questions"])
        if q.get("marks", 0) >= 2 and len(q.get("answer_points") or []) == 1
    ]


def main(argv):
    if argv and argv[0] == "--multi-mark":
        hits = 0
        for f in argv[1:]:
            for qid, marks in multi_mark_hits(json.loads(Path(f).read_text(encoding="utf-8"))):
                print(f"MULTI-MARK {Path(f).stem} {qid} marks={marks}")
                hits += 1
        print(f"multi-mark single points: {hits} in {len(argv) - 1} schemes")
        return 1 if hits else 0
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    diff(argv[0], argv[1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
