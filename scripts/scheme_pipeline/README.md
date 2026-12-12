# Scheme pipeline: det parse + overlays -> verified corpus schemes (offline, no model calls)

Ported from the owner's local `l8r` tooling (branch `tools/scheme-pipeline-import`, 9ba003a24) with every
machine path replaced by a workspace, CLI arguments or repo-relative paths. Behaviour is unchanged: the
`l8r-overlay-1` format, `validate_leaf`, the blocked kinds, the S-f hold, the coverage filter and the
`GATES:` line are as they were. `leafdiff.py --multi-mark` is new (see below), and since the follow-up port
`validate_leaf` and the blocked kind `no_marking_points` also reject a written-answer leaf with no answer points.

Run everything from the repo root with the repo venv:

    source .venv/bin/activate
    export PYTHONPATH=$PWD

No tool here calls a model, the web or a database. `--ai-run` only reads saved AI-read run directories;
never run `scripts/run_ai_read.py` live or `parse-mark-schemes --use-llm` for this pipeline: where the det
parser refuses a cell, read the printed page and write an overlay entry instead.

## Workspace

Every working file sits under one directory: `--workspace DIR` on each tool, else
`$SCHEME_PIPELINE_WORKSPACE`, else `Sources/scheme_pipeline/` (gitignored, so PDFs are never committed).

    ms-in/<stem>.pdf           mark-scheme PDFs for the det run and the scan's PDF-side rules
    det-run/                   run_det.py: <stem>.json (fully parsed), <stem>.refusals.json, results.jsonl
    overlays/<stem>.json       l8r-overlay-1 overlays (one file per stem) and guidance.json
    cache/partial/<stem>.json  partial det trees of stems with refusals (keyed on PDF sha + parser git head)
    pdfs/  sources.json        QP + MS PDFs and their source map for place.py's provenance step

Each tool also takes the individual directories (`--det-run`, `--pdf-dir`, `--overlays`, ...).
The in-window year for `--stems in-window` is 2023 (`--window-from` on assemble.py, or
`$SCHEME_PIPELINE_WINDOW_FROM`).

## The steps

1. Det run (resumes; `--scope` is repeatable, default the L8 scope 0610 P3/4/6 + 5070 P2/4):
   `python scripts/scheme_pipeline/run_det.py 4 --scope 0620:2,4,6`
   Optional: `prefetch.py in-window 4` fills the partial-tree cache; `build_status.py` and
   `build_window.py` write `cells.jsonl` and `status.md` (refused cells per paper and year).
2. Overlays: for every refused or defective leaf, write an entry in `overlays/<stem>.json`
   (format: `overlay-examples/0610_m21_ms_32.json`; rules: `briefs/`). `staleness.py` reports whether
   each entry still fits the current det output.
3. Assemble (det + overlays -> one scheme per complete stem):
   `python scripts/scheme_pipeline/assemble.py --stems a,b,c --out run1`
   -> `run1/schemes/<stem>.json` (complete stems only) and `run1/assemble-report.json` (per stem: status,
   overlays applied / FAILED (why, changed fields) / held for doubt, S-f held-back leaves, every blocking cell).
4. Leaf checks: `python scripts/scheme_pipeline/leafdiff.py --multi-mark run1/schemes/*.json` lists every
   leaf worth 2+ marks stored as a single point (exit 1 on any hit); `leafdiff.py OLD.json NEW.json` diffs
   two versions of a scheme. Repeat 2-4 until 0 BLOCKED and every multi-mark hit is fixed or justified.
5. Verify (a different thread): `python -I scripts/scheme_pipeline/verify/make_packets.py run1/schemes/<stem>.json
   --pdf <ms.pdf> [--qp <qp.pdf>] --out <packet dir>`, then the verifier follows `verify/V-BRIEF.md` and
   finishes with the packet's `check_verdicts.py`.
