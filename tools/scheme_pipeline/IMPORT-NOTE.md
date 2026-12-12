# Raw import — do not merge as-is

Verbatim copy of the local mark-scheme pipeline tooling (previously only on the owner's machine under
`~/.cache/lemely-synth/scratch/`). Paths are hard-coded to that machine. The Duet ingestion run (task T0.1)
ports these into `scripts/scheme_pipeline/` with repo-relative / CLI paths and identical behaviour.

- `assemble.py`, `splicelib.py`, `place.py`, `run_det.py`, `prefetch.py`, `build_window.py`, `build_status.py`, `staleness.py`, `README.md` — det + overlays -> schemes -> corpus placement + gates.
- `leafdiff.py`, `final.sh` — post-assemble check (NOT COMPLETE stems, multi-mark single points).
- `verify/` — page-image verifier packets (`make_packets.py`, `packetlib.py`, `bp_base.py`), `check_verdicts.py`, `scheme_defect_scan.py`, `score_verifier.py`, `V-BRIEF.md`.
- `briefs/` — worker briefs that produced verified schemes (overlay, placement, verifier).
- `overlay-examples/` — real `l8r-overlay-1` files.
