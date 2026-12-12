"""L8 S1: det-parse the in-scope 0610/5070 mark-scheme PDFs with the integration-branch parser.

Usage: run_det.py WORKERS   (resumes: skips stems already in results.jsonl)
Scope: 0610 papers 3, 4, 6 and 5070 papers 2, 4 (practicals 0610 P5 / 5070 P3 and MCQ out).
Parsed -> det-run/<stem>.json (model_dump_json(indent=2), as `lemely parse-mark-schemes` writes).
Failed -> parse_with_refusals() lists the refused leaves; per-stem refusal list in det-run/<stem>.refusals.json.
No network, no LLM, no DB.
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

L8 = Path("/home/sico/.cache/lemely-synth/scratch/l8")
S = Path("/home/sico/.cache/lemely-synth/scratch/l8r/s")
IN, OUT, RES = L8 / "ms-in", S / "det-run", S / "det-run" / "results.jsonl"
SCOPE = {"0610": {"3", "4", "6"}, "5070": {"2", "4"}}


def in_scope(stem: str) -> bool:
    code, _ses, _ms, comp = stem.split("_")
    return code in SCOPE and comp[0] in SCOPE[code]


def one(stem: str) -> dict:
    from lemely.io.det.parser import DeterministicMarkSchemeParser, parse_with_refusals
    from lemely.runtime.errors import ParseError

    pdf = IN / f"{stem}.pdf"
    row: dict = {"stem": stem}
    t = time.time()
    try:
        scheme = DeterministicMarkSchemeParser()(pdf)
        (OUT / f"{stem}.json").write_text(scheme.model_dump_json(indent=2), encoding="utf-8")
        row["status"] = "parsed"
        row["refusals"] = []
    except Exception as exc:
        row["status"] = "failed"
        row["error_type"] = type(exc).__name__
        row["message"] = str(exc)[:600]
        row["is_parse_error"] = isinstance(exc, ParseError)
        try:
            _meta, _qs, refusals = parse_with_refusals(pdf)
            row["refusals"] = [
                {
                    "question_id": r.question_id,
                    "parent_id": r.parent_id,
                    "marks": r.marks,
                    "type": str(getattr(r.question_type, "value", r.question_type)),
                    "reason": r.reason,
                    "pages": list(r.pages),
                }
                for r in refusals
            ]
            row["refusal_pass"] = "ok"
        except Exception as exc2:
            row["refusal_pass"] = f"{type(exc2).__name__}: {str(exc2)[:300]}"
            row["refusals"] = []
    (OUT / f"{stem}.refusals.json").write_text(json.dumps(row["refusals"], indent=1), encoding="utf-8")
    row["seconds"] = round(time.time() - t, 1)
    return row


def main() -> None:
    workers = int(sys.argv[1])
    OUT.mkdir(exist_ok=True)
    done = set()
    if RES.exists():
        done = {json.loads(line)["stem"] for line in RES.read_text().splitlines() if line.strip()}
    stems = sorted(p.stem for p in IN.glob("*.pdf") if in_scope(p.stem))
    todo = [s for s in stems if s not in done]
    print(f"scope {len(stems)} todo {len(todo)}", flush=True)
    with ProcessPoolExecutor(workers) as ex, RES.open("a") as fh:
        for row in ex.map(one, todo):
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            print(row["stem"], row["status"], row.get("seconds"), flush=True)


if __name__ == "__main__":
    main()
