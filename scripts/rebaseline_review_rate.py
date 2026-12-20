#!/usr/bin/env python3
"""Re-derive the review-rate baseline from repeated bypass runs, DA33's method (#280).

Offline: it reads golden-run result files that ``lemely measure-accuracy`` already
saved (``manifest`` plus ``eval_records``) and makes no model call. The paid part,
the runs themselves, is the operator's:

    RUNS=BUILD/accuracy-runs/<label>
    for i in 01 02 03 04 05 06 07 08 09 10; do
      lemely measure-accuracy --cache-mode bypass --results-dir "$RUNS/repeat-$i"
    done
    python scripts/rebaseline_review_rate.py "$RUNS"/repeat-*/*.json --out "$RUNS"

Give each repeat its own ``--results-dir``: ``save_result`` names a file by date
and short SHA, so ten repeats in one directory overwrite each other.

The runs must be comparable, or pooling them is invalid, so it refuses (exit 2)
unless every run is a dev-split, ``cache_mode=bypass`` run at the same git SHA,
params fingerprint, corpus digest, prompt versions and models, with the same
leaf count, ``review_rate_total == review_rate_signal``, distinct run ids, and at
least ``--min-repeats`` of them (DA33: ten, run once and all used, never re-run
to chase a tighter number).

What it computes, as DA33 did for the 101/310 of ``aa-floor-2026-08-23-a``:

- each run's ``review_rate`` (:func:`lemely.eval.analyses.review_rate`);
- the pooled flagged-leaf count over leaf-repeats;
- the 95th percentile of the beta-binomial predictive distribution of ONE new
  run's flagged-leaf count, Jeffreys Beta(1/2, 1/2) prior updated on the pool,
  truncated DOWN to 4 dp: the value for ``review_rate_last_merged``. A
  predictive bound, not a confidence interval on the mean: the gate judges
  one run.

It writes two files into ``--out``: ``restatement.json`` (the derivation and its
checks) and ``review-rate-baseline.json`` (a proposed replacement for
``BUILD/review-rate-baseline.json``: the pooled rate, the median per-paper p95,
the corpus digest). It changes neither the committed artifact nor
``lemely/runtime/config.py``; the operator reviews both and copies them over.
It never arms the ratchet: DA33 found that arming needs the rate itself to come
down, not a better statistic.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: DA33: ten repeats at one SHA, run once and all used.
DEFAULT_MIN_REPEATS = 10
PREDICTIVE_QUANTILE = 0.95
JEFFREYS_PRIOR = 0.5

# Manifest fields every pooled run must share, or the runs measured different things.
_SHARED_FIELDS = (
    "git_sha",
    "params_fingerprint",
    "corpus_digest",
    "prompt_versions",
    "models_by_task",
)


class NotComparableError(ValueError):
    """The runs cannot be pooled; the message says why."""


@dataclass(frozen=True)
class RunSummary:
    """One saved run's identity and review rate."""

    path: str
    manifest: dict[str, Any]
    n: int
    flagged: int
    review_rate_signal: float
    review_rate_total: float
    per_paper_p95: float

    @property
    def run_id(self) -> str:
        return str(self.manifest.get("run_id"))


def load_run(path: Path) -> RunSummary:
    """Read one ``save_result`` file and compute its review rate from its records."""
    from lemely.eval.analyses import review_rate
    from lemely.eval.records import EvalRecord

    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        manifest = data["manifest"]
        raw_records = data["eval_records"]
    except (KeyError, TypeError) as exc:
        raise NotComparableError(
            f"{path}: not a measure-accuracy result (no manifest or eval_records)"
        ) from exc
    rate = review_rate([EvalRecord.model_validate(r) for r in raw_records])
    n = rate["n"]
    return RunSummary(
        path=str(path),
        manifest=manifest,
        n=n,
        flagged=round(rate["review_rate_total"] * n),
        review_rate_signal=rate["review_rate_signal"],
        review_rate_total=rate["review_rate_total"],
        per_paper_p95=rate["per_paper_p95"],
    )


