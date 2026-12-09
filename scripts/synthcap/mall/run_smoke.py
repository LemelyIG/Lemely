#!/usr/bin/env python3
r"""B10 run: the legacy reader and the label reader on synthcap's circled-answer papers.

Ported from the M-ALL smoke harness (``redesign/l06-mall-smoke`` at 624e370f); ``to_mall.py``
writes its input from rendered synthcap groups. Spend goes through Claude Haiku on the local
magpie gateway ONLY and is bounded by the B10 ledger (owner decision 116, Q3).

    run_smoke.py run --mode fake --data DIR --out DIR      # free dry run, fake provider
    run_smoke.py run --mode live --data DIR --out DIR --confirm-live-spend 15 \
        [--confirm-step S1]                                 # PAID, magpie Haiku only
    run_smoke.py report --out DIR                           # write report.md from a run

``DIR`` for ``--data`` holds ``<stem>.pdf`` per paper and ``truth.jsonl`` (``to_mall.py``).
Each paper is read by both paths, strictly one after the other. The legacy path is production
routing for an all-MCQ scheme. The label path is the same extraction with
``orchestrate.all_multiple_choice`` patched to False, in this script only, so the label binder
runs on a scheme production would send to the legacy reader.

Spend is bounded three times: production's ledger ceiling (a COPY in ``--out``), the
``SmokeGuardClient`` (see ``guard.py``), which refuses an attempt whose worst case could reach the
ceiling, and the durable B10 ledger (``spend_ledger.py``): append-only, fsynced, every attempt
reserved before it is sent and settled after, a hard cap of $15 in total, and four cumulative
step stops (S1 $1.00, S2 $4.50, S3 $8.60, S4 $14.20). The run HALTS at each stop and goes on only
when started again with a fresh ``--confirm-step`` for that stop; one flag lifts one stop, only
after the run halted there. A stop trips when SETTLED spend reaches it (requests still in flight
do not count), so a run overshoots a stop by at most the requests in flight when it crossed. A
live run spends against ``spend_ledger.LEDGER_PATH`` and no other file. The shared Gemini ledger is
never read or written.

Every model call goes to the local magpie gateway (``guard.GATEWAY_URL``) as
``claude-haiku-5-5``; any other model or endpoint is refused. No API key is read: the SDK client
carries a dummy one and the loopback URL, both passed explicitly, and the Gemini client slot
raises on any use. A failed paper is recorded and never overwritten.
``--resume`` skips every paper-path already run; with ``--retry-failed`` it skips only the
successful ones and retries the failed ones as a new, numbered attempt (the failed attempt's rows
stay in the files).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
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
from scripts.synthcap.mall import score
from scripts.synthcap.mall.fake_reader import FakeReader, Noise
from scripts.synthcap.mall.guard import GATEWAY_DUMMY_KEY, GATEWAY_URL, SmokeGuardClient
from scripts.synthcap.mall.spend_ledger import (
    ALLOWED_MODEL,
    LEDGER_PATH,
    PROGRAM_CAP_USD,
    STEP_STOPS,
    DurableLedger,
    LedgerError,
)

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from lemely.core.schemas import ExtractedAnswers
    from lemely.runtime.config import Settings

REPO = Path(__file__).resolve().parents[3]
#: The highest ceiling the production-ledger COPY may have (the durable ledger is the real cap).
MAX_CEILING_USD = PROGRAM_CAP_USD
#: ``--confirm-live-spend`` must repeat the approved cap (owner decision 116, Q3).
APPROVED_HARD_CAP_USD = PROGRAM_CAP_USD
#: The one ledger a live run may spend against; tests point it at a throwaway file.
LIVE_LEDGER = LEDGER_PATH
#: The stops of a live run; tests shrink them, a run never does.
LIVE_STOPS = STEP_STOPS
STEP_NAMES = tuple(name for name, _ in STEP_STOPS)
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


def lemely_is_this_checkout() -> str | None:
    """Why the ``lemely`` package in use is not this checkout's (the venv is shared), else None."""
    import lemely

    where = Path(lemely.__file__).resolve()
    if REPO not in where.parents:
        return f"lemely is imported from {where}, not from {REPO}: run from the worktree root"
    return None


def live_refusal(args: argparse.Namespace) -> str | None:
    """Why a live run may not start (before anything is read or sent), else None."""
    if args.confirm_live_spend != APPROVED_HARD_CAP_USD:
        return f"live run needs --confirm-live-spend {APPROVED_HARD_CAP_USD:g}"
    if str(args.gateway_url).rstrip("/") != GATEWAY_URL:
        return f"--gateway-url must be {GATEWAY_URL} (local magpie gateway), got {args.gateway_url}"
    if args.model != ALLOWED_MODEL:
        return f"--model must be {ALLOWED_MODEL}, got {args.model}"
    if Path(args.program_ledger or LIVE_LEDGER).resolve() != Path(LIVE_LEDGER).resolve():
        return f"a live run spends against {LIVE_LEDGER} only, not {args.program_ledger}"
    if args.program_cap_usd > PROGRAM_CAP_USD + 1e-9:
        return f"--program-cap-usd {args.program_cap_usd} is over the approved ${PROGRAM_CAP_USD}"
    return lemely_is_this_checkout()


