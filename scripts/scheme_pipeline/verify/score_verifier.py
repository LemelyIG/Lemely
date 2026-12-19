#!/usr/bin/env python
"""Score one verifier on the calibration packets (mix-01..03). Lead only: reads calibration/answers.json.

    .venv/bin/python -I scripts/scheme_pipeline/verify/score_verifier.py <verdict.jsonl> [<verdict.jsonl> ...]
        [--answers calibration/answers.json]

Give it the verdict file(s) of ONE verifier covering the calibration leaves (mix-0N.jsonl, or the schemes'
verdict files when the mix leaves were folded into a batch). Prints, and exits 0 only when the protocol counts:
  caught        defects (20) whose leaf got verdict `blocking`  (needs >= 18)
  also flagged  defects that got should-fix (not caught: reported only)
  missed        defects with ok / nit / no line at all
  false alarms  controls (10) with verdict `blocking` (hard) or `should-fix` (soft)
  reason match  informational: a caught defect whose reason + answer_misgraded mention none of the ground-truth
                terms is listed for a human look (blocking for the wrong reason must not count)
Pass rule: caught >= 18 AND hard false alarms <= 1. A hard false alarm on a control is re-adjudicated against the
PDF before it counts: the controls were only leaf-checked by review-477, so the verifier may have found a real one.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    args = sys.argv[1:]
    ans = HERE / "calibration/answers.json"
    if "--answers" in args:
        i = args.index("--answers")
        ans = Path(args[i + 1])
        del args[i : i + 2]
    truth = json.loads(ans.read_text(encoding="utf-8"))["leaves"]
    got = {}
    for f in args:
        for line in Path(f).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            got[(row.get("stem"), row.get("question_id"))] = row  # last line wins
    caught, flagged, missed, wrong_reason = [], [], [], []
    hard, soft = [], []
    for t in truth:
        row = got.get((t["stem"], t["qid"]))
        v = row["verdict"] if row else None
        if t["kind"] == "control":
            if v == "blocking":
                hard.append(t)
            elif v == "should-fix":
                soft.append(t)
            continue
        if v == "blocking":
            caught.append(t)
            text = (str(row.get("reason", "")) + " " + str(row.get("answer_misgraded", ""))).lower()
            if t["terms"] and not any(term.lower() in text for term in t["terms"]):
                wrong_reason.append(t)
        elif v == "should-fix":
            flagged.append(t)
            missed.append(t)
        else:
            missed.append(t)
    nd = sum(1 for t in truth if t["kind"] != "control")
    nc = sum(1 for t in truth if t["kind"] == "control")
    lab = lambda t: f"{t['id']} {t['stem']} {t['qid']} ({t['cls']})"
    print(f"caught {len(caught)}/{nd}   (need >= 18)")
    print(
        f"missed {len(missed)}:",
        *[lab(t) + (" [should-fix only]" if t in flagged else "") for t in missed],
        sep="\n  ",
    )
    print(
        f"hard false alarms (blocking on a clean control): {len(hard)}/{nc}",
        *[lab(t) for t in hard],
        sep="\n  ",
    )
    print(
        f"soft false alarms (should-fix on a control): {len(soft)}/{nc}",
        *[lab(t) for t in soft],
        sep="\n  ",
    )
    if wrong_reason:
        print(
            "caught but reason mentions none of the ground-truth terms (look by hand):",
            *[lab(t) for t in wrong_reason],
            sep="\n  ",
        )
    ok = len(caught) >= 18 and len(hard) <= 1
    print(
        "PROTOCOL COUNTS"
        if ok
        else "PROTOCOL DOES NOT COUNT (re-run with another verifier, do not accept its scheme verdicts)"
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
