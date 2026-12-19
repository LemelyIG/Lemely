"""Fill <workspace>/cache/partial for every stem with refusals (offline, ~3 s each, 4 workers).

Usage: PYTHONPATH=. python scripts/scheme_pipeline/prefetch.py SPEC [WORKERS] [--workspace DIR]
(SPEC: in-window | all | a,b,c | @file)
"""

import argparse
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import splicelib as sl


def one(stem, ws_root=None):
    ws = sl.Workspace(ws_root)
    try:
        p = sl.load_partial(stem, ws.det_run, ws.ms_in, cache_dir=ws.partial_cache)
        return stem, len(p["refusals"]), None
    except Exception as e:
        return stem, -1, f"{type(e).__name__}: {str(e)[:200]}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("spec", nargs="?", default="in-window")
    ap.add_argument("workers", nargs="?", type=int, default=4)
    ap.add_argument("--workspace", type=Path, default=None)
    a = ap.parse_args()
    ws = sl.Workspace(a.workspace)
    stems = sl.resolve_stems(a.spec, ws.det_run)
    with ProcessPoolExecutor(a.workers) as ex:
        bad = 0
        for stem, n, err in ex.map(partial(one, ws_root=ws.root), stems):
            if err:
                bad += 1
                print("FAIL", stem, err, flush=True)
        print("done", len(stems), "stems,", bad, "failures", flush=True)
