#!/usr/bin/env python3
r"""M-ALL smoke run: the legacy reader and the label reader on synthetic all-MCQ scans.

    run_smoke.py run --mode fake --data DIR --out DIR      # free dry run, fake provider
    run_smoke.py run --mode live --data DIR --out DIR --resume --retry-failed \
        --program-ledger FILE --confirm-live-spend 40       # PAID, magpie Haiku only
    run_smoke.py run --mode live --data DIR --out DIR --scheme-dir DIR --paths legacy \
        --launch-ledger FILE --lane NAME --lane-cap-usd 3 --confirm-live-spend 3
                                                            # PAID on the launch ledger (one lane)
    run_smoke.py report --out DIR                           # write report.md from a run

``DIR`` for ``--data`` holds ``<stem>.pdf`` per paper and ``truth.jsonl`` (``make_synthetic.py``).
Each paper is read by both paths, strictly one after the other. The legacy path is production
routing for an all-MCQ scheme. The label path is the same extraction with
``orchestrate.all_multiple_choice`` patched to False, in this script only, so the label binder
runs on a scheme production would send to the legacy reader.

Spend is bounded three times: production's ledger ceiling, ``SmokeGuardClient`` (see
``guard.py``), which refuses an attempt whose worst case could reach the ceiling, and the
programme's durable ledger (``spend_ledger.py``, ``--program-ledger``): append-only, fsynced,
every attempt reserved before it is sent and settled after, a hard cap of $40 in total for all
M-ALL runs (owner decision 54), seeded with the $5.22 runs 1 and 2 already spent. The ledger
under ``--out`` is a COPY of the shared one; the shared ledger is read once and never written
unless ``--mirror-ledger``.

A launch lane may instead spend on the shared launch ledger (``launch_ledger.py``,
``--launch-ledger``, ``--lane``, ``--lane-cap-usd``): the same reserve-before and settle-after, but
append-only in the ledger's own line shape, capped per lane and by the ledger's $75 total, and
exclusive with ``--program-ledger``. ``--scheme-dir`` reads the det-parsed mark schemes from a
directory instead of ``corpus/mark-schemes``.

Every model call goes to the local magpie gateway (``guard.GATEWAY_URL``) as
``claude-haiku-5-5``; any other model or endpoint is refused. No API key is read: the SDK client
carries a dummy one. A failed paper is recorded and never overwritten. ``--resume`` skips every
paper-path already run; with ``--retry-failed`` it skips only the successful ones and retries
the failed ones as a new, numbered attempt (the failed attempt's rows stay in the files).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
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
from scripts.mall_smoke.guard import GATEWAY_DUMMY_KEY, GATEWAY_URL, SmokeGuardClient
from scripts.mall_smoke.launch_ledger import TOTAL_CAP_USD, LaunchLedger
from scripts.mall_smoke.spend_ledger import (
    ALLOWED_MODEL,
    PROGRAM_CAP_USD,
    DurableLedger,
    LedgerError,
)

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
#: Every ``GeminiSettings`` field that names a model; ``build_settings`` sets them all to Haiku.
HAIKU_ONLY_GEMINI_FIELDS = (
    "model",
    "mark_scheme_model",
    "extraction_model",
    "correction_model",
    "generation_model",
    "study_plan_model",
    "scan_metadata_model",
    "self_review_judge_model",
    "escalation_model",
    "adjudication_model",
    "cascade_strong_model",
    "second_read_model",
)


class _NoGemini:
    """The Gemini SDK client slot: any use is a bug, since this run is Claude only."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"smoke run tried to use the Gemini client ({name})")


def scheme_path(stem: str, scheme_dir: Path | None = None) -> Path:
    """Mark scheme file for a paper stem such as ``0625_s23_22``.

    ``corpus/mark-schemes`` unless ``scheme_dir`` is given.
    """
    code, session, variant = stem.split("_")
    base = REPO / "corpus" / "mark-schemes" if scheme_dir is None else scheme_dir
    return base / f"{code}_{session}_ms_{variant}.json"


