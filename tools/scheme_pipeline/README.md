# l8r splice tooling: det + AI read + overlays -> corpus (offline, no model calls)

All commands: `cd /home/sico/.cache/lemely-synth/scratch/l8r/s/tools`, venv on PATH, `PYTHONPATH` = a tree that holds the det parser
and `ai_read` of the run (the integration worktree `/home/sico/Code/Lemely/.claude/worktrees/l8s`, `eccff4303`).
`export PATH=/home/sico/Code/Lemely/.venv/bin:$PATH PYTHONPATH=/home/sico/Code/Lemely/.claude/worktrees/l8s`

## When the AI read lands: 3 commands

1. Assemble (det run + AI read run dir(s) + overlays -> one scheme per complete stem):
   `python assemble.py --stems in-window --out run1 --ai-run <AI run dir, or a parent holding several> 2>/dev/null | grep -v '^20'`
   -> `run1/schemes/<stem>.json` (complete stems only) and `run1/assemble-report.json` (per stem: status, ai cells used,
   overlays applied / FAILED (why, changed fields) / held for doubt, S-f held-back leaves, and every blocking cell).
2. Place + gates into a fresh worktree off origin/develop (`git fetch origin && git worktree add .claude/worktrees/<lane> -b <branch> origin/develop`):
   `python place.py --schemes run1/schemes --repo /home/sico/Code/Lemely/.claude/worktrees/<lane> 2>&1 | grep -v '^20' | tail -30`
   -> copies to `corpus/mark-schemes/`, manifest (`ai_read` method for any scheme with an AI-read or overlay leaf, else `det`),
   QP/MS provenance, scan (hits per scheme), ingest dry run (invalid must be 0), coverage before/after with the 33 impossible 5070 components filtered.
   Also writes `run1/place-report.json`, `run1/scan.json`.
3. Read what is left: `python3 -c "import json;d=json.load(open('run1/assemble-report.json'));[print(r['stem'],[(b['kind'],b.get('question_id',b.get('count'))) for b in r['blocked']]) for r in d['stems'] if r['status']!='complete']"`
   and `python staleness.py` for the overlay fit. Then the lead commits (signed) on the content branch: `git add corpus lemely/data`.

## Flags that matter (assemble.py)
- `--doubt apply` (default `hold`): overlay entries with status doubt (19 of 58) are HELD by default; VERIFIED.md says an independent Opus check is still pending. Held entries block their stem (`overlay_doubt_held`). Apply only after that ruling.
- `--release-held`: S-f (review-483c). Leaves from the AI read or an overlay whose scoring_rule has a penalty node, or whose notes match `each additional|in combination|only once|not in combination`, are held back (stem blocked `held_back_S-f`) until the one-leaf marker proof passes; then re-run with this flag.
- `--accept-changed-base`: apply an overlay although its base leaf sha changed (still validated: Question model, attainable == marks, the entry's tests). Default is loud failure (`base_changed`, `base_unavailable` when the cell has no accepted AI leaf, `base_present_unexpected` when a create-overlay's leaf now exists). A failed overlay blocks its stem (`overlay_failed`) because it existed to fix a known defect; `--allow-failed-overlays` overrides.
- `--require-precheck-ok`: a pending (unmerged) Opus pre-check blocks the AI cell; `wrong` and `unsure` always block. Merge the pre-check first with `run_ai_read.py --merge-precheck`.
- `--stems`: `in-window` (103), `in-window-parsed` (15), `all` (218), `a,b,c` or `@file`. `--no-overlays` to see the AI read alone.

## Notes
- `cache/partial/<stem>.json`: partial det trees (parse_with_refusals, about 3 s each) for the 88 in-window stems with refusals, keyed on PDF sha and parser git head; a different parser head recomputes them (`python prefetch.py in-window 4 > prefetch.log`, the log is noisy: `grep -E '^(done|FAIL)'`).
- place.py refuses to overwrite a different scheme file, refuses a corpus with unlisted scheme files, and is idempotent. Nothing is committed or pushed.
- `smoke/` = the 15 fully parsed in-window schemes placed into a throwaway worktree (removed). `aitest/`, `aitest2/` = assemble runs against the OLD ai-read-3 runs (`l8/splice/runs`) to exercise the AI path, never placed.
- PDFs for provenance: `--pdf-dir` default `l8/splice/pdfs` (all 436 QP+MS), `--sources` `l8/splice/sources.json`; a stem missing there makes the provenance step fail loudly.
