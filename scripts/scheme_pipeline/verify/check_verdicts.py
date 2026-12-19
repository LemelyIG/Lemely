#!/usr/bin/env python
"""Check a verifier's verdict.jsonl against its packet's expected.json.

    python check_verdicts.py <packet_dir> <verdict.jsonl>

Reports: invalid JSON lines, bad verdict values, blocking without answer_misgraded, missing and unknown leaves,
duplicates. Exit 0 only when every expected leaf has exactly one well-formed line.
"""

import json
import sys
from pathlib import Path

VERDICTS = {"ok", "blocking", "should-fix", "nit"}
FIELDS = ("stem", "question_id", "verdict", "reason", "answer_misgraded")


def main():
    pk, vf = Path(sys.argv[1]), Path(sys.argv[2])
    expected = {
        (e["stem"], e["question_id"]) for e in json.loads((pk / "expected.json").read_text())
    }
    seen, problems = {}, []
    if not vf.exists():
        sys.exit(f"no verdict file {vf}")
    for n, line in enumerate(vf.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except Exception as exc:
            problems.append(f"line {n}: not JSON ({exc})")
            continue
        miss = [f for f in FIELDS if f not in row]
        if miss:
            problems.append(f"line {n}: missing fields {miss}")
            continue
        key = (row["stem"], row["question_id"])
        if row["verdict"] not in VERDICTS:
            problems.append(f"line {n} {key}: verdict {row['verdict']!r} not in {sorted(VERDICTS)}")
        if row["verdict"] == "blocking" and not str(row["answer_misgraded"]).strip():
            problems.append(f"line {n} {key}: blocking needs answer_misgraded")
        if not str(row["reason"]).strip():
            problems.append(f"line {n} {key}: empty reason")
        if key[1] != "*" and key not in expected:
            problems.append(f"line {n} {key}: not a leaf of this packet")
        if key in seen and key[1] != "*":
            problems.append(f"line {n} {key}: duplicate (first at line {seen[key]})")
        seen.setdefault(key, n)
    for key in sorted(expected - set(seen)):
        problems.append(f"missing verdict for {key}")
    counts = {}
    for line in vf.read_text(encoding="utf-8").splitlines():
        try:
            v = json.loads(line)["verdict"]
            counts[v] = counts.get(v, 0) + 1
        except Exception:
            pass
    print(f"{len(expected)} expected, {len(seen)} lines, verdicts {counts}")
    for p in problems:
        print("PROBLEM:", p)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