def load_scheme(stem: str, scheme_dir: Path | None = None) -> MarkScheme:
    path = scheme_path(stem, scheme_dir)
    return MarkScheme.model_validate(json.loads(path.read_text(encoding="utf-8")))


def label_path_patch() -> AbstractContextManager[object]:
    """Send an all-MCQ scheme to the label binder (``binder_for`` and ``run_binding``)."""
    return patch.object(orchestrate, "all_multiple_choice", lambda _scheme: False)


def build_settings(out: Path, ceiling: float, *, live: bool) -> Settings:
    base = load_settings(toml_path=None, cwd=out)
    # Concurrency 1 everywhere this run controls: re-reads and page uploads one at a time.
    # max_retries=0: a transient failure is not re-sent. The guard would reserve a retry like any
    # attempt, but a failed attempt with no usage is charged its whole reservation, so retries
    # would burn the budget on phantom charges.
    # Every model this run can name is Claude Haiku (owner decision 54). Sonnet (the binder's
    # retry default) and Gemini (the scheme-parse and cross-model second-read defaults) are
    # replaced here and refused again at the request (``guard.SpendGuard.reserve``).
    model_updates = {name: ALLOWED_MODEL for name in HAIKU_ONLY_GEMINI_FIELDS}
    # Page images go inline in the message (no Files API upload): the guard refuses ``files``, and
    # the gateway takes ``/v1/messages`` only. The request the model sees is the same.
    other_updates: dict[str, Any] = {"claude_files_api": False}
    unknown = {*model_updates, *other_updates} - set(type(base.gemini).model_fields)
    if unknown:
        raise AssertionError(f"not Gemini settings fields: {sorted(unknown)}")
    gemini = base.gemini.model_copy(
        update={
            **model_updates,
            **other_updates,
            "total_usd_ceiling": ceiling,
            "reread_concurrency": 1,
            "upload_concurrency": 1,
            "max_retries": 0,
        }
    )
    binding = base.binding.model_copy(
        update={
            "read_model": ALLOWED_MODEL,
            "second_read_model": ALLOWED_MODEL,
            "retry_model": ALLOWED_MODEL,
        }
    )
    # The SDK key setting is a placeholder in every mode: the live client is built by
    # ``guard.build_gateway_client`` with a dummy key, and no real key is ever read or sent.
    update: dict[str, Any] = {
        "gemini": gemini,
        "binding": binding,
        "paths": PathsSettings(cache_dir=out / "cache", output_dir=out / "outputs"),
        "anthropic_api_key": SecretStr("fake" if not live else GATEWAY_DUMMY_KEY),
    }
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


def finished_pairs(
    earlier: list[dict[str, Any]], *, retry_failed: bool
) -> tuple[set[tuple[str, str]], dict[tuple[str, str], int]]:
    """Paper-paths a resumed run skips, and how many attempts each has had so far.

    A skipped (``not_run``) row is not an attempt. A pair is finished when it was run; with
    ``retry_failed`` a pair whose latest attempt failed (it has an ``error``) is not finished.
    """
    attempts: dict[tuple[str, str], int] = {}
    last_error: dict[tuple[str, str], object] = {}
    for r in earlier:
        if "not_run" in r:
            continue
        key = (r["paper_id"], r["path"])
        attempts[key] = attempts.get(key, 0) + 1
        last_error[key] = r.get("error")
    done = {k for k in attempts if not (retry_failed and last_error[k])}
    return done, attempts


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_head() -> str | None:
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "-C", str(REPO), "rev-parse", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _launch_refusal(args: argparse.Namespace) -> str | None:
    """``live_refusal`` for a run on the launch ledger (its own order: ledger, lane, cap, rest)."""
    if getattr(args, "program_ledger", None):
        return "--launch-ledger and --program-ledger are exclusive: a run spends on one ledger"
    if not getattr(args, "lane", None):
        return "a run on the launch ledger needs --lane (the lane's name in the ledger)"
    lane_cap = getattr(args, "lane_cap_usd", None)
    if lane_cap is None:
        return "a run on the launch ledger needs --lane-cap-usd (the lane's hard cap)"
    if not math.isfinite(lane_cap) or lane_cap <= 0 or lane_cap > TOTAL_CAP_USD + 1e-9:
        return f"--lane-cap-usd {lane_cap} is not within the ${TOTAL_CAP_USD:g} launch total cap"
    if abs(args.confirm_live_spend - lane_cap) > 1e-9:
        return f"live run needs --confirm-live-spend {lane_cap:g} (the lane cap)"
    if str(args.gateway_url).rstrip("/") != GATEWAY_URL:
        return f"--gateway-url must be {GATEWAY_URL} (local magpie gateway), got {args.gateway_url}"
    if args.model != ALLOWED_MODEL:
        return f"--model must be {ALLOWED_MODEL}, got {args.model}"
    return None