def check_comparable(runs: list[RunSummary], *, min_repeats: int) -> None:
    """Raise :class:`NotComparableError` unless ``runs`` can be pooled (see module doc)."""
    if len(runs) < min_repeats:
        raise NotComparableError(f"{len(runs)} runs given; DA33 needs at least {min_repeats}")
    for run in runs:
        if run.manifest.get("split") != "dev":
            raise NotComparableError(f"{run.path}: split={run.manifest.get('split')!r}, not 'dev'")
        if run.manifest.get("cache_mode") != "bypass":
            raise NotComparableError(
                f"{run.path}: cache_mode={run.manifest.get('cache_mode')!r}, not 'bypass' "
                "(a cache hit replays a draw instead of making a new one)"
            )
        if run.review_rate_total != run.review_rate_signal:
            raise NotComparableError(
                f"{run.path}: review_rate_total != review_rate_signal; the pooled count "
                "would describe only one of them"
            )
    first = runs[0]
    for name in _SHARED_FIELDS:
        values = {json.dumps(run.manifest.get(name), sort_keys=True) for run in runs}
        if len(values) > 1:
            raise NotComparableError(f"the runs differ in {name}: {sorted(values)}")
    if len({run.n for run in runs}) > 1:
        raise NotComparableError(
            f"the runs differ in leaf count n: {sorted({run.n for run in runs})}"
        )
    if first.n == 0:
        raise NotComparableError("the runs scored no leaves")
    run_ids = [run.run_id for run in runs]
    if len(set(run_ids)) != len(run_ids):
        raise NotComparableError("a run id repeats: the same run was given twice")


def _beta_binomial_pmf(k: int, n: int, a: float, b: float) -> float:
    return math.exp(
        math.lgamma(n + 1)
        - math.lgamma(k + 1)
        - math.lgamma(n - k + 1)
        + math.lgamma(k + a)
        + math.lgamma(n - k + b)
        - math.lgamma(n + a + b)
        - (math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b))
    )


def predictive_upper_bound(
    successes: int, trials: int, n: int, quantile: float = PREDICTIVE_QUANTILE
) -> int:
    """The ``quantile`` of a new run's flagged count out of ``n``, Jeffreys prior.

    Beta-binomial predictive with posterior Beta(successes + 1/2, failures + 1/2).
    """
    if not 0 <= successes <= trials or n < 1:
        raise ValueError(f"bad counts: {successes}/{trials}, n={n}")
    a = successes + JEFFREYS_PRIOR
    b = trials - successes + JEFFREYS_PRIOR
    cumulative = 0.0
    for k in range(n + 1):
        cumulative += _beta_binomial_pmf(k, n, a, b)
        if cumulative >= quantile:
            return k
    return n


def truncate_4dp(value: float) -> float:
    """Truncate DOWN at 4 dp: a ceiling may only ever tighten when rounded."""
    return math.floor(value * 10_000) / 10_000


def restate(runs: list[RunSummary]) -> dict[str, Any]:
    """The DA33 derivation over ``runs`` (already checked comparable)."""
    n = runs[0].n
    rates = [run.review_rate_total for run in runs]
    counts = [run.flagged for run in runs]
    successes, trials = sum(counts), n * len(runs)
    k = predictive_upper_bound(successes, trials, n)
    bound = k / n
    p_hat = successes / trials
    sd = statistics.stdev(rates) if len(rates) > 1 else 0.0
    binomial_sd = math.sqrt(n * p_hat * (1 - p_hat)) / n
    p95s = [run.per_paper_p95 for run in runs]
    return {
        "issue": 280,
        "method": "DA33: 95th percentile of the beta-binomial predictive, Jeffreys prior",
        "derivation_spend_usd": 0.0,
        "git_sha": runs[0].manifest.get("git_sha"),
        "params_fingerprint": runs[0].manifest.get("params_fingerprint"),
        "corpus_digest": runs[0].manifest.get("corpus_digest"),
        "source_runs": [run.path for run in runs],
        "run_ids": [run.run_id for run in runs],
        "n_repeats": len(runs),
        "n_distinct_leaves": n,
        "observed_rates": rates,
        "observed_counts": counts,
        "mean": round(statistics.fmean(rates), 6),
        "sd_between_repeats": round(sd, 6),
        "min": min(rates),
        "max": max(rates),
        "pooled": {"successes": successes, "trials": trials, "p_hat": round(p_hat, 6)},
        "predictive_upper_bound_95": {
            "k": k,
            "rate": round(bound, 6),
            "published_truncated_4dp": truncate_4dp(bound),
            "reading": "an unchanged run exceeds this about 5% of the time",
        },
        "dispersion_check": {
            "observed_sd": round(sd, 6),
            "binomial_sd_at_p_hat": round(binomial_sd, 6),
            "under_dispersed": sd < binomial_sd,
        },
        "observed_runs_exceeding_bound": sum(1 for rate in rates if rate > bound),
        "per_paper_p95_values": p95s,
    }