def open_live_ledger(args: argparse.Namespace) -> tuple[DurableLedger | None, str | None]:
    """The durable ledger of a live run, with this invocation's ``--confirm-step`` applied.

    Returns ``(ledger, None)``, or ``(None, why)`` when the run may not start: an unreadable
    ledger, a confirmation the ledger will not take, or a run halted at a stop nobody confirmed.
    """
    durable = DurableLedger(LIVE_LEDGER, args.program_cap_usd, LIVE_STOPS)
    try:
        durable.init()
        durable.committed_usd()
        if args.confirm_step:
            if durable.confirm(args.confirm_step):
                print(f"{args.confirm_step} confirmed: its stop is lifted", flush=True)
            else:
                print(f"{args.confirm_step} was already confirmed; nothing new is lifted")
        status = durable.status()
    except LedgerError as exc:
        return None, f"program ledger unusable, nothing was sent: {exc}"
    step = status["stop_step"]
    if step in status["halted"]:
        return None, (
            f"halted at {step} (settled ${status['settled_usd']:.4f}, stop "
            f"${status['stop_usd']:.2f}): review the run, then rerun with --confirm-step {step}"
        )
    return durable, None


def scrub_ambient_credentials() -> list[str]:
    """Drop every key, token and base-URL variable from this process; returns the names dropped.

    The live client is built with an explicit dummy key and the loopback URL, so none of these is
    read; dropping them keeps any library that looks at the environment from finding one.
    """
    suffixes = ("_API_KEY", "_AUTH_TOKEN", "_BASE_URL")
    dropped = [n for n in os.environ if n.upper().endswith(suffixes) or n.startswith("GOOGLE_")]
    for name in dropped:
        del os.environ[name]
    return sorted(dropped)


def halted_step(refusal_reasons: list[str]) -> str | None:
    """The step stop a refusal names (``step stop S1: ...``), else None."""
    for reason in refusal_reasons:
        match = re.search(r"step stop (S\d)", reason)
        if match:
            return match.group(1)
    return None


def cmd_run(args: argparse.Namespace) -> int:
    live = args.mode == "live"
    out = Path(args.out).resolve()
    durable: DurableLedger | None = None
    if args.confirm_step and not live:
        print(
            "--confirm-step lifts a stop of the live ledger; a fake run has none", file=sys.stderr
        )
        return 2
    if live:
        problem = live_refusal(args)
        if problem is not None:
            print(problem, file=sys.stderr)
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
    if live:
        durable, problem = open_live_ledger(args)
        if problem is not None:
            print(problem, file=sys.stderr)
            return 2
    out.mkdir(parents=True, exist_ok=True)

    data = Path(args.data).resolve()
    truth = score.load_truth(data / "truth.jsonl")
    # --only keeps the order given (the paid run goes 16-page papers first); else sorted.
    stems = list(args.only) if args.only else sorted(truth)
    paths = tuple(args.paths)

    # The ledger is a copy: seeded at the reading the ceiling is set from. A resumed run keeps the
    # copy as the earlier part left it. The shared Gemini ledger is never touched.
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    ledger = CostLedger(ledger_file)
    old_meta: dict[str, Any] = {}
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
        "confirm_step": args.confirm_step,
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
                    "confirm_step": meta["confirm_step"],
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
            failures_in_a_row = failures_in_a_row + 1 if error else 0
            if hard_stop or client.refusals or client.guard.tripped:
                # A refusal can be caught and handled inside extraction; the run stops anyway.
                stopped = "spend guard stopped the run"
                step = halted_step([r.reason for r in client.refusals])
                if step is not None:
                    stopped = f"halted at step stop {step}"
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
    if stopped is not None and stopped.startswith("halted at step stop"):
        step = stopped.rsplit(" ", 1)[-1]
        print(
            f"HALTED at {step}: review {out}, then rerun with --resume --retry-failed "
            f"--confirm-step {step} (the same --out) to go on",
            file=sys.stderr,
        )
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
    from scripts.synthcap.mall.report import write_report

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
    run.add_argument("--ledger-start", type=float, default=0.0, help="the ledger copy's start")
    run.add_argument(
        "--ceiling",
        type=float,
        default=MAX_CEILING_USD,
        help=f"ceiling of the production-ledger copy (never above {MAX_CEILING_USD:g})",
    )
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
    run.add_argument(
        "--program-ledger",
        help=f"live runs spend against {LIVE_LEDGER} only; any other path is refused",
    )
    run.add_argument(
        "--program-cap-usd",
        type=float,
        default=PROGRAM_CAP_USD,
        help=f"hard cap (never above {PROGRAM_CAP_USD:g}, owner decision 116)",
    )
    run.add_argument(
        "--confirm-step",
        choices=STEP_NAMES,
        help="lift the step stop the run halted at (S1 $1.00, S2 $4.50, S3 $8.60, S4 $14.20); "
        "one stop per flag, in order, only after the run halted there",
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
    scrub_ambient_credentials()
    raise SystemExit(main())