def live_refusal(args: argparse.Namespace) -> str | None:
    """Why a live run may not start (before anything is read or sent), else None."""
    if getattr(args, "launch_ledger", None):
        return _launch_refusal(args)
    if args.confirm_live_spend != APPROVED_HARD_CAP_USD:
        return f"live run needs --confirm-live-spend {APPROVED_HARD_CAP_USD}"
    if str(args.gateway_url).rstrip("/") != GATEWAY_URL:
        return f"--gateway-url must be {GATEWAY_URL} (local magpie gateway), got {args.gateway_url}"
    if args.model != ALLOWED_MODEL:
        return f"--model must be {ALLOWED_MODEL}, got {args.model}"
    if not args.program_ledger:
        return "a live run needs --program-ledger (the $40 programme ledger) or --launch-ledger"
    if args.program_cap_usd > PROGRAM_CAP_USD + 1e-9:
        return f"--program-cap-usd {args.program_cap_usd} is over the approved ${PROGRAM_CAP_USD}"
    return None


def open_durable_ledger(args: argparse.Namespace) -> DurableLedger | LaunchLedger:
    """The spend ledger a live run books on: the launch ledger (one lane) or the programme's."""
    if getattr(args, "launch_ledger", None):
        return LaunchLedger(args.launch_ledger, lane=args.lane, lane_cap_usd=args.lane_cap_usd)
    return DurableLedger(args.program_ledger, args.program_cap_usd)