def proposed_baseline(runs: list[RunSummary], restatement: dict[str, Any]) -> dict[str, Any]:
    """A replacement for ``BUILD/review-rate-baseline.json`` built from the pooled runs.

    Same shape the gate reads (``split`` and a four-key ``review_rate``). The rates
    are the pooled leaf-repeat rate, and ``per_paper_p95`` the median of the runs'
    values: central estimates of the distribution, where the old file held one draw.
    """
    pooled = restatement["pooled"]
    run_ids = sorted(run.run_id for run in runs)
    pooled_id = hashlib.sha256("\n".join(run_ids).encode()).hexdigest()[:12]
    rate = pooled["successes"] / pooled["trials"]
    return {
        "_comment": (
            "Committed review_rate baseline (M0.9 #33), re-derived under #280 by "
            "scripts/rebaseline_review_rate.py from "
            f"{len(runs)} cache-bypass dev-split repeats at one SHA (DA33's method). "
            "review_rate_signal/total are the pooled leaf-repeat rate and per_paper_p95 "
            "the median of the repeats' values; the per-repeat figures and the "
            "predictive bound for review_rate_last_merged are in restatement.json beside "
            "the runs."
        ),
        "computed_at": datetime.now(UTC).date().isoformat(),
        "git_sha": restatement["git_sha"],
        "source_runs": restatement["source_runs"],
        "run_id": f"pooled-{pooled_id}",
        "run_ids": run_ids,
        "corpus_digest": restatement["corpus_digest"],
        "params_fingerprint": restatement["params_fingerprint"],
        "n_repeats": len(runs),
        "split": "dev",
        "review_rate": {
            "n": restatement["n_distinct_leaves"],
            "review_rate_signal": rate,
            "review_rate_total": rate,
            "per_paper_p95": statistics.median(restatement["per_paper_p95_values"]),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Re-derive the review-rate baseline from saved bypass repeats (DA33, #280)."
    )
    parser.add_argument("runs", nargs="+", type=Path, help="saved measure-accuracy result files")
    parser.add_argument(
        "--out", type=Path, required=True, help="directory for restatement.json and the baseline"
    )
    parser.add_argument(
        "--min-repeats",
        type=int,
        default=DEFAULT_MIN_REPEATS,
        metavar="N",
        help=f"refuse fewer runs than this (default {DEFAULT_MIN_REPEATS}, DA33)",
    )
    args = parser.parse_args(argv)

    try:
        runs = [load_run(path) for path in args.runs]
        check_comparable(runs, min_repeats=args.min_repeats)
    except NotComparableError as exc:
        print(f"rebaseline_review_rate: refusing: {exc}", file=sys.stderr)
        return 2

    restatement = restate(runs)
    baseline = proposed_baseline(runs, restatement)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "restatement.json").write_text(
        json.dumps(restatement, indent=2) + "\n", encoding="utf-8"
    )
    (args.out / "review-rate-baseline.json").write_text(
        json.dumps(baseline, indent=2) + "\n", encoding="utf-8"
    )
    bound = restatement["predictive_upper_bound_95"]
    print(
        f"{len(runs)} repeats, pooled {restatement['pooled']['successes']}/"
        f"{restatement['pooled']['trials']} leaf-repeats, mean {restatement['mean']:.4f}"
    )
    print(
        f"review_rate_last_merged = {bound['published_truncated_4dp']} "
        f"(95th percentile of the predictive, k={bound['k']} of {restatement['n_distinct_leaves']})"
    )
    print(f"wrote {args.out / 'restatement.json'} and {args.out / 'review-rate-baseline.json'}")
    print("Review both, then copy the baseline over BUILD/review-rate-baseline.json and set")
    print("review_rate_last_merged in lemely/runtime/config.py. The ratchet stays unarmed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
