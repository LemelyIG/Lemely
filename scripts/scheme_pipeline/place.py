#!/usr/bin/env python3
"""place.py: put assembled schemes into a repo worktree's corpus and run the gates.

    PYTHONPATH=. python scripts/scheme_pipeline/place.py --schemes OUT/schemes --repo /abs/worktree
        [--report OUT/assemble-report.json] [--workspace DIR] [--pdf-dir DIR] [--sources FILE]
        [--parser-sha SHA] [--date YYYY-MM-DD] [--python PY]
        [--coverage-subject CODE:P,P ... --from-year Y --through SERIES --expect-impossible N]
        [--subject CODE ...]

Does what the #477 splice did, in one command:
  1. copy the schemes to corpus/mark-schemes/ (never overwrites a different file);
  2. corpus/manifest.json via the repo's own sync_scheme_manifest.sync(): sha256 + an `additions` record.
     Schemes with an AI-read or overlay leaf go in as method `ai_read` (owner decision O7), the others as
     `det`; each group is its own `additions` record.
  3. corpus_pdf_provenance.py: QP/MS provenance entries + page counts for the new papers (-s for every
     subject code among the placed schemes, or --subject);
  4. gates: scheme_defect_scan.py (hits per scheme), ingest_scheme_corpus.py --dry-run (invalid must be 0),
     corpus_coverage.py before and after (default, as in the L8 run: -s 0610:1,2,3,4,6 -s 5070:1,2,4
     --from-year 2023 --through s26), with the components of 5070 that can never exist (all m sessions,
     variant 3 of s/w) filtered out. Their count must equal --expect-impossible (default 33 when the coverage
     grid covers 5070, else 0; pass 0 once corpus_coverage.py stops expecting them).
Subprocesses run with --python (default: this interpreter) in --repo, with PYTHONPATH=--repo.
Offline. Nothing is committed or pushed. Exit 1 if any gate is red; the last line is `GATES: OK...` or
`GATES: RED ...`.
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
import splicelib as sl

PYTHON = sys.executable
DEFAULT_COV_SUBJECTS = ["0610:1,2,3,4,6", "5070:1,2,4"]
DEFAULT_EXPECT_IMPOSSIBLE = 33
DEFAULT_PROV_SUBJECTS = {"0610", "5070"}
COV_ARGS = ["-s", "0610:1,2,3,4,6", "-s", "5070:1,2,4", "--from-year", "2023", "--through", "s26"]
EXPECT_IMPOSSIBLE = DEFAULT_EXPECT_IMPOSSIBLE
RED = re.compile(r"^RED (\d{4})_([msw])(\d{2})_\*_(\d)(\d):")
SUMMARY = re.compile(r"^(\d+) components, (\d+) covered, (\d+) excepted, (\d+) red")


def run(repo: Path, cmd: list[str], check: bool = False) -> subprocess.CompletedProcess:
    if cmd and cmd[0] == "python":
        cmd = [PYTHON, *cmd[1:]]
    bin_dir = str(Path(PYTHON).parent)
    env = dict(os.environ, PYTHONPATH=str(repo), PATH=f"{bin_dir}:{os.environ['PATH']}")
    p = subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise SystemExit(f"FAILED {' '.join(cmd)}\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
    return p


def coverage(repo: Path) -> dict:
    p = run(repo, ["python", "scripts/corpus_coverage.py", *COV_ARGS])
    return parse_coverage(p.stdout + p.stderr)


def parse_coverage(text: str, expect_impossible: int | None = None) -> dict:
    """Summary of corpus_coverage.py output (RED lines + the totals line)."""
    expect = EXPECT_IMPOSSIBLE if expect_impossible is None else expect_impossible
    red, total, covered = [], 0, 0
    for line in text.splitlines():
        m = RED.match(line)
        if m:
            red.append(
                {
                    "stem": f"{m[1]}_{m[2]}{m[3]}_*_{m[4]}{m[5]}",
                    "code": m[1],
                    "session": m[2],
                    "paper": m[4],
                    "variant": m[5],
                    "line": line,
                }
            )
        s = SUMMARY.match(line)
        if s:
            total, covered = int(s[1]), int(s[2])
    impossible = [
        r for r in red if r["code"] == "5070" and (r["session"] == "m" or r["variant"] == "3")
    ]
    real = [r for r in red if r not in impossible]
    by_code = collections.Counter(r["code"] for r in real)
    return {
        "components": total,
        "covered": covered,
        "red_raw": len(red),
        "impossible_red": len(impossible),
        "real_red": len(real),
        "real_red_by_subject": dict(by_code),
        "real_red_stems": sorted(r["stem"] for r in real),
        "impossible_ok": len(impossible) == expect,
    }


def gates_ok(out: dict, invalid: int) -> bool:
    """All gates green: ingest dry run invalid=0, nothing newly red, provenance ok, impossible count, scan ran."""
    return (
        invalid == 0
        and not out["newly_red"]
        and out["provenance"]["exit"] == 0
        and out["coverage_after"]["impossible_ok"]
        and out["scan"]["scan_ran"]
    )


def gates_line(ok: bool, scan_hits: int) -> str:
    """The final `GATES:` line (scan hits do not turn the gates red; they need a disposition)."""
    note = f" (scan: {scan_hits} hits need an Opus disposition before merge)" if scan_hits else ""
    return "GATES: " + (("OK" + note) if ok else "RED (see place-report.json)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--schemes", type=Path, required=True)
    ap.add_argument("--repo", type=Path, required=True)
    ap.add_argument("--report", type=Path)
    ap.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="pipeline workspace (default: splicelib.WORKSPACE)",
    )
    ap.add_argument(
        "--pdf-dir",
        type=Path,
        default=None,
        help="QP + MS PDFs for provenance; default <workspace>/pdfs",
    )
    ap.add_argument(
        "--ms-pdf-dir",
        type=Path,
        default=None,
        help="MS PDFs for the scan's PDF-side rules; default <workspace>/ms-in",
    )
    ap.add_argument(
        "--sources", type=Path, default=None, help="source map; default <workspace>/sources.json"
    )
    ap.add_argument(
        "--python",
        default=sys.executable,
        help="interpreter for the repo scripts (default: this one)",
    )
    ap.add_argument(
        "--coverage-subject",
        action="append",
        default=None,
        metavar="CODE[:P,P]",
        help=f"corpus_coverage -s, repeatable (default {' '.join(DEFAULT_COV_SUBJECTS)})",
    )
    ap.add_argument(
        "--from-year", default="2023", help="corpus_coverage --from-year (default 2023)"
    )
    ap.add_argument("--through", default="s26", help="corpus_coverage --through (default s26)")
    ap.add_argument(
        "--expect-impossible",
        type=int,
        default=None,
        help="impossible 5070 components the coverage run must report (default 33 when the coverage "
        "grid covers 5070, else 0)",
    )
    ap.add_argument(
        "--subject",
        action="append",
        default=None,
        metavar="CODE",
        help="corpus_pdf_provenance -s, repeatable (default: 0610, 5070 and the codes of the placed schemes)",
    )
    ap.add_argument("--parser-sha")
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    global PYTHON, COV_ARGS, EXPECT_IMPOSSIBLE
    PYTHON = args.python
    cov_subjects = args.coverage_subject or DEFAULT_COV_SUBJECTS
    COV_ARGS = [a for spec in cov_subjects for a in ("-s", spec)] + [
        "--from-year",
        str(args.from_year),
        "--through",
        args.through,
    ]
    if args.expect_impossible is not None:
        EXPECT_IMPOSSIBLE = args.expect_impossible
    else:
        # The 33 impossible rows are 5070 components; any grid that covers 5070 expects them.
        covers_5070 = any(spec.split(":")[0] == "5070" for spec in cov_subjects)
        EXPECT_IMPOSSIBLE = DEFAULT_EXPECT_IMPOSSIBLE if covers_5070 else 0
    ws = sl.Workspace(args.workspace)
    args.pdf_dir = args.pdf_dir or ws.pdfs
    args.ms_pdf_dir = args.ms_pdf_dir or ws.ms_in
    args.sources = args.sources or ws.sources
    repo = args.repo.resolve()
    for name in (
        "schemes",
        "report",
        "pdf_dir",
        "ms_pdf_dir",
        "sources",
    ):  # absolute: subprocesses run in the repo
        if getattr(args, name) is not None:
            setattr(args, name, getattr(args, name).resolve())
    schemes = sorted(args.schemes.glob("*.json"))
    if not schemes:
        raise SystemExit("no schemes in --schemes")
    report_path = args.report or args.schemes.parent / "assemble-report.json"
    report = (
        json.loads(report_path.read_text())
        if report_path.exists()
        else {"stems": [], "ai_read_prompt": {}}
    )
    methods = {r["stem"]: r.get("method") for r in report["stems"]}
    parser_sha = args.parser_sha or report.get("parser_head")
    if not parser_sha:
        raise SystemExit("--parser-sha needed (no parser_head in the assemble report)")
    date = (
        args.date or subprocess.run(["date", "+%F"], capture_output=True, text=True).stdout.strip()
    )
    pv = report.get("ai_read_prompt", {}).get("prompt_version")
    out: dict = {"repo": str(repo), "schemes": len(schemes), "parser_sha": parser_sha}

    # preconditions: nothing unlisted in the corpus, tree free of other mark-scheme changes
    corpus = repo / "corpus"
    listed = set(json.loads((corpus / "manifest.json").read_text())["file_sha256"])
    unlisted = sorted({p.name for p in (corpus / "mark-schemes").glob("*.json")} - listed)
    if unlisted:
        raise SystemExit(
            f"corpus has {len(unlisted)} unlisted scheme files already (e.g. {unlisted[:3]}); clean the tree first"
        )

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
        post = (
            [f"ai_read_splice:{pv}", "l8r_overlay:l8r-overlay-1"]
            if method == "ai_read" and pv
            else (["l8r_overlay:l8r-overlay-1"] if method == "ai_read" else [])
        )
        code = (
            "from pathlib import Path; from scripts.sync_scheme_manifest import sync; "
            f"print(len(sync(Path('corpus'), parser_sha={parser_sha!r}, method={method!r}, added_on={date!r}, postprocess={post!r})))"
        )
        p = run(repo, ["python", "-c", code], check=True)
        added[method] = int(p.stdout.strip().splitlines()[-1])
    out["manifest_added"] = added

    # Never narrower than the L8 run: 0610 and 5070 always, plus every placed code.
    codes = args.subject or sorted(DEFAULT_PROV_SUBJECTS | {f.name.split("_")[0] for f in schemes})
    prov_subjects = [a for c in codes for a in ("-s", c)]
    p = run(
        repo,
        [
            "python",
            "scripts/corpus_pdf_provenance.py",
            *prov_subjects,
            "--from-schemes",
            "--pdf-dir",
            str(args.pdf_dir),
            "--sources",
            str(args.sources),
        ],
    )
    out["provenance"] = {
        "exit": p.returncode,
        "tail": (p.stdout + p.stderr).strip().splitlines()[-3:],
    }
    if p.returncode != 0:
        print("PROVENANCE FAILED:\n" + (p.stdout + p.stderr)[-1200:], file=sys.stderr)

    # gates
    scan_json = args.schemes.parent / "scan.json"
    names = [str(corpus / "mark-schemes" / f.name) for f in schemes]
    p = run(
        repo,
        [
            "python",
            "scripts/scheme_defect_scan.py",
            *names,
            "--pdf-dir",
            str(args.ms_pdf_dir),
            "--json",
            str(scan_json),
        ],
    )
    scan_text = p.stdout + p.stderr
    (args.schemes.parent / "scan.out").write_text(scan_text)
    hits = json.loads(scan_json.read_text()) if scan_json.exists() else []
    hl = hits if isinstance(hits, list) else hits.get("hits", [])
    by_stem: dict = collections.defaultdict(list)
    for h in hl:
        by_stem[h.get("stem") or Path(h.get("path", "?")).stem].append(
            h.get("rule") or h.get("label") or "?"
        )
    out["scan"] = {
        "exit": p.returncode,
        "scan_ran": scan_json.exists(),
        "hits": len(hl),
        "schemes_with_hits": len(by_stem),
        "by_stem": {k: dict(collections.Counter(v)) for k, v in sorted(by_stem.items())},
    }

    p = run(repo, ["python", "scripts/ingest_scheme_corpus.py", "--dry-run"])
    line = [l for l in (p.stdout + p.stderr).splitlines() if l.startswith("planned=")]
    out["ingest_dry_run"] = {
        "exit": p.returncode,
        "line": line[-1] if line else (p.stdout + p.stderr)[-300:],
    }
    invalid = int(re.search(r"invalid=(\d+)", line[-1]).group(1)) if line else -1

    out["coverage_after"] = cov_after = coverage(repo)
    before, after = set(cov_before["real_red_stems"]), set(cov_after["real_red_stems"])
    out["newly_covered"] = sorted(before - after)
    out["newly_red"] = sorted(after - before)
    (args.schemes.parent / "place-report.json").write_text(json.dumps(out, indent=1))

    ok = gates_ok(out, invalid)
    print("=" * 72)
    print(f"placed {len(schemes)} schemes into {repo}  (manifest additions: {added})")
    print(
        f"scan:     {out['scan']['hits']} hits in {out['scan']['schemes_with_hits']} schemes (exit {out['scan']['exit']})"
    )
    for s, d in out["scan"]["by_stem"].items():
        print(f"            {s}: {d}")
    print(f"ingest:   {out['ingest_dry_run']['line']}")
    print(
        f"coverage: grid {cov_before['components']} comps; covered {cov_before['covered']} -> {cov_after['covered']}"
    )
    print(
        f"          real red {cov_before['real_red']} -> {cov_after['real_red']}  "
        f"(impossible 5070 filtered: {cov_before['impossible_red']} -> {cov_after['impossible_red']}, expect {EXPECT_IMPOSSIBLE})"
    )
    print(f"          real red by subject after: {cov_after['real_red_by_subject']}")
    print(
        f"          newly covered: {len(out['newly_covered'])}  newly red: {len(out['newly_red'])}"
    )
    print(gates_line(ok, out["scan"]["hits"]))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