def cmd_run(args: argparse.Namespace) -> int:
    live = args.mode == "live"
    out = Path(args.out).resolve()
    durable: DurableLedger | LaunchLedger | None = None
    if live:
        problem = live_refusal(args)
        if problem is not None:
            print(problem, file=sys.stderr)
            return 2
        durable = open_durable_ledger(args)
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
    scheme_dir = Path(args.scheme_dir).resolve() if getattr(args, "scheme_dir", None) else None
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
        done, attempts_so_far = finished_pairs(earlier, retry_failed=args.retry_failed)
    else:
        ledger.add(args.ledger_start, thresholds=[])
        smoke_start_usd = guard_start_usd = args.ledger_start
        done, attempts_so_far = set(), {}
    if durable is not None:
        try:
            durable.init()
            durable.committed_usd()
        except LedgerError as exc:
            print(f"program ledger unusable, nothing was sent: {exc}", file=sys.stderr)
            return 2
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
        durable=durable,
        offline=not live,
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
        "gateway_url": GATEWAY_URL if live else None,
        "gateway_model": ALLOWED_MODEL if live else None,
        "program_ledger": None if durable is None else str(durable.path),
        "program_cap_usd": None if durable is None else durable.cap_usd,
        "retry_failed": bool(args.retry_failed),
        "git_head": git_head(),
        "truth_sha256": sha256_of(data / "truth.jsonl"),
        "pdf_sha256": {
            s: sha256_of(data / f"{s}.pdf") for s in stems if (data / f"{s}.pdf").exists()
        },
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
                    # This part's own setup: it may differ from the first part's (``models`` at
                    # the top of this file is the first part's).
                    "models": meta["models"],
                    "gateway_url": meta["gateway_url"],
                    "gateway_model": meta["gateway_model"],
                    "claude_files_api": settings.gemini.claude_files_api,
                    "retry_failed": meta["retry_failed"],
                    "program_ledger": meta["program_ledger"],
                    "program_cap_usd": meta["program_cap_usd"],
                    "git_head": meta["git_head"],
                    "truth_sha256": meta["truth_sha256"],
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
        scheme = load_scheme(stem, scheme_dir)
        paper_deltas: dict[str, float] = {}
        for path in paths:
            if (stem, path) in done:
                continue
            if stopped is not None:
                _append(runs_file, {"path": path, "paper_id": stem, "not_run": stopped})
                continue
            if fake is not None:
                fake.current_paper = stem
            attempt_no = attempts_so_far.get((stem, path), 0) + 1
            client.guard.context = f"{stem}/{path}/attempt{attempt_no}"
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
                _append(results_file, {**row, "attempt": attempt_no})
            verdict = result.binding.verdict if result and result.binding else None
            _append(
                runs_file,
                {
                    "path": path,
                    "paper_id": stem,
                    "attempt": attempt_no,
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
                            "ledger_id": a.ledger_id,
                            "held_usd": a.held_usd,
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
                    "program_committed_usd": None if durable is None else durable.committed_usd(),
                },
            )
            committed_note = (
                ""
                if durable is None
                else f" program=${durable.committed_usd():.4f}/${durable.cap_usd:g}"
            )
            print(
                f"{stem} {path:6s} {'ERROR ' + error[:80] if error else 'ok'} "
                f"verdict={verdict} calls={len(calls)} delta=${after - before:.4f} {seconds}s"
                f"{committed_note}",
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
        program_status=None if durable is None else durable.status(),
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


def latest_attempt_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``rows`` of the latest attempt of each paper-path (a row without ``attempt`` is attempt 1).

    The earlier attempts stay in ``results.jsonl``; the scores count each paper-path once, so a
    retried failure replaces its failed rows in the summary without shrinking the denominator.
    """
    latest: dict[tuple[str, str], int] = {}
    for r in rows:
        key = (r["paper_id"], r["path"])
        latest[key] = max(latest.get(key, 1), int(r.get("attempt", 1)))
    return [r for r in rows if int(r.get("attempt", 1)) == latest[(r["paper_id"], r["path"])]]


def cmd_report(args: argparse.Namespace) -> int:
    from scripts.mall_smoke.report import write_report

    out = Path(args.out).resolve()
    meta, all_rows, runs = load_results(out)
    rows = latest_attempt_rows(all_rows)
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
        "--retry-failed",
        action="store_true",
        help="with --resume: run again the paper-paths whose latest attempt failed, as a new "
        "numbered attempt (the failed rows are kept); successful ones are still skipped",
    )
    run.add_argument("--program-ledger", help="durable programme ledger file (live runs need it)")
    run.add_argument(
        "--launch-ledger",
        help="spend on the shared launch ledger instead (append only; not with --program-ledger)",
    )
    run.add_argument("--lane", help="with --launch-ledger: this lane's name in the ledger")
    run.add_argument(
        "--lane-cap-usd",
        type=float,
        help="with --launch-ledger: this lane's hard cap; --confirm-live-spend must repeat it",
    )
    run.add_argument(
        "--scheme-dir",
        help="read the det-parsed mark schemes from this directory (default corpus/mark-schemes)",
    )
    run.add_argument(
        "--program-cap-usd",
        type=float,
        default=PROGRAM_CAP_USD,
        help=f"programme-wide hard cap (never above {PROGRAM_CAP_USD:g}, owner decision 54)",
    )
    run.add_argument("--gateway-url", default=GATEWAY_URL, help=f"only {GATEWAY_URL} is accepted")
    run.add_argument("--model", default=ALLOWED_MODEL, help=f"only {ALLOWED_MODEL} is accepted")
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
