#!/usr/bin/env python3
r"""M-ALL smoke run: the legacy reader and the label reader on synthetic all-MCQ scans.

    run_smoke.py run --mode fake --data DIR --out DIR      # free dry run, fake provider
    run_smoke.py run --mode live --data DIR --out DIR --ledger-start 2.80517607 \
        --ceiling 4.30517607 --confirm-live-spend 2.10      # PAID, needs ANTHROPIC_API_KEY
    run_smoke.py report --out DIR                           # write report.md from a run

``DIR`` for ``--data`` holds ``<stem>.pdf`` per paper and ``truth.jsonl`` (``make_synthetic.py``).
Each paper is read by both paths, strictly one after the other. The legacy path is production
routing for an all-MCQ scheme. The label path is the same extraction with
``orchestrate.all_multiple_choice`` patched to False, in this script only, so the label binder
runs on a scheme production would send to the legacy reader.

Spend is bounded twice: production's ledger ceiling, and ``SmokeGuardClient`` (see ``guard.py``),
which refuses an attempt whose worst case could reach the ceiling. The ledger is a COPY of the
shared one, in ``--out``; the shared ledger is read once and never written. A live run is made
once: a failed paper is recorded, never retried.

Keys: ``ANTHROPIC_API_KEY`` is read from the environment, never printed or written. A live
run starts from a wrapper that exports it from ``~/.config/lemely/anthropic_key``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn
from unittest.mock import patch

from pydantic import SecretStr

from lemely.core.loose_schemas import MarkScheme
from lemely.io.answer_extraction import GeminiAnswerExtractor
from lemely.io.binding import orchestrate
from lemely.io.cost_ledger import CostLedger
from lemely.io.gemini import process_call_records, record_calls
from lemely.runtime.config import PathsSettings, load_settings
from lemely.runtime.errors import CostCeilingError
from scripts.mall_smoke import score
from scripts.mall_smoke.fake_reader import FakeReader, Noise
from scripts.mall_smoke.guard import SmokeGuardClient

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from lemely.core.schemas import ExtractedAnswers
    from lemely.runtime.config import Settings

REPO = Path(__file__).resolve().parents[2]
SHARED_LEDGER = REPO / "outputs" / "gemini_spend.json"
#: Room above the ledger reading that the DEFAULT ceiling leaves (the original 12-paper budget).
DEFAULT_ROOM_USD = 1.50
#: The highest cumulative ledger reading a ceiling may be (user decision, 2026-12-04: raised from
#: $4.30517607 to $40.0 for the continued run; the guard still reserves every attempt's worst case).
MAX_CEILING_USD = 40.0
#: ``--confirm-live-spend`` must repeat the approved ceiling.
APPROVED_HARD_CAP_USD = 40.0
PATHS = ("legacy", "label")
#: Consecutive failed papers after which a run stops, so a bad key is not paid for twenty times.
MAX_CONSECUTIVE_FAILURES = 3


class _NoGemini:
    """The Gemini SDK client slot: any use is a bug, since this run is Claude only."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"smoke run tried to use the Gemini client ({name})")


def scheme_path(stem: str) -> Path:
    """``corpus/mark-schemes`` file for a paper stem such as ``0625_s23_22``."""
    code, session, variant = stem.split("_")
    return REPO / "corpus" / "mark-schemes" / f"{code}_{session}_ms_{variant}.json"


def load_scheme(stem: str) -> MarkScheme:
    return MarkScheme.model_validate(json.loads(scheme_path(stem).read_text(encoding="utf-8")))


def label_path_patch() -> AbstractContextManager[object]:
    """Send an all-MCQ scheme to the label binder (``binder_for`` and ``run_binding``)."""
    return patch.object(orchestrate, "all_multiple_choice", lambda _scheme: False)


def build_settings(out: Path, ceiling: float, *, live: bool) -> Settings:
    base = load_settings(toml_path=None, cwd=out)
    # Concurrency 1 everywhere this run controls: re-reads and page uploads one at a time.
    # max_retries=0: a transient failure is not re-sent. The guard would reserve a retry like any
    # attempt, but a failed attempt with no usage is charged its whole reservation, so retries
    # would burn the budget on phantom charges.
    gemini = base.gemini.model_copy(
        update={
            "total_usd_ceiling": ceiling,
            "reread_concurrency": 1,
            "upload_concurrency": 1,
            "max_retries": 0,
        }
    )
    update: dict[str, Any] = {
        "gemini": gemini,
        "paths": PathsSettings(cache_dir=out / "cache", output_dir=out / "outputs"),
    }
    if not live:
        update["anthropic_api_key"] = SecretStr("fake")
    return base.model_copy(update=update)


