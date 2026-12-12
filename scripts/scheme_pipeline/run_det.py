"""Det-parse the in-scope mark-scheme PDFs of a workspace with the repo's parser.

Usage: PYTHONPATH=. python scripts/scheme_pipeline/run_det.py WORKERS
           [--workspace DIR] [--in DIR] [--out DIR] [--scope CODE:P,P ...]
       (resumes: skips stems already in results.jsonl)
Scope: --scope, repeatable (e.g. --scope 0620:2,4,6). Default, as in the L8 run: 0610 papers 3, 4, 6 and
5070 papers 2, 4 (practicals 0610 P5 / 5070 P3 and MCQ out).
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import splicelib as sl

IN, OUT = sl.MS_IN, sl.DET_RUN
RES = OUT / "results.jsonl"
SCOPE = {"0610": {"3", "4", "6"}, "5070": {"2", "4"}}


def parse_scope(specs: list[str]) -> dict[str, set[str]]:
    """``["0620:2,4,6"]`` -> ``{"0620": {"2", "4", "6"}}``."""
    out: dict[str, set[str]] = {}
    for spec in specs:
        code, _, papers = spec.partition(":")
        if not papers:
            raise SystemExit(f"--scope needs CODE:P,P (got {spec!r})")
        out.setdefault(code, set()).update(p.strip() for p in papers.split(",") if p.strip())
    return out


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
    (OUT / f"{stem}.refusals.json").write_text(
        json.dumps(row["refusals"], indent=1), encoding="utf-8"
    )
    row["seconds"] = round(time.time() - t, 1)
    return row


def configure(in_dir: Path, out_dir: Path, scope: dict[str, set[str]] | None = None) -> None:
    """Point the module at a workspace; the pool initializer repeats this in every worker process."""
    global IN, OUT, RES, SCOPE
    IN, OUT, RES = Path(in_dir), Path(out_dir), Path(out_dir) / "results.jsonl"
    if scope:
        SCOPE = scope


def _init(in_dir: Path, out_dir: Path, scope: dict[str, set[str]] | None) -> None:
    configure(in_dir, out_dir, scope)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("workers", type=int)
    ap.add_argument("--workspace", type=Path, default=None)
    ap.add_argument(
        "--in", dest="in_dir", type=Path, default=None, help="MS PDFs; default <workspace>/ms-in"
    )
    ap.add_argument(
        "--out", dest="out_dir", type=Path, default=None, help="default <workspace>/det-run"
    )
    ap.add_argument("--scope", action="append", default=[], metavar="CODE:P,P")
    a = ap.parse_args()
    ws = sl.Workspace(a.workspace)
    scope = parse_scope(a.scope) if a.scope else None
    configure(a.in_dir or ws.ms_in, a.out_dir or ws.det_run, scope)
    workers = a.workers
    OUT.mkdir(parents=True, exist_ok=True)
    done = set()
    if RES.exists():
        done = {json.loads(line)["stem"] for line in RES.read_text().splitlines() if line.strip()}
    stems = sorted(p.stem for p in IN.glob("*.pdf") if in_scope(p.stem))
    todo = [s for s in stems if s not in done]
    print(f"scope {len(stems)} todo {len(todo)}", flush=True)
    with (
        ProcessPoolExecutor(workers, initializer=_init, initargs=(IN, OUT, SCOPE)) as ex,
        RES.open("a") as fh,
    ):
        for row in ex.map(one, todo):
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            print(row["stem"], row["status"], row.get("seconds"), flush=True)


if __name__ == "__main__":
    main()