6. Place + gates into a branch off origin/develop (integrator only):
   `python scripts/scheme_pipeline/place.py --schemes run1/schemes --repo $PWD --coverage-subject 0620:2,4,6
   --from-year 2023 --through s26 2>&1 | tail -30`
   -> copies to `corpus/mark-schemes/`, manifest (`ai_read` method for any scheme with an AI-read or overlay
   leaf, else `det`), QP/MS provenance, scan (hits per scheme), ingest dry run (invalid must be 0), coverage
   before/after. Also writes `run1/place-report.json`, `run1/scan.json`. The last line is `GATES: OK` or
   `GATES: RED`. Without `--coverage-subject` it uses the L8 grid (0610 + 5070, 2023..s26). Since #511
   corpus_coverage.py no longer lists the impossible 5070 components (Feb/Mar, variant 3), so
   `--expect-impossible` defaults to 0; the L8 run, on a checkout before #511, used 33.
   Provenance always checks 0610 and 5070 plus the codes of the placed schemes (or `--subject`).
7. `scripts/scheme_pipeline/final.sh` runs the targeted regression tests (needs `LEMELY_DATABASE__URL`
   pointing at your own `lemely_test_*` database).

Read what is left: `python3 -c "import json;d=json.load(open('run1/assemble-report.json'));[print(r['stem'],[(b['kind'],b.get('question_id',b.get('count'))) for b in r['blocked']]) for r in d['stems'] if r['status']!='complete']"`

## Flags that matter (assemble.py)
- `--doubt apply` (default `hold`): overlay entries with status doubt are HELD by default; held entries block their stem (`overlay_doubt_held`). Apply only after an independent check rules on them.
- `--release-held`: S-f (review-483c). Leaves from the AI read or an overlay whose scoring_rule has a penalty node, or whose notes match `each additional|in combination|only once|not in combination`, are held back (stem blocked `held_back_S-f`) until the one-leaf marker proof passes; then re-run with this flag.
- `--accept-changed-base`: apply an overlay although its base leaf sha changed (still validated: Question model, attainable == marks, the entry's tests). Default is loud failure (`base_changed`, `base_unavailable` when the cell has no accepted AI leaf, `base_present_unexpected` when a create-overlay's leaf now exists). A failed overlay blocks its stem (`overlay_failed`) because it existed to fix a known defect; `--allow-failed-overlays` overrides.
- `--require-precheck-ok`: a pending (unmerged) pre-check blocks an AI-read cell; `wrong` and `unsure` always block. Only relevant with `--ai-run`.
- `--stems`: `in-window`, `in-window-parsed`, `all` (from `det-run/results.jsonl`), `a,b,c` or `@file`. `--no-overlays` to see the det output alone.

Blocked kinds in the report: `refused_not_accepted`, `precheck_flagged`, `precheck_pending`, `parent_missing`,
`held_back_S-f`, `overlay_failed`, `overlay_doubt_held`, `no_marking_points`, `reconcile_failed`, `assemble_error`.

`no_marking_points`: a leaf with marks, no answer points and no other marking content (an MCQ letter, level
descriptors, indicative content, drawing criteria or plot requirements), whose type is not `mcq`,
`levels_based`, `indicative_content`, `diagram` or `graph_draw`. It blocks the stem whatever the leaf's
origin, det included, and is listed under `no_points` in the stem report. An overlay that writes such a leaf
fails as `invalid`. In a written-answer leaf, an answer described only in notes (a drawn formula, say) is
still no marking point: write the printed marking points as answer points.

## Notes
- The partial-tree cache is keyed on PDF sha and parser git head; a different parser head recomputes it (`prefetch.py` logs are noisy: `grep -E '^(done|FAIL)'`).
- place.py refuses to overwrite a different scheme file, refuses a corpus with unlisted scheme files, and is idempotent. Nothing is committed or pushed.
- PDFs for provenance: `--pdf-dir` (default `<workspace>/pdfs`, QP + MS) and `--sources` (default `<workspace>/sources.json`); a stem missing there makes the provenance step fail loudly.
- The verifier packets load the repo's `scripts/scheme_defect_scan.py` (the raw import carried a byte-identical copy).
- `briefs/` holds the historical worker briefs; see `briefs/README.md`.