def reads_are_in_turn(settings: Settings) -> bool:
    """True when the label binder makes its two reads one after the other (shared Claude cache)."""
    binding = settings.binding
    return orchestrate._reads_share_a_claude_cache(
        settings, binding.read_model, orchestrate.second_read_model(binding)
    )


def run_one(
    client: SmokeGuardClient, scan: Path, scheme: MarkScheme
) -> tuple[ExtractedAnswers | None, str | None, bool]:
    """One extraction: the result, or the error text, and whether the run must stop."""
    try:
        return GeminiAnswerExtractor(client)(scan, scheme), None, False
    except CostCeilingError as exc:
        return None, f"CostCeilingError: {exc}", True
    except Exception as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:300]}", False


def failed_checks(result: object | None) -> list[dict[str, Any]]:
    """The binding gate's failed checks on ``result``: why a paper was held or flagged."""
    binding = getattr(result, "binding", None)
    return [
        {"id": c.id, "scope": c.scope, "question_ids": list(c.question_ids), "detail": c.detail}
        for c in getattr(binding, "checks", [])
        if not c.passed
    ]


def _append(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def cmd_run(args: argparse.Namespace) -> int:
    live = args.mode == "live"
    out = Path(args.out).resolve()
    if live:
        if args.confirm_live_spend != APPROVED_HARD_CAP_USD:
            print(f"live run needs --confirm-live-spend {APPROVED_HARD_CAP_USD}", file=sys.stderr)
            return 2
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print("ANTHROPIC_API_KEY is not set (start from the wrapper script)", file=sys.stderr)
            return 2
        if out.exists() and any(out.iterdir()) and not args.resume:
            print(
                f"{out} is not empty: a live run is made once, never over a previous one",
                file=sys.stderr,
            )
            return 2
    if args.ceiling > MAX_CEILING_USD + 1e-9:
        print(
            f"ceiling ${args.ceiling:.4f} is over the approved ${MAX_CEILING_USD} cap",
            file=sys.stderr,
        )
        return 2
    resume_files = (out / "meta.json", out / "runs.jsonl", out / "results.jsonl")
    ledger_file = out / "ledger" / "gemini_spend.json"
    if args.resume and not all(f.exists() for f in (*resume_files, ledger_file)):
        print(f"--resume needs a previous run in {out}", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)

    data = Path(args.data).resolve()
    truth = score.load_truth(data / "truth.jsonl")
    # --only keeps the order given (the paid run goes 16-page papers first); else sorted.
    stems = list(args.only) if args.only else sorted(truth)
    paths = tuple(args.paths)

    # The ledger is a copy: seeded at the reading the ceiling is set from. A resumed run keeps the
    # copy as the earlier part left it. The shared file is written only under --mirror-ledger.
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    ledger = CostLedger(ledger_file)
    if args.resume:
        old_meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
        smoke_start_usd = float(old_meta["ledger_start_usd"])
        guard_start_usd = ledger.total()
        earlier = [json.loads(x) for x in (out / "runs.jsonl").read_text("utf-8").splitlines() if x]
        # A pair that was run is finished, failed or not (never retried); a skipped one is not.
        done = {(r["paper_id"], r["path"]) for r in earlier if "not_run" not in r}
    else:
        ledger.add(args.ledger_start, thresholds=[])
        smoke_start_usd = guard_start_usd = args.ledger_start
        done = set()
    mirror = CostLedger(SHARED_LEDGER) if args.mirror_ledger else None
    mirrored_usd = 0.0
    settings = build_settings(out, args.ceiling, live=live)
    in_turn = reads_are_in_turn(settings)
    if live and not in_turn:
        # The label binder would send its two reads at the same time: not concurrency 1.
        print("the label binder's two reads would overlap; refusing to run live", file=sys.stderr)
        return 2
    fake = None if live else FakeReader(truth, noise=Noise(args.noise_wrong, args.noise_drop))
    client = SmokeGuardClient(
        settings,
        ledger=ledger,
        ceiling_usd=args.ceiling,
        start_usd=guard_start_usd,
        default_cache_mode="bypass",
        _genai_client=_NoGemini(),
        _anthropic_client=fake,
    )
    meta = {
        "mode": args.mode,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "ceiling_usd": args.ceiling,
        "ledger_start_usd": smoke_start_usd,
        "papers": stems,
        "paths": list(paths),
        "label_reads_in_turn": in_turn,
        "concurrency": {
            "papers": 1,
            "reread": settings.gemini.reread_concurrency,
            "upload": settings.gemini.upload_concurrency,
        },
        "models": {
            "extraction": settings.gemini.extraction_model,
            "binder_read": settings.binding.read_model,
            "binder_retry": settings.binding.retry_model,
        },
        "noise": None if live else {"wrong_every": args.noise_wrong, "drop_every": args.noise_drop},
    }
    runs_file, results_file = out / "runs.jsonl", out / "results.jsonl"
    if args.resume:
        # Keep the first part's identity (start, papers, ledger start); note this part beside it.
        meta = {
            **old_meta,
            "ceiling_usd": args.ceiling,
            "resumes": [
                *old_meta.get("resumes", []),
                {
                    "started_at": meta["started_at"],
                    "ceiling_usd": args.ceiling,
                    "ledger_at_resume_usd": guard_start_usd,
                    "papers": stems,
                    "already_done": sorted(f"{p} {k}" for p, k in done),
                },
            ],
        }
    else:
        for f in (runs_file, results_file):
            f.write_text("", encoding="utf-8")
    (out / "meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")

    stopped: str | None = None
    failures_in_a_row = 0
    for stem in stems:
        scheme = load_scheme(stem)
        paper_deltas: dict[str, float] = {}
        for path in paths:
            if (stem, path) in done:
                continue
            if stopped is not None:
                _append(runs_file, {"path": path, "paper_id": stem, "not_run": stopped})
                continue
            if fake is not None:
                fake.current_paper = stem
            before = ledger.total()
            first_attempt = len(client.guard.attempts)
            started = time.monotonic()
            with record_calls():
                if path == "label":
                    with label_path_patch():
                        result, error, hard_stop = run_one(client, data / f"{stem}.pdf", scheme)
                else:
                    result, error, hard_stop = run_one(client, data / f"{stem}.pdf", scheme)
                calls = process_call_records()
            seconds = round(time.monotonic() - started, 2)
            after = ledger.total()
            for row in score.score_paper(truth[stem], path=path, result=result, error=error):
                _append(results_file, row)
            verdict = result.binding.verdict if result and result.binding else None
            _append(
                runs_file,
                {
                    "path": path,
                    "paper_id": stem,
                    "seconds": seconds,
                    "error": error,
                    "verdict": verdict,
                    "failed_checks": failed_checks(result),
                    "ledger_before": before,
                    "ledger_after": after,
                    "ledger_delta_usd": after - before,
                    "calls_usd": sum(c.usd_now for c in calls),
                    "calls": [
                        {
                            "tag": c.task_tag,
                            "model": c.model,
                            "input_tokens": c.input_tokens,
                            "cached_tokens": c.cached_tokens,
                            "output_tokens": c.output_tokens,
                            "usd": c.usd_now,
                            "parse_ok": c.parse_ok,
                        }
                        for c in calls
                    ],
                    "refusals": len(client.refusals),
                    "guard_attempts": [
                        {
                            "tag": a.task_tag,
                            "model": a.model,
                            "tier": a.tier,
                            "input_bound": a.input_bound,
                            "output_bound": a.output_bound,
                            "images": a.images,
                            "reserved_usd": a.reserved_usd,
                            "actual_usd": a.actual_usd,
                            "charged_usd": a.charged_usd,
                            "reported_input_tokens": a.reported_input_tokens,
                            "reported_output_tokens": a.reported_output_tokens,
                            "production_input_tokens": a.production_input_tokens,
                            "usage_mismatch": a.usage_mismatch,
                            "usage_raw": a.usage_raw,
                        }
                        for a in client.guard.attempts[first_attempt:]
                    ],
                    "guard_spent_usd": client.guard.spent_usd,
                },
            )
            print(
                f"{stem} {path:6s} {'ERROR ' + error[:80] if error else 'ok'} "
                f"verdict={verdict} calls={len(calls)} delta=${after - before:.4f} {seconds}s",
                flush=True,
            )
            paper_deltas[path] = after - before
            if mirror is not None:
                # Re-read the shared ledger and add only this run's delta (others write it too).
                mirror.add(after - before, thresholds=[])
                mirrored_usd += after - before
            failures_in_a_row = failures_in_a_row + 1 if error else 0
            if hard_stop or client.refusals or client.guard.tripped:
                # A refusal can be caught and handled inside extraction; the run stops anyway.
                stopped = "spend guard stopped the run"
            elif failures_in_a_row >= MAX_CONSECUTIVE_FAILURES:
                stopped = f"{MAX_CONSECUTIVE_FAILURES} papers failed in a row"
            elif args.stop_on_error and error:
                stopped = "a paper failed (--stop-on-error)"
            elif args.stop_over_usd is not None and after - before > args.stop_over_usd:
                stopped = f"a run cost ${after - before:.4f} (over --stop-over-usd)"
        if args.progress and paper_deltas:
            with Path(args.progress).open("a", encoding="utf-8") as fh:
                fh.write(
                    f"- [{args.mode}] {stem}: "
                    + ", ".join(f"{p} ${d:.4f}" for p, d in paper_deltas.items())
                    + f"; running spend ${ledger.total() - smoke_start_usd:.4f} (ledger copy), "
                    f"guard ${client.guard.spent_usd:.4f}; stopped={stopped}\n"
                )
    if mirror is not None:
        # Spend the per-path mirroring missed (attempts a path left on the copy): same re-read.
        gap = (ledger.total() - guard_start_usd) - mirrored_usd
        if gap > 1e-12:
            mirror.add(gap, thresholds=[])
    meta.update(
        finished_at=datetime.now(UTC).isoformat(timespec="seconds"),
        ledger_end_usd=ledger.total(),
        spent_usd=ledger.total() - smoke_start_usd,
        stopped=stopped,
        guard_refusals=[r.__dict__ for r in client.refusals],
        guard_attempts=client.attempts,
        guard_spent_usd=client.guard.spent_usd,
        guard_reserved_total_usd=sum(a.reserved_usd for a in client.guard.attempts),
        guard_tripped=client.guard.tripped,
    )
    (out / "meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    room = args.ceiling - smoke_start_usd
    print(f"spent ${meta['spent_usd']:.4f} of ${room:.4f} room; stopped={stopped}")
    return 0


def load_results(out: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    rows = [json.loads(x) for x in (out / "results.jsonl").read_text("utf-8").splitlines() if x]
    runs = [json.loads(x) for x in (out / "runs.jsonl").read_text("utf-8").splitlines() if x]
    return meta, rows, runs


def summary_of(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        p: score.summarise([r for r in rows if r["path"] == p])
        for p in PATHS
        if any(r["path"] == p for r in rows)
    }


def cmd_report(args: argparse.Namespace) -> int:
    from scripts.mall_smoke.report import write_report

    out = Path(args.out).resolve()
    meta, rows, runs = load_results(out)
    summary = summary_of(rows)
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    target = Path(args.report) if args.report else out / "report.md"
    target.write_text(write_report(meta, rows, runs, summary, mode=meta["mode"]), encoding="utf-8")
    print(f"wrote {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--mode", choices=("fake", "live"), required=True)
    run.add_argument("--data", required=True, help="dir with <stem>.pdf and truth.jsonl")
    run.add_argument("--out", required=True)
    run.add_argument("--ledger-start", type=float, default=2.80517607)
    run.add_argument("--ceiling", type=float, default=2.80517607 + DEFAULT_ROOM_USD)
    run.add_argument(
        "--resume",
        action="store_true",
        help="continue the run in --out: keep its files and ledger copy, skip finished pairs",
    )
    run.add_argument(
        "--stop-on-error", action="store_true", help="stop after the first failed paper-path"
    )
    run.add_argument(
        "--stop-over-usd",
        type=float,
        help="stop after any one paper-path that costs more than this many USD",
    )
    run.add_argument(
        "--mirror-ledger",
        action="store_true",
        help="after each paper-path add its spend to the shared ledger (re-read before each write)",
    )
    run.add_argument("--only", nargs="*")
    run.add_argument("--paths", nargs="+", choices=PATHS, default=list(PATHS))
    run.add_argument("--confirm-live-spend", type=float, default=0.0)
    run.add_argument("--noise-wrong", type=int, default=0, help="fake mode: misread every Nth mark")
    run.add_argument("--progress", help="append one line per paper with the running spend")
    run.add_argument("--noise-drop", type=int, default=0, help="fake mode: miss every Nth mark")
    run.set_defaults(func=cmd_run)
    rep = sub.add_parser("report")
    rep.add_argument("--out", required=True)
    rep.add_argument("--report", help="where to write (default <out>/report.md)")
    rep.set_defaults(func=cmd_report)
    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
