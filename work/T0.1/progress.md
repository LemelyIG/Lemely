# T0.1 progress: port tools/scheme_pipeline -> scripts/scheme_pipeline

- [x] Read import branch (9ba003a24) and IMPORT-NOTE.md
- [x] verify/scheme_defect_scan.py is byte-identical to develop's scripts/scheme_defect_scan.py: not duplicated, packets load the repo copy
- [x] Paths: splicelib.Workspace (default Sources/scheme_pipeline, gitignored; $SCHEME_PIPELINE_WORKSPACE; --workspace on every tool); no /home/sico left
- [x] place.py: --python, --coverage-subject/--from-year/--through/--expect-impossible, --subject (defaults = the L8 run's)
- [x] leafdiff.py: diff mode unchanged; new --multi-mark check (2+ mark leaf with one point)
- [x] ruff clean (per-file-ignores for the frozen tooling), ruff format
- [x] Smoke test tests/test_scheme_pipeline_smoke.py: 7 passed (det round trip byte-identical, overlays, base_changed, doubt hold, S-f hold, validate_leaf, refused cell filled by a create overlay, multi-mark, GATES line)
- [x] Parity: raw import assemble.py vs ported, 5 stems x 3 flag sets: stem reports, summaries and scheme files identical (only log timestamps differ)
- [ ] pre-commit --all-files, PR, review, merge
