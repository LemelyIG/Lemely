#!/usr/bin/env python3
"""place.py: put assembled schemes into a repo worktree's corpus and run the gates.

    python place.py --schemes OUT/schemes --repo /abs/worktree [--report OUT/assemble-report.json]
                    [--pdf-dir DIR] [--sources FILE] [--parser-sha SHA] [--date YYYY-MM-DD]

Does what the #477 splice did, in one command:
  1. copy the schemes to corpus/mark-schemes/ (never overwrites a different file);
  2. corpus/manifest.json via the repo's own sync_scheme_manifest.sync(): sha256 + an `additions` record.
     Schemes with an AI-read or overlay leaf go in as method `ai_read` (owner decision O7), the others as
     `det`; each group is its own `additions` record.
  3. corpus_pdf_provenance.py: QP/MS provenance entries + page counts for the new papers;
  4. gates: scheme_defect_scan.py (hits per scheme), ingest_scheme_corpus.py --dry-run (invalid must be 0),
     corpus_coverage.py -s 0610:1,2,3,4,6 -s 5070:1,2,4 --from-year 2023 --through s26 before and after, with
     the 33 components of 5070 that can never exist (all m sessions, variant 3 of s/w) filtered out.
Offline. Nothing is committed or pushed. Exit 1 if any gate is red.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import splicelib as sl  # noqa: E402

VENV_BIN = "/home/sico/Code/Lemely/.venv/bin"
COV_ARGS = ["-s", "0610:1,2,3,4,6", "-s", "5070:1,2,4", "--from-year", "2023", "--through", "s26"]
RED = re.compile(r"^RED (\d{4})_([msw])(\d{2})_\*_(\d)(\d):")
SUMMARY = re.compile(r"^(\d+) components, (\d+) covered, (\d+) excepted, (\d+) red")


def run(repo: Path, cmd: list[str], check: bool = False) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(repo), PATH=f"{VENV_BIN}:{os.environ['PATH']}")
    p = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"FAILED {' '.join(cmd)}\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
    return p


def coverage(repo: Path) -> dict:
    p = run(repo, ["python", "scripts/corpus_coverage.py", *COV_ARGS])
    red, total, covered = [], 0, 0
    for line in (p.stdout + p.stderr).splitlines():
        m = RED.match(line)
        if m:
            red.append({"stem": f"{m[1]}_{m[2]}{m[3]}_*_{m[4]}{m[5]}", "code": m[1], "session": m[2], "paper": m[4], "variant": m[5], "line": line})
        s = SUMMARY.match(line)
        if s:
            total, covered = int(s[1]), int(s[2])
    impossible = [r for r in red if r["code"] == "5070" and (r["session"] == "m" or r["variant"] == "3")]
    real = [r for r in red if r not in impossible]
    by_code = collections.Counter(r["code"] for r in real)
    return {
        "components": total, "covered": covered, "red_raw": len(red),
        "impossible_red": len(impossible), "real_red": len(real),
        "real_red_by_subject": dict(by_code),
        "real_red_stems": sorted(r["stem"] for r in real),
        "impossible_ok": len(impossible) == 33,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--schemes", type=Path, required=True)
    ap.add_argument("--repo", type=Path, required=True)
    ap.add_argument("--report", type=Path)
    ap.add_argument("--pdf-dir", type=Path, default=sl.L8 / "splice" / "pdfs")
    ap.add_argument("--ms-pdf-dir", type=Path, default=sl.MS_IN, help="MS PDFs for the scan's PDF-side rules")
    ap.add_argument("--sources", type=Path, default=sl.L8 / "splice" / "sources.json")
    ap.add_argument("--parser-sha")
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    repo = args.repo.resolve()
    for name in ("schemes", "report", "pdf_dir", "ms_pdf_dir", "sources"):  # absolute: subprocesses run in the repo
        if getattr(args, name) is not None:
            setattr(args, name, getattr(args, name).resolve())
    schemes = sorted(args.schemes.glob("*.json"))
    if not schemes:
        raise SystemExit("no schemes in --schemes")
    report_path = args.report or args.schemes.parent / "assemble-report.json"
    report = json.loads(report_path.read_text()) if report_path.exists() else {"stems": [], "ai_read_prompt": {}}
    methods = {r["stem"]: r.get("method") for r in report["stems"]}
    parser_sha = args.parser_sha or report.get("parser_head")
    if not parser_sha:
        raise SystemExit("--parser-sha needed (no parser_head in the assemble report)")
    date = args.date or subprocess.run(["date", "+%F"], capture_output=True, text=True).stdout.strip()
    pv = report.get("ai_read_prompt", {}).get("prompt_version")
    out: dict = {"repo": str(repo), "schemes": len(schemes), "parser_sha": parser_sha}

    # preconditions: nothing unlisted in the corpus, tree free of other mark-scheme changes
    corpus = repo / "corpus"
    listed = set(json.loads((corpus / "manifest.json").read_text())["file_sha256"])
    unlisted = sorted({p.name for p in (corpus / "mark-schemes").glob("*.json")} - listed)
    if unlisted:
        raise SystemExit(f"corpus has {len(unlisted)} unlisted scheme files already (e.g. {unlisted[:3]}); clean the tree first")

    out["coverage_before"] = cov_before = coverage(repo)

    groups = {"det": [], "ai_read": []}
    for f in schemes:
        m = methods.get(f.stem)
        if m is None:
            print(f"WARN {f.stem}: not in the assemble report, recorded as det", file=sys.stderr)
            m = "det"
        groups[m].append(f)
    added = {}
    for method, files in groups.items():
        if not files:
            continue
        for f in files:
            dest = corpus / "mark-schemes" / f.name
            if dest.exists() and dest.read_bytes() != f.read_bytes():
                raise SystemExit(f"refusing to overwrite a different {dest.name}")
            shutil.copyfile(f, dest)
        post = [f"ai_read_splice:{pv}", "l8r_overlay:l8r-overlay-1"] if method == "ai_read" and pv else (["l8r_overlay:l8r-overlay-1"] if method == "ai_read" else [])
        code = (
            "from pathlib import Path; from scripts.sync_scheme_manifest import sync; "
            f"print(len(sync(Path('corpus'), parser_sha={parser_sha!r}, method={method!r}, added_on={date!r}, postprocess={post!r})))"
        )
        p = run(repo, ["python", "-c", code], check=True)
        added[method] = int(p.stdout.strip().splitlines()[-1])
    out["manifest_added"] = added

    p = run(repo, ["python", "scripts/corpus_pdf_provenance.py", "-s", "0610", "-s", "5070", "--from-schemes",
                   "--pdf-dir", str(args.pdf_dir), "--sources", str(args.sources)])
    out["provenance"] = {"exit": p.returncode, "tail": (p.stdout + p.stderr).strip().splitlines()[-3:]}
    if p.returncode != 0:
        print("PROVENANCE FAILED:\n" + (p.stdout + p.stderr)[-1200:], file=sys.stderr)

    # gates
    scan_json = args.schemes.parent / "scan.json"
    names = [str(corpus / "mark-schemes" / f.name) for f in schemes]
    p = run(repo, ["python", "scripts/scheme_defect_scan.py", *names, "--pdf-dir", str(args.ms_pdf_dir), "--json", str(scan_json)])
    scan_text = p.stdout + p.stderr
    (args.schemes.parent / "scan.out").write_text(scan_text)
    hits = json.loads(scan_json.read_text()) if scan_json.exists() else []
    hl = hits if isinstance(hits, list) else hits.get("hits", [])
    by_stem: dict = collections.defaultdict(list)
    for h in hl:
        by_stem[h.get("stem") or Path(h.get("path", "?")).stem].append(h.get("rule") or h.get("label") or "?")
    out["scan"] = {"exit": p.returncode, "scan_ran": scan_json.exists(), "hits": len(hl), "schemes_with_hits": len(by_stem),
                   "by_stem": {k: dict(collections.Counter(v)) for k, v in sorted(by_stem.items())}}

    p = run(repo, ["python", "scripts/ingest_scheme_corpus.py", "--dry-run"])
    line = [l for l in (p.stdout + p.stderr).splitlines() if l.startswith("planned=")]
    out["ingest_dry_run"] = {"exit": p.returncode, "line": line[-1] if line else (p.stdout + p.stderr)[-300:]}
    invalid = int(re.search(r"invalid=(\d+)", line[-1]).group(1)) if line else -1

    out["coverage_after"] = cov_after = coverage(repo)
    before, after = set(cov_before["real_red_stems"]), set(cov_after["real_red_stems"])
    out["newly_covered"] = sorted(before - after)
    out["newly_red"] = sorted(after - before)
    (args.schemes.parent / "place-report.json").write_text(json.dumps(out, indent=1))

    ok = invalid == 0 and not out["newly_red"] and out["provenance"]["exit"] == 0 and cov_after["impossible_ok"] and out["scan"]["scan_ran"]
    print("=" * 72)
    print(f"placed {len(schemes)} schemes into {repo}  (manifest additions: {added})")
    print(f"scan:     {out['scan']['hits']} hits in {out['scan']['schemes_with_hits']} schemes (exit {out['scan']['exit']})")
    for s, d in out["scan"]["by_stem"].items():
        print(f"            {s}: {d}")
    print(f"ingest:   {out['ingest_dry_run']['line']}")
    print(f"coverage: grid {cov_before['components']} comps; covered {cov_before['covered']} -> {cov_after['covered']}")
    print(f"          real red {cov_before['real_red']} -> {cov_after['real_red']}  "
          f"(impossible 5070 filtered: {cov_before['impossible_red']} -> {cov_after['impossible_red']}, expect 33)")
    print(f"          real red by subject after: {cov_after['real_red_by_subject']}")
    print(f"          newly covered: {len(out['newly_covered'])}  newly red: {len(out['newly_red'])}")
    note = f" (scan: {out['scan']['hits']} hits need an Opus disposition before merge)" if out["scan"]["hits"] else ""
    print("GATES:", ("OK" + note) if ok else "RED (see place-report.json)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
