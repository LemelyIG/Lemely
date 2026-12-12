"""Fill tools/cache/partial for every stem with refusals (offline, ~3 s each, 4 workers).
Usage: prefetch.py SPEC [WORKERS]   (SPEC: in-window | all | a,b,c | @file)"""
import sys
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0, "/home/sico/.cache/lemely-synth/scratch/l8r/s/tools")
import splicelib as sl

def one(stem):
    try:
        p = sl.load_partial(stem)
        return stem, len(p["refusals"]), None
    except Exception as e:  # noqa: BLE001
        return stem, -1, f"{type(e).__name__}: {str(e)[:200]}"

if __name__ == "__main__":
    stems = sl.resolve_stems(sys.argv[1] if len(sys.argv) > 1 else "in-window")
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    with ProcessPoolExecutor(workers) as ex:
        bad = 0
        for stem, n, err in ex.map(one, stems):
            if err:
                bad += 1
                print("FAIL", stem, err, flush=True)
        print("done", len(stems), "stems,", bad, "failures", flush=True)
