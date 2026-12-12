"""Click-based CLI entrypoint for lemely."""

from __future__ import annotations

import json
import os
import platform
import sys
from importlib import metadata as _md
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from datetime import datetime

    from lemely.runtime.config import Settings

import click

from lemely import __version__
from lemely.core.analytics import (
    aggregate_weaknesses_from_history,
    compare_performance,
    generate_quiz,
    predict_grade,
    summarize_weaknesses,
)
from lemely.core.correction import correct_mcq_answers
from lemely.core.schemas import (
    AccuracyReport,
    BatchParseResult,
    CorrectionResult,
    CostEstimate,
    ExtractedAnswers,
    GradePrediction,
    QuizPayload,
    SubjectResult,
    WeaknessReport,
)
from lemely.io.mark_schemes import index_source_library, process_mark_scheme_batch
from lemely.runtime.errors import ExternalServiceError, LemelyError, ParseError
from lemely.runtime.logging import configure_logging


def _dump_json(payload: object) -> None:
    data = payload.model_dump(mode="json") if hasattr(payload, "model_dump") else payload
    click.echo(json.dumps(data, indent=2, sort_keys=True))


def _print_result(ctx: click.Context, payload: object) -> None:
    if ctx.obj.get("json_output", False):
        _dump_json(payload)
        return
    from rich.console import Console

    from lemely.app import renderers

    console = Console()
    if isinstance(payload, AccuracyReport):
        for table in renderers.render_accuracy_report(payload):
            console.print(table)
    elif isinstance(payload, BatchParseResult):
        console.print(renderers.render_batch_result(payload))
    elif isinstance(payload, ExtractedAnswers):
        console.print(renderers.render_extracted_answers(payload))
    elif isinstance(payload, SubjectResult):
        for table in renderers.render_subject_result(payload):
            console.print(table)
    elif isinstance(payload, CostEstimate):
        console.print(renderers.render_cost_estimate(payload))
    elif isinstance(payload, WeaknessReport):
        console.print(renderers.render_weakness_report(payload))
    elif isinstance(payload, GradePrediction):
        console.print(renderers.render_grade_prediction(payload))
    elif isinstance(payload, QuizPayload):
        console.print(renderers.render_quiz_payload(payload))
    else:
        _dump_json(payload)


def _read_text_or_value(value: str) -> str:
    path = Path(value)
    if path.exists():
        return path.read_text(encoding="utf-8")
    return value


def _load_json_file(path: str | Path) -> object:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ParseError(f"Invalid JSON in {path}: {exc}") from exc


def _load_correction_result(path: str | Path) -> CorrectionResult:
    """Load a CorrectionResult from a file that may be a bare result or an AccuracyReport."""
    data = _load_json_file(path)
    if isinstance(data, dict) and "correction" in data:
        data = data["correction"]
    return CorrectionResult.model_validate(data)


def _get_settings(ctx: click.Context) -> Settings:
    from lemely.runtime.config import load_settings

    cfg = ctx.obj.get("config_path")
    return load_settings(toml_path=Path(cfg) if cfg else None)


def _estimate_cost(source_root: str | Path) -> CostEstimate:
    root = Path(source_root)
    entries = index_source_library(root)
    cached = sum(1 for entry in entries if entry.source_path.with_suffix(".json").exists())
    return CostEstimate(
        source_root=str(root),
        mark_scheme_pdfs=len(entries),
        cached_json=cached,
        needs_parsing=len(entries) - cached,
        estimated_pdf_pages=None,
        token_policy=(
            "Reuse structured JSON when present; batch-parse PDFs only during "
            "migration; during correction send question-level mark-scheme slices only."
        ),
    )


def _build_accuracy_report(mark_scheme_path: str | Path, answers: str) -> AccuracyReport:
    scheme_json = Path(mark_scheme_path).read_text(encoding="utf-8")
    correction = correct_mcq_answers(scheme_json, answers)
    weaknesses = summarize_weaknesses(correction)
    grade = predict_grade(correction)
    return AccuracyReport(
        correction=correction,
        weaknesses=weaknesses,
        grade_prediction=grade,
    )


def _safe_version(name: str) -> str | None:
    try:
        return _md.version(name)
    except _md.PackageNotFoundError:
        return None


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, "-V", "--version", prog_name="lemely")
@click.option("--config", "config_path", type=click.Path(dir_okay=False), default=None)
@click.option(
    "--log-format",
    type=click.Choice(["auto", "json", "console"]),
    default="auto",
    show_default=True,
)
@click.option(
    "--log-level",
    type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"]),
    default="INFO",
    show_default=True,
)
@click.option("-v", "--verbose", is_flag=True, help="Shortcut for --log-level DEBUG.")
@click.option("-q", "--quiet", is_flag=True, help="Shortcut for --log-level WARNING.")
@click.option(
    "--json/--no-json",
    "json_output",
    default=False,
    help="Emit JSON to stdout instead of Rich tables.",
)
@click.pass_context
def cli(
    ctx: click.Context,
    config_path: str | None,
    log_format: str,
    log_level: str,
    verbose: bool,
    quiet: bool,
    json_output: bool,
) -> None:
    """Accuracy-first educational assessment CLI."""
    if verbose and quiet:
        raise click.UsageError("--verbose and --quiet are mutually exclusive.")
    if verbose:
        log_level = "DEBUG"
    elif quiet:
        log_level = "WARNING"
    configure_logging(
        level=cast("Literal['DEBUG', 'INFO', 'WARNING', 'ERROR']", log_level),
        fmt=cast("Literal['auto', 'json', 'console']", log_format),
    )
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path
    ctx.obj["json_output"] = json_output


@cli.command("estimate-cost")
@click.argument("source_root", type=click.Path(exists=True, file_okay=False))
@click.pass_context
def estimate_cost_cmd(ctx: click.Context, source_root: str) -> None:
    _print_result(ctx, _estimate_cost(source_root))


@cli.command("push-keygen")
@click.option(
    "--subject",
    default="mailto:support@lemelyig.com",
    show_default=True,
    help="RFC 8292 contact for whoever operates this server (mailto: or https:).",
)
@click.pass_context
def push_keygen_cmd(ctx: click.Context, subject: str) -> None:
    """Generate a VAPID keypair for web push. Prints; writes nothing.

    A flat command like ``estimate-cost``, not a subgroup. See
    docs/push-notifications.md for where the two halves go and what rotating
    them costs.
    """
    from lemely.runtime.vapid import generate_vapid_keypair, render_push_toml

    pair = generate_vapid_keypair()
    block = render_push_toml(pair, subject)
    payload = {
        "vapid_public_key": pair.public_key,
        "vapid_private_key": pair.private_key,
        "vapid_subject": subject,
        "toml": block,
    }
    if ctx.obj.get("json_output", False):
        _dump_json(payload)
        return
    click.echo("VAPID public key (65-byte uncompressed P-256 point, base64url):")
    click.echo(f"  {pair.public_key}")
    click.echo("VAPID private key (32-byte scalar, base64url) - a secret:")
    click.echo(f"  {pair.private_key}")
    click.echo("")
    click.echo("Paste into lemely.toml (gitignored), or export the three LEMELY_PUSH__* vars:")
    click.echo(block.rstrip("\n"))
    click.echo("")
    click.echo(
        "Rotating this pair invalidates every stored subscription: the public key is "
        "baked into each one, so every browser must re-subscribe. See docs/push-notifications.md."
    )


@cli.command("parse-mark-schemes")
@click.argument("source_root", type=click.Path(exists=True, file_okay=False))
@click.option("--output-root", type=click.Path(file_okay=False), default=None)
@click.option("--force", is_flag=True)
@click.option(
    "--use-llm",
    "--use-gemini",
    "use_llm",
    is_flag=True,
    help=(
        "Fall back to the fin4 Claude parse for a scheme the deterministic parser cannot read. "
        "--use-gemini is the old spelling. A deployed environment needs "
        "[gemini] mark_scheme_fallback_enabled on."
    ),
)
@click.option(
    "--mark-scheme-model",
    "--gemini-model",
    "mark_scheme_model",
    default=None,
    help=(
        "Override the mark-scheme model (default: [gemini] mark_scheme_model). Claude models "
        "only. --gemini-model is the old spelling."
    ),
)
@click.option(
    "--on-error",
    type=click.Choice(["continue", "fail"]),
    default="continue",
    show_default=True,
)
@click.pass_context
def parse_mark_schemes_cmd(
    ctx: click.Context,
    source_root: str,
    output_root: str | None,
    force: bool,
    use_llm: bool,
    mark_scheme_model: str | None,
    on_error: str,
) -> None:
    from pydantic import ValidationError

    from lemely.io.det import DeterministicMarkSchemeParser
    from lemely.io.fin4_scheme_parser import Fin4MarkSchemeParser
    from lemely.io.gemini import GeminiClient
    from lemely.io.parsers import ChainedMarkSchemeParser
    from lemely.runtime.config import GeminiSettings
    from lemely.runtime.errors import PartialFailureError

    settings = _get_settings(ctx)
    det_parser = DeterministicMarkSchemeParser(cfg=settings.det_parser)
    if use_llm:
        # The flag is the explicit opt-in for a local run. A deployed environment keeps its own
        # kill switch: the flag cannot turn the fallback on where the setting is off.
        if settings.environment is not None and not settings.gemini.mark_scheme_fallback_enabled:
            raise click.UsageError(
                f"The mark-scheme LLM fallback is off in {settings.environment} "
                "([gemini] mark_scheme_fallback_enabled); turn it on there first."
            )
        if mark_scheme_model:
            try:
                gemini_settings = GeminiSettings.model_validate(
                    {**settings.gemini.model_dump(), "mark_scheme_model": mark_scheme_model}
                )
            except ValidationError as exc:
                raise click.UsageError(
                    f"--mark-scheme-model {mark_scheme_model!r} cannot be used: the mark-scheme "
                    f"parse runs on Claude only ({exc.errors()[0]['msg']})."
                ) from None
            settings = settings.model_copy(update={"gemini": gemini_settings})
        fallback = Fin4MarkSchemeParser(GeminiClient(settings), settings)
        parser = ChainedMarkSchemeParser(primary=det_parser, fallback=fallback)
    else:
        parser = det_parser  # type: ignore[assignment]

    result = process_mark_scheme_batch(source_root, output_root, force=force, parser=parser)
    _print_result(ctx, result)
    failures = [
        item
        for item in result.items
        if item.status in {"failed", "invalid_existing", "transient_failed"}
    ]
    if failures:
        if on_error == "fail":
            raise click.exceptions.Exit(ParseError.exit_code)
        raise click.exceptions.Exit(PartialFailureError.exit_code)


@cli.command("correct-paper")
@click.option(
    "--mark-scheme", "mark_scheme", required=True, type=click.Path(exists=True, dir_okay=False)
)
@click.option(
    "--answers",
    required=True,
    help="Answer JSON object, ExtractedAnswers JSON file path, or simple text.",
)
@click.option(
    "--mcq-only",
    is_flag=True,
    help="Skip AI marking for non-MCQ questions (they'll be marker_source=missing).",
)
@click.option(
    "--on-error", type=click.Choice(["continue", "fail"]), default="fail", show_default=True
)
@click.option("--student-id", default=None, help="Student ID for history recording.")
@click.option(
    "--record", is_flag=True, help="Append result to student history (requires --student-id)."
)
@click.option(
    "--scan",
    "scan",
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help="The scan the answers were read from; its pages go to adjudication when "
    "gemini.adjudication_model is set.",
)
@click.pass_context
def correct_paper_cmd(
    ctx: click.Context,
    mark_scheme: str,
    answers: str,
    mcq_only: bool,
    on_error: str,
    student_id: str | None,
    record: bool,
    scan: str | None,
) -> None:
    import json as _json

    from lemely.core.loose_schemas import MarkScheme
    from lemely.io.correction_ai import correct_paper as hybrid_correct_paper
    from lemely.io.gemini import GeminiClient, script_cost_scope
    from lemely.runtime.config import log_marking_flags

    ms = MarkScheme.model_validate(_load_json_file(mark_scheme))

    payload = _read_text_or_value(answers)
    try:
        ea = ExtractedAnswers.model_validate_json(payload)
        extracted: object = ea
    except Exception:
        try:
            ea_dict = _json.loads(payload)
            if isinstance(ea_dict, dict):
                extracted = ea_dict
            else:
                raise ValueError("Answers JSON must be an object.")
        except Exception:
            from lemely.core.correction import parse_answer_input

            extracted = parse_answer_input(payload)

    settings = _get_settings(ctx)
    marking_options = settings.grading.marking_options()
    log_marking_flags(marking_options)
    client = None if mcq_only else GeminiClient(settings)

    from lemely.io.adjudication import adjudication_pages

    with script_cost_scope(settings, script_key=f"cli:{Path(mark_scheme).stem}"):
        correction = hybrid_correct_paper(
            mark_scheme=ms,
            extracted_answers=extracted,  # type: ignore[arg-type]
            gemini_client=client,
            mcq_only=mcq_only,
            options=marking_options,
            pages=adjudication_pages(client, Path(scan) if scan else None),
        )
    from lemely.io.grade_boundaries import GradeBoundaryStore

    store = GradeBoundaryStore()
    boundaries, boundary_source = store.resolve(correction.metadata)
    grade_pred = predict_grade(correction, boundaries=boundaries, boundary_source=boundary_source)
    weaknesses = summarize_weaknesses(correction)
    report = AccuracyReport(
        correction=correction,
        weaknesses=weaknesses,
        grade_prediction=grade_pred,
    )

    if record:
        if not student_id:
            raise click.UsageError("--student-id is required when --record is set.")
        from lemely.core.binding_review import binding_blocks_publication

        if correction.binding is not None and binding_blocks_publication(correction.binding):
            raise click.ClickException(
                f"not recorded: the binding check ended at {correction.binding.verdict}, so some "
                "answers may sit on the wrong questions; run without --record to see the result"
            )
        import datetime

        from lemely.core.history import PaperRecord
        from lemely.io.history_store import HistoryStore

        settings = _get_settings(ctx)
        history_store = HistoryStore(settings.paths.output_dir / "history")
        history_store.append(
            student_id,
            PaperRecord(
                student_id=student_id,
                metadata=correction.metadata,
                awarded_marks=correction.awarded_marks,
                maximum_marks=correction.maximum_marks,
                percentage=grade_pred.percentage,
                grade=grade_pred.grade,
                weak_areas=weaknesses.weak_areas,
                recorded_at=datetime.datetime.now(datetime.UTC).isoformat(),
            ),
        )

    _print_result(ctx, report)


@cli.command("predict-grade")
@click.argument("correction_json", type=click.Path(exists=True, dir_okay=False))
@click.pass_context
def predict_grade_cmd(ctx: click.Context, correction_json: str) -> None:
    from lemely.io.grade_boundaries import GradeBoundaryStore

    correction = _load_correction_result(correction_json)
    store = GradeBoundaryStore()
    boundaries, boundary_source = store.resolve(correction.metadata)
    _print_result(
        ctx, predict_grade(correction, boundaries=boundaries, boundary_source=boundary_source)
    )


@cli.command("compare-performance")
@click.option("--student-id", required=True, help="Student ID to look up in the history store.")
@click.pass_context
def compare_performance_cmd(ctx: click.Context, student_id: str) -> None:
    from lemely.io.history_store import HistoryStore

    settings = _get_settings(ctx)
    store = HistoryStore(settings.paths.output_dir / "history")
    history = store.load(student_id)
    if not history.records:
        raise click.UsageError(f"No history records found for student '{student_id}'.")
    latest = history.records[-1]
    _print_result(ctx, compare_performance(history, latest))


@cli.command("detect-weaknesses")
@click.argument("correction_json", type=click.Path(exists=True, dir_okay=False))
@click.pass_context
def detect_weaknesses_cmd(ctx: click.Context, correction_json: str) -> None:
    correction = _load_correction_result(correction_json)
    _print_result(ctx, summarize_weaknesses(correction))


@cli.command("generate-quiz")
@click.argument("weakness_json", type=click.Path(exists=True, dir_okay=False))
@click.option("--count", type=int, default=5, show_default=True)
@click.option(
    "--use-ai", is_flag=True, help="Generate real questions via Gemini (requires API key)."
)
@click.option(
    "--subject-code", default=None, help="CAIE subject code (e.g. 0625). Required with --use-ai."
)
@click.pass_context
def generate_quiz_cmd(
    ctx: click.Context, weakness_json: str, count: int, use_ai: bool, subject_code: str | None
) -> None:
    report = WeaknessReport.model_validate(_load_json_file(weakness_json))
    if use_ai:
        if not subject_code:
            raise click.UsageError("--subject-code is required when --use-ai is set.")
        from lemely.io.gemini import GeminiClient
        from lemely.io.question_generation import QuestionGenerator

        client = GeminiClient(_get_settings(ctx))
        _print_result(
            ctx, QuestionGenerator(client).generate(report, subject_code=subject_code, count=count)
        )
    else:
        _print_result(ctx, generate_quiz(report, question_count=count))


@cli.command("version")
@click.pass_context
def version_cmd(ctx: click.Context) -> None:
    payload = {
        "lemely": __version__,
        "python": platform.python_version(),
        "dependencies": {
            name: ver
            for name in ("pydantic", "click", "structlog", "google-genai", "PyMuPDF")
            if (ver := _safe_version(name)) is not None
        },
    }
    _print_result(ctx, payload)


@cli.command("doctor")
@click.option("--no-network", is_flag=True, help="Skip the live Gemini ping.")
@click.pass_context
def doctor_cmd(ctx: click.Context, no_network: bool) -> None:
    from lemely.runtime.config import find_removed_config_keys, load_settings
    from lemely.runtime.errors import ConfigError

    checks: list[dict[str, object]] = []

    def record(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    config_path = Path(ctx.obj["config_path"]) if ctx.obj.get("config_path") else None

    # F4 removed two now-orphaned config knobs along with the
    # AI-generated-answer detector they gated (see
    # lemely.runtime.config._REMOVED_CONFIG_KEYS for the exact names).
    # `load_settings` below silently drops either one if still set — via
    # lemely.toml, .env or an env var, the same outcome each way — so a stale
    # config keeps working. This check is what actually tells a developer
    # their config still names a removed key, since nothing else would.
    removed_keys = find_removed_config_keys(toml_path=config_path)
    if removed_keys:
        record(
            "no_removed_config_keys",
            False,
            "lemely.toml, .env or the environment sets removed key(s): "
            + ", ".join(removed_keys)
            + " — the AI-generated-answer detector was removed (F4); delete these",
        )
    else:
        record("no_removed_config_keys", True)

    try:
        settings = load_settings(toml_path=config_path)
        record("config_loads", True)
    except Exception as exc:
        record("config_loads", False, str(exc))
        _print_result(ctx, {"all_passed": False, "checks": checks})
        raise click.exceptions.Exit(ConfigError.exit_code) from exc

    # Tutoring booking email: a mock provider is a warning, never a failure, so
    # dev and CI keep a passing doctor (`ok=True`; the line carries the warning).
    from lemely.web.tutoring_email import doctor_lines

    for line in doctor_lines(settings):
        record("tutoring_email", True, line)

    # F1 (Gemini 3.x migration): surface what model_for() actually resolves to
    # per task tag, so a config mistake (e.g. escalation falling back to the
    # global 2.5 model) is visible without reading lemely.toml by hand.
    # The table also lists the cascade's own strong model and the binding step's
    # models (the label binder's reads, or the gated legacy binder's one retry),
    # which are named directly rather than through model_for(), so the pricing
    # and key checks below cover every model a run can call. The web startup
    # check reads the same table.
    from lemely.io.binding.orchestrate import binding_status
    from lemely.io.model_table import configured_models as configured_models_for

    configured_models = configured_models_for(settings)
    model_table = ", ".join(f"{tag}={model}" for tag, model in configured_models.items())
    if "escalation" not in configured_models:
        model_table += ", escalation=(off)"
    record("gemini_model_table", True, detail=model_table)

    # Sub-project C: the Gemini key is needed only when some task tag resolves to a gemini-
    # model (every tag defaults to claude- now). Accept GEMINI_API_KEY (standard) or
    # LEMELY_GEMINI_API_KEY (prefixed).
    gemini_tags = [t for t, m in configured_models.items() if m.startswith("gemini-")]
    has_key = bool((settings.gemini_api_key is not None) or os.environ.get("GEMINI_API_KEY"))
    record(
        "gemini_api_key",
        has_key or not gemini_tags,
        detail=(
            ""
            if has_key or not gemini_tags
            else "no GEMINI_API_KEY set but task tag(s) "
            + ", ".join(f"{t}={configured_models[t]}" for t in gemini_tags)
            + " use a gemini- model"
        ),
    )

    # Cost-ladder A1: a claude- model configured for any task tag needs
    # ANTHROPIC_API_KEY, or every call to it fails at first use, so this is
    # fatal (not advisory) whenever any tag in the table resolves to one.
    from lemely.runtime.config import anthropic_key_missing_tags

    claude_tags = anthropic_key_missing_tags(settings, configured_models)
    record(
        "anthropic_api_key",
        not claude_tags,
        detail=(
            ""
            if not claude_tags
            else "no ANTHROPIC_API_KEY set but task tag(s) "
            + ", ".join(f"{t}={configured_models[t]}" for t in claude_tags)
            + " use a claude- model; set ANTHROPIC_API_KEY (or LEMELY_ANTHROPIC_API_KEY)"
        ),
    )

    # The LLM mark-scheme fallback (the fin4 parse) is Claude-only and off until switched on.
    # A local run (no environment) sends it through the Claude gateway the local wrapper
    # provides, so switched on without a gateway URL it would refuse every call.
    scheme_gemini = settings.gemini
    if not scheme_gemini.mark_scheme_fallback_enabled:
        scheme_ok, scheme_detail = (
            True,
            "off (mark_scheme_fallback_enabled = false): a scheme the deterministic parser "
            "cannot read fails as before",
        )
    elif settings.environment is None and not settings.anthropic_base_url:
        scheme_ok, scheme_detail = (
            False,
            "on, but this is a local run and ANTHROPIC_BASE_URL (or LEMELY_ANTHROPIC_BASE_URL) "
            "is not set: the local wrapper's Claude gateway is required",
        )
    else:
        scheme_ok, scheme_detail = (
            True,
            f"on, model {scheme_gemini.model_for('mark_scheme')}"
            + (" via the local gateway" if settings.environment is None else ""),
        )
    record("mark_scheme_fallback", scheme_ok, detail=scheme_detail)

    # Spec 2026-10-19 §2a: page images for claude- tags go to the Files API, which a
    # workspace-scoped key can read back. A standard key cannot report its workspace,
    # so this stays a static advisory.
    # Only the calls that carry page images (extraction and the binding reads) upload.
    if claude_tags_any := [
        t
        for t, m in configured_models.items()
        if m.startswith("claude-") and (t == "extraction" or t.startswith("binding"))
    ]:
        record(
            "claude_files_workspace",
            True,
            detail=(
                "claude_files_api is on: page images for "
                + ", ".join(claude_tags_any)
                + " are uploaded (1 h expiry, deleted at job end; not ZDR-eligible). "
                "A standard key cannot report its workspace: confirm ANTHROPIC_API_KEY "
                "belongs to the dedicated Lemely workspace."
                if settings.gemini.claude_files_api
                else "claude_files_api is off: page images are sent inline"
            ),
        )

    # How answers are tied to questions and what that costs per extraction; not
    # ok when the binding step's second read would be the first read again (same
    # model, same thinking level), which pays twice for one opinion. Advisory.
    binding_ok, binding_detail = binding_status(settings)
    record("binding", binding_ok, detail=binding_detail)

    # US-026: the $14 total_usd_ceiling is only as honest as the pricing table
    # it's ledgered against — warn (advisory, never fatal) once the 3.8/
    # 3.6-flash promotional rate is close to lapsing to the real, doubled
    # rate, so a developer notices before the ceiling starts guarding a stale
    # price. See FLASH_3X_PROMO_END_DATE / promo_pricing_status in gemini.py.
    from lemely.io.gemini import fallback_pricing_status, promo_pricing_status

    promo_ok, promo_detail = promo_pricing_status(settings)
    record("gemini_promo_pricing_window", promo_ok, detail=promo_detail)

    # US-034: names any configured model that would silently resolve through
    # the unrecognised-model pricing fallback (billed at gemini-2.5-flash's
    # rate) instead of an exact or promo-dated row. Advisory, never fatal —
    # see fallback_pricing_status's docstring in gemini.py.
    fallback_ok, fallback_detail = fallback_pricing_status(settings, configured_models)
    record("gemini_fallback_pricing", fallback_ok, detail=fallback_detail)

    # Spec 2026-10-19 §3: every tag's provider, model, effort and price row. A claude-
    # tag with no row is fatal (its calls fail closed); a Gemini tag with no row only
    # warns (it is priced through the fallback, as gemini_fallback_pricing says).
    from lemely.io.gemini import _today
    from lemely.io.model_table import model_rows

    rows = model_rows(settings, on=_today())
    record(
        "llm_price_table",
        all(r.price is not None for r in rows),
        detail="; ".join(
            f"{r.tag}={r.provider}:{r.model} effort={r.effort} price={r.price or 'NO ROW'}"
            for r in rows
        ),
    )
    unpriced_claude = [r.tag for r in rows if r.provider == "anthropic" and r.price is None]
    record(
        "claude_price_rows",
        not unpriced_claude,
        detail=""
        if not unpriced_claude
        else "no price row for the claude- model of: "
        + ", ".join(unpriced_claude)
        + "; every call to it fails closed",
    )

    # US-035: an unreadable gemini_spend.json already logged a warning
    # (`CostLedger._read`'s `cost_ledger_corrupt` event) but had zero code
    # consumers, so the $14 USD ceiling read $0.00 forever after one corrupt
    # write with nothing able to act on it — logged, but not consumed. The
    # absent/corrupt separation and the warning both already existed; this
    # check gives a caller (here, `doctor`) an observable it can act on.
    # Advisory, never fatal — the ledger is
    # dev-only and fail-closed here was explicitly rejected (it could wedge
    # a funded sweep on a transient disk error with no production blast
    # radius to justify that). Same path GeminiClient's default ledger uses
    # (`lemely/io/gemini.py`'s `_DefaultLedger`).
    from lemely.io.cost_ledger import ledger_status

    ledger_ok, ledger_detail = ledger_status(settings.paths.output_dir / "gemini_spend.json")
    record("gemini_cost_ledger", ledger_ok, detail=ledger_detail)

    record(
        "sources_dir_readable",
        settings.paths.sources_dir.exists() and os.access(settings.paths.sources_dir, os.R_OK),
        detail=str(settings.paths.sources_dir),
    )
    out = settings.paths.output_dir
    try:
        out.mkdir(parents=True, exist_ok=True)
        record("output_dir_writable", os.access(out, os.W_OK), detail=str(out))
    except OSError as exc:
        record("output_dir_writable", False, str(exc))

    cache = settings.paths.cache_dir
    try:
        cache.mkdir(parents=True, exist_ok=True)
        record("cache_dir_writable", os.access(cache, os.W_OK), detail=str(cache))
    except OSError as exc:
        record("cache_dir_writable", False, str(exc))

    # Advisory, never fatal (see `advisory_checks` at the bottom of this
    # command): a fresh clone has no Google Application Default Credentials,
    # and failing `doctor` over that would red every developer machine for a
    # subsystem only the web upload/avatar routes touch. `check_storage` also
    # honours `--no-network`, which a bare `google.auth.default()` call here
    # would not — it would reach for credentials in the one mode that promises
    # not to.
    from lemely.io.storage import (
        check_corpus_storage,
        check_storage,
        check_tutor_evidence_storage,
    )

    storage_ok, storage_detail = check_storage(settings, no_network=no_network)
    record("storage_backend", storage_ok, detail=storage_detail)
    # Advisory for the same reasons. The evidence bucket is its own line because
    # it is judged by the backend's privacy-and-owner check, not by a reachable
    # bucket: a deploy that skipped the bootstrap otherwise looks healthy here
    # while every tutor document upload answers 503.
    evidence_ok, evidence_detail = check_tutor_evidence_storage(settings, no_network=no_network)
    record("tutor_evidence_storage", evidence_ok, detail=evidence_detail)
    # The two corpus buckets (exam files), judged the same way for the same reason.
    corpus_ok, corpus_detail = check_corpus_storage(settings, no_network=no_network)
    record("corpus_storage", corpus_ok, detail=corpus_detail)

    # Advisory, like storage: this build ships without VAPID keys and that is
    # a supported state (D5.9 §4) — the inbox keeps working and push simply
    # stays unavailable. Asking the transport rather than counting settings
    # fields keeps this check and the runtime's own answer from disagreeing.
    from lemely.web.push import VapidPushTransport

    push_transport = VapidPushTransport(settings.push)
    try:
        push_available = push_transport.available
    finally:
        push_transport.close()
    record(
        "push_transport",
        push_available,
        (
            f"VAPID keys configured; subject {settings.push.vapid_subject}"
            if push_available
            else "no VAPID keys configured; push unavailable, inbox still works. "
            "Run `lemely push-keygen` and see docs/push-notifications.md"
        ),
    )

    try:
        import gradio  # noqa: F401

        record("gradio_extra_installed", True)
    except ModuleNotFoundError:
        record(
            "gradio_extra_installed",
            False,
            "lemely ui will not work; install with `pip install lemely[ui]`",
        )

    if not no_network:
        if not gemini_tags:
            record("gemini_reachable", True, "no task tag uses a gemini- model; not checked")
        elif not has_key:
            record(
                "gemini_reachable",
                False,
                "no API key configured; set GEMINI_API_KEY or pass --no-network to skip",
            )
        else:
            from lemely.io.gemini import GeminiClient

            try:
                GeminiClient(settings).check_reachable()
                record("gemini_reachable", True, "models.list() ok")
            except Exception as exc:
                # Any failure (auth, network, SDK) is a reachability failure to report.
                record("gemini_reachable", False, str(exc))

    # Checks that describe an optional subsystem rather than a broken install:
    # `lemely ui` needs the [ui] extra, object storage is only reached by
    # the web app's avatar/upload routes, and web push only needs keys once a
    # deployment wants real pushes. All three are reported honestly and none
    # decides the exit code. Nor does `binding`: a second read that repeats the
    # first wastes a call, it does not break extraction.
    advisory_checks = {
        "binding",
        "claude_files_workspace",
        "gradio_extra_installed",
        "storage_backend",
        "tutor_evidence_storage",
        "corpus_storage",
        "push_transport",
        "no_removed_config_keys",
        "gemini_promo_pricing_window",
        "gemini_fallback_pricing",
        "llm_price_table",
        "gemini_cost_ledger",
    }
    fatal_checks = [c for c in checks if c["name"] not in advisory_checks]
    all_passed = all(c["ok"] for c in fatal_checks)

    _print_result(ctx, {"all_passed": all_passed, "checks": checks})

    if not all_passed:
        raise click.exceptions.Exit(ConfigError.exit_code)


@cli.command("extract-answers")
@click.option(
    "--mark-scheme", "mark_scheme", required=True, type=click.Path(exists=True, dir_okay=False)
)
@click.option(
    "--scan",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Scanned student paper (PDF, PNG, or JPG).",
)
@click.option(
    "--on-error", type=click.Choice(["continue", "fail"]), default="fail", show_default=True
)
@click.option(
    "--detect-metadata",
    is_flag=True,
    help="Derive ExamMetadata from scan via Gemini vision and cross-check against mark scheme.",
)
@click.pass_context
def extract_answers_cmd(
    ctx: click.Context,
    mark_scheme: str,
    scan: str,
    on_error: str,
    detect_metadata: bool,
) -> None:
    from lemely.core.loose_schemas import MarkScheme
    from lemely.io.answer_extraction import GeminiAnswerExtractor
    from lemely.io.gemini import GeminiClient, script_cost_scope

    settings = _get_settings(ctx)
    client = GeminiClient(settings)
    ms = MarkScheme.model_validate(_load_json_file(mark_scheme))

    with script_cost_scope(settings, script_key=f"cli:{Path(scan).name}"):
        if detect_metadata and ms.metadata is not None:
            from lemely.core.schemas import ExamMetadata
            from lemely.io.scan_metadata import ScanMetadataExtractor, cross_check_metadata

            scan_meta = ScanMetadataExtractor(client)(Path(scan))
            raw_month = ms.metadata.session_month
            ms_exam_meta = ExamMetadata(
                subject_code=ms.metadata.subject_code or "",
                paper_number=ms.metadata.paper_number or 0,
                paper_variant=ms.metadata.paper_variant or 0,
                session_month=raw_month.value if raw_month is not None else "May/June",
                session_year=ms.metadata.session_year,
            )
            cross_check_metadata(scan_meta, ms_exam_meta)

        extractor = GeminiAnswerExtractor(client)
        result = extractor(scan_path=Path(scan), mark_scheme=ms)
    _print_result(ctx, result)


@cli.command("study-plan")
@click.option("--student-id", required=True, help="Student ID to load history for.")
@click.option("--weekly-hours", type=float, required=True, help="Hours available per week.")
@click.option(
    "--profile",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Optional StudentProfile JSON file.",
)
@click.option("--use-ai", is_flag=True, help="Enrich plan with AI narrative (requires API key).")
@click.pass_context
def study_plan_cmd(
    ctx: click.Context,
    student_id: str,
    weekly_hours: float,
    profile: str | None,
    use_ai: bool,
) -> None:
    import datetime

    from lemely.core.study import StudentProfile
    from lemely.core.study_plan import build_study_plan
    from lemely.io.history_store import HistoryStore

    settings = _get_settings(ctx)
    store = HistoryStore(settings.paths.output_dir / "history")
    history = store.load(student_id)
    profile_obj = StudentProfile.model_validate(_load_json_file(profile)) if profile else None
    subject_code = profile_obj.subjects[0] if (profile_obj and profile_obj.subjects) else "unknown"
    weaknesses = aggregate_weaknesses_from_history(history)
    plan = build_study_plan(
        student_id,
        subject_code,
        weekly_hours=weekly_hours,
        now=datetime.datetime.now(datetime.UTC),
        weaknesses=weaknesses.weak_areas,
    )
    if use_ai:
        from lemely.io.gemini import GeminiClient
        from lemely.io.study_plan_ai import StudyPlanNarrator

        plan = StudyPlanNarrator(GeminiClient(settings)).narrate(plan)
    _print_result(ctx, plan)


@cli.command("check-integrity")
@click.option(
    "--answers",
    "answers_json",
    required=True,
    type=click.Path(exists=True, dir_okay=False),
    help="ExtractedAnswers JSON file.",
)
@click.option(
    "--mark-scheme", "mark_scheme", required=True, type=click.Path(exists=True, dir_okay=False)
)
@click.pass_context
def check_integrity_cmd(ctx: click.Context, answers_json: str, mark_scheme: str) -> None:
    from lemely.core.integrity_schemas import IntegrityReport
    from lemely.core.loose_schemas import MarkScheme
    from lemely.core.plagiarism import PlagiarismChecker

    settings = _get_settings(ctx)
    ea = ExtractedAnswers.model_validate(_load_json_file(answers_json))
    ms = MarkScheme.model_validate(_load_json_file(mark_scheme))
    checker = PlagiarismChecker(settings.integrity.plagiarism_threshold)

    answer_map: dict[str, str] = {str(a.question_id): (a.answer or "") for a in ea.answers}
    expected_map: dict[str, str] = {}
    for q in ms.questions:
        key = str(q.id)
        points = q.answer_points or []
        expected_map[key] = " ".join(str(p) for p in points)

    findings = []
    for qid, student_text in answer_map.items():
        expected_text = expected_map.get(qid, "")
        if student_text and expected_text:
            findings.append(checker.check(qid, student_text, expected_text))

    report = IntegrityReport(
        findings=findings,
        needs_teacher_review=any(f.flagged for f in findings),
    )
    _print_result(ctx, report)


@cli.command("teacher-quiz")
@click.option("--subject", required=True, help="CAIE subject code (e.g. 0625).")
@click.option("--topics", multiple=True, help="Target topics (repeat for multiple).")
@click.option(
    "--count", type=int, default=10, show_default=True, help="Number of questions to build."
)
@click.pass_context
def teacher_quiz_cmd(
    ctx: click.Context,
    subject: str,
    topics: tuple[str, ...],
    count: int,
) -> None:
    from lemely.core.schemas import WeakArea, WeaknessReport
    from lemely.io.gemini import GeminiClient
    from lemely.io.question_generation import QuestionGenerator
    from lemely.io.teacher_quiz import TeacherQuizBuilder

    settings = _get_settings(ctx)
    client = GeminiClient(settings)
    generator = QuestionGenerator(client)
    weak_areas = [
        WeakArea(topic=t, lost_marks=1, maximum_marks=1, accuracy=0.0, question_ids=[])
        for t in topics
    ]
    weaknesses = WeaknessReport(weak_areas=weak_areas)
    builder = TeacherQuizBuilder(generator)
    _print_result(ctx, builder.build(subject, weaknesses, count=count, topics=list(topics)))


@cli.command("audit-bindings")
@click.option(
    "--since",
    type=click.DateTime(formats=["%Y-%m-%d"]),
    default=None,
    help="Only attempts recorded on or after this date (YYYY-MM-DD, UTC).",
)
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    default=None,
    help="Audit at most N attempts, newest first.",
)
@click.option(
    "--origin",
    type=click.Choice(["upload", "any"]),
    default="upload",
    show_default=True,
    help=(
        "Which attempts to audit. 'upload' keeps past-paper attempts that came from an "
        "uploaded scan (quizzes are typed answers and cannot be misbound). That leaves out "
        "past-paper attempts stored without an upload link. Pass 'any' to audit those too, "
        "and quizzes."
    ),
)
@click.pass_context
def audit_bindings_cmd(
    ctx: click.Context, since: datetime | None, limit: int | None, origin: str
) -> None:
    """List stored attempts whose answers look bound to the wrong questions.

    Read-only: reports, never changes a row. Runs two checks on each stored
    attempt (answers of the wrong kind, and a run of answers holding the value
    of a neighbouring question) against its mark scheme.
    """
    from datetime import UTC

    from sqlalchemy.exc import InterfaceError, OperationalError

    from lemely.db.binding_audit import audit_attempts, load_attempts
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from lemely.db.session import get_sessionmaker

    settings = _get_settings(ctx)
    session_factory = get_sessionmaker(settings)
    corpus = SchemeCorpusRepository(session_factory)
    since_utc = since.replace(tzinfo=UTC) if since is not None else None
    try:
        session = session_factory()
        try:
            attempts = load_attempts(
                session, since=since_utc, limit=limit, uploaded_only=origin == "upload"
            )
            report = audit_attempts(attempts, corpus.find_for)
        finally:
            session.close()
    except (OperationalError, InterfaceError) as exc:
        click.echo(
            f"Cannot read the database: {exc.__class__.__name__}. Check the database settings.",
            err=True,
        )
        raise click.exceptions.Exit(ExternalServiceError.exit_code) from exc

    if ctx.obj.get("json_output", False):
        _dump_json(report.as_json())
        return

    scope = (
        "attempts that came from an uploaded scan"
        if origin == "upload"
        else "all stored attempts, quizzes included"
    )
    click.echo(f"Audited {scope}.")
    for s in report.suspects:
        click.echo(
            f"attempt {s.attempt_id}  user {s.user_id}  {s.paper}  recorded {s.recorded_at}  "
            f"{s.awarded_marks}/{s.maximum_marks}  failed {', '.join(s.failed_checks)}"
        )
        for detail in s.details:
            click.echo(f"    {detail}")
    click.echo("")
    click.echo(f"Suspect attempts: {len(report.suspects)}")
    click.echo(
        f"Attempts with only question-level failures (not listed): {report.question_scope_only}"
    )
    click.echo(f"Selected: {report.selected}")
    click.echo(f"Audited: {report.audited}")
    click.echo(f"Skipped, mark scheme not found: {report.scheme_not_found}")
    click.echo(f"Skipped, stored paper identity unreadable: {report.unreadable_identity}")
    click.echo(f"Skipped, nothing answered: {report.no_answers}")
    click.echo(f"Skipped, no paper identity stored: {report.no_paper_identity}")
    click.echo(
        f"Skipped, stored question ids do not match the mark scheme: {report.scheme_mismatch}"
    )
    click.echo(
        f"Audited with the newest session year assumed (no year stored): {report.year_assumed}"
    )
    click.echo(
        "Audited but not judgeable (too few numeric answers for the shift check): "
        f"{report.not_judgeable}"
    )
    click.echo(
        "Each attempt is checked against the scheme the corpus holds for that paper today, "
        "which can differ from the one used at marking time (a scheme the student supplied, "
        "or one re-parsed since). With no session year stored, the lookup takes the newest "
        "year's scheme for that paper."
    )
    click.echo(
        "Not listed does not mean correctly bound: the checks only see questions with "
        "numeric expected answers, so short shifts and papers with few of them pass unseen."
    )


@cli.group("tutoring")
def tutoring_group() -> None:
    """Tutoring marketplace maintenance."""


@tutoring_group.command("recompute-ratings")
@click.option(
    "--tutor",
    "tutor",
    default=None,
    help="Recompute only this tutor profile id (default: every tutor).",
)
@click.pass_context
def tutoring_recompute_ratings_cmd(ctx: click.Context, tutor: str | None) -> None:
    """Rewrite stored tutor ratings (rating_sum, rating_count, rank_score) from reviews."""
    from lemely.app.tutoring_cli import recompute_ratings_command
    from lemely.db.session import get_sessionmaker

    recompute_ratings_command(
        get_sessionmaker(_get_settings(ctx)),
        tutor=tutor,
        json_output=bool(ctx.obj.get("json_output", False)),
    )


@cli.group("admin")
def admin_group() -> None:
    """Operator tools for a shared environment."""


@admin_group.command("purge-users")
@click.option(
    "--keep-domain",
    "keep_domains",
    multiple=True,
    help="Email domain whose verified accounts survive (repeatable). Default: "
    "[access] allowed_email_domains.",
)
@click.option(
    "--execute",
    is_flag=True,
    help="Actually delete. Without it this is a dry run that deletes nothing.",
)
@click.option(
    "--include-unverified-allowlisted",
    is_flag=True,
    help="Also delete keep-domain accounts whose email was never verified (kept by default).",
)
@click.option(
    "--i-know-this-is-production",
    "allow_production",
    is_flag=True,
    help="Override the refusal on a target positively detected as production.",
)
@click.option(
    "--target-is-unrecognised",
    "allow_unrecognised",
    is_flag=True,
    help="Override the refusal on a target that is not local, staging or production.",
)
@click.pass_context
def admin_purge_users_cmd(
    ctx: click.Context,
    keep_domains: tuple[str, ...],
    execute: bool,
    include_unverified_allowlisted: bool,
    allow_production: bool,
    allow_unrecognised: bool,
) -> None:
    """Delete every account outside the allow-list, with its data (staging only)."""
    from lemely.app.purge_cli import purge_users_command

    code = purge_users_command(
        _get_settings(ctx),
        keep_domains=keep_domains,
        execute=execute,
        include_unverified_allowlisted=include_unverified_allowlisted,
        allow_production=allow_production,
        allow_unrecognised=allow_unrecognised,
        json_output=bool(ctx.obj.get("json_output", False)),
    )
    if code:
        ctx.exit(code)


@cli.group("question-bank")
def question_bank_group() -> None:
    """Question-bank survey and generated-question import (P3.5 chunk B)."""


@question_bank_group.command("survey-past-papers")
@click.pass_context
def question_bank_survey_cmd(ctx: click.Context) -> None:
    """Report how many bank-ready questions exist in the parsed mark-scheme corpus.

    Reporting only: docs/quiz-model.md §2 and BUILD/DECISIONS.md D3.7 record
    that persisting past-paper questions is blocked on a question-paper stem
    extractor that does not exist yet, so this command never writes to the
    question bank. It always prints the real counts, including the zeros.
    """
    from lemely.db.question_bank_repo import survey_past_paper_questions
    from lemely.db.session import get_sessionmaker

    settings = _get_settings(ctx)
    report = survey_past_paper_questions(get_sessionmaker(settings))

    if ctx.obj.get("json_output", False):
        _dump_json(
            {
                "markSchemesScanned": report.mark_schemes_scanned,
                "parseFailures": report.parse_failures,
                "leafQuestionsSeen": report.leaf_questions_seen,
                "produced": report.produced,
                "skippedNoPrompt": report.skipped_no_prompt,
                "topicHintsPresent": report.topic_hints_present,
                "bandDistribution": report.band_distribution,
                "explanation": report.explanation(),
            }
        )
        return

    click.echo(f"Mark schemes scanned: {report.mark_schemes_scanned}")
    if report.parse_failures:
        click.echo(f"Parse failures (skipped, malformed payload): {report.parse_failures}")
    click.echo(f"Leaf questions seen: {report.leaf_questions_seen}")
    click.echo(f"Produced: {report.produced}")
    click.echo(f"Skipped (no prompt text): {report.skipped_no_prompt}")
    click.echo(f"Topic hints present: {report.topic_hints_present}")
    click.echo(f"Band distribution (inferred from marks): {report.band_distribution}")
    click.echo("")
    click.echo(report.explanation())


@question_bank_group.command("classify-topics")
@click.option("--subject", default=None, help="Restrict to one subject code, e.g. 0625.")
@click.option(
    "--reclassify",
    is_flag=True,
    help="Re-derive rows that already carry a topic (use after editing the taxonomy).",
)
@click.option("--dry-run", is_flag=True, help="Report what would change without writing.")
@click.pass_context
def question_bank_classify_topics_cmd(
    ctx: click.Context, subject: str | None, reclassify: bool, dry_run: bool
) -> None:
    """Backfill ``question_bank.topic`` from the CAIE syllabus taxonomies (P4.2).

    Deterministic and free: keyword scoring against the ``subject_topics``
    table (:mod:`lemely.io.syllabus_topics`), no Gemini call. Idempotent
    unless ``--reclassify`` is passed.

    Only ``high``- and ``medium``-confidence matches are written; ``low`` ones
    are counted and discarded (``lemely.core.topics.WRITABLE_BANDS`` explains
    why). The printed counters are the honest yield, zeros included.
    """
    from lemely.db.question_bank_repo import classify_bank_topics
    from lemely.db.session import get_sessionmaker

    settings = _get_settings(ctx)
    report = classify_bank_topics(
        get_sessionmaker(settings),
        subject_code=subject,
        reclassify=reclassify,
        dry_run=dry_run,
    )

    if ctx.obj.get("json_output", False):
        _dump_json(
            {
                "rowsExamined": report.rows_examined,
                "alreadyClassified": report.already_classified,
                "assigned": report.assigned,
                "skippedLowConfidence": report.skipped_low_confidence,
                "unclassified": report.unclassified,
                "noTaxonomy": report.no_taxonomy,
                "coverage": round(report.coverage, 4),
                "bandDistribution": report.band_distribution,
                "labelDistribution": report.label_distribution,
                "dryRun": dry_run,
            }
        )
        return

    if dry_run:
        click.echo("DRY RUN — nothing written.")
    click.echo(f"Rows examined: {report.rows_examined}")
    click.echo(f"Already classified (left alone): {report.already_classified}")
    click.echo(f"Assigned: {report.assigned}")
    click.echo(f"Skipped (low confidence, left NULL): {report.skipped_low_confidence}")
    click.echo(f"Unclassified (no confident match): {report.unclassified}")
    if report.no_taxonomy:
        click.echo(f"Skipped (no bundled syllabus for subject): {report.no_taxonomy}")
    click.echo(f"Coverage: {report.coverage:.1%}")
    click.echo(f"Confidence bands (assigned only): {report.band_distribution}")
    click.echo(f"Distinct topics assigned: {len(report.label_distribution)}")


@question_bank_group.command("link-papers")
@click.option("--dry-run", is_flag=True, help="Report what would change without writing.")
@click.pass_context
def question_bank_link_papers_cmd(ctx: click.Context, dry_run: bool) -> None:
    """Fill ``question_bank.paper_id`` for banked past-paper questions (P4.4).

    P4.1 banked real past-paper questions without creating ``Paper`` rows, so
    every one of them was left unlinked. P4.4 made that link load-bearing: a
    placement duration estimate is derived from the paper's transcribed
    duration and mark total, reachable only through this column (D4.6 §5).
    Until this runs, placement reports ``no_eligible_questions`` for every
    subject.

    Deterministic and free — the paper identity is parsed from each row's
    ``source_question_id`` (which already carries the source PDF's filename),
    never inferred. Rows whose stem does not parse are counted and left
    unlinked. Idempotent: only NULL ``paper_id`` rows are considered.
    """
    from lemely.db.question_bank_repo import QuestionBankService
    from lemely.db.session import get_sessionmaker

    settings = _get_settings(ctx)
    outcome = QuestionBankService(get_sessionmaker(settings)).link_past_paper_rows(dry_run=dry_run)

    if ctx.obj.get("json_output", False):
        _dump_json(
            {
                "considered": outcome.considered,
                "linked": outcome.linked,
                "papersCreated": outcome.papers_created,
                "unparseable": outcome.unparseable,
                "noSubjectTaxonomy": outcome.no_subject_taxonomy,
                "dryRun": dry_run,
            }
        )
        return

    if dry_run:
        click.echo("DRY RUN — nothing written.")
    click.echo(f"Rows considered (past_paper, paper_id IS NULL): {outcome.considered}")
    click.echo(f"Linked: {outcome.linked}")
    click.echo(f"Paper rows created: {outcome.papers_created}")
    click.echo(f"Unparseable source_question_id (left unlinked): {outcome.unparseable}")
    click.echo(f"Skipped (no bundled syllabus for subject): {outcome.no_subject_taxonomy}")


@question_bank_group.command("import-generated")
@click.option(
    "--questions-dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Directory of GeneratedQuiz JSON files (default: <output_dir>/questions).",
)
@click.pass_context
def question_bank_import_generated_cmd(ctx: click.Context, questions_dir: str | None) -> None:
    """Import on-disk GeneratedQuiz files into the question bank (one-shot).

    docs/quiz-model.md §2: existing files are imported once with
    owner_id=NULL; the disk path stays dead afterwards until a later cleanup
    removes it. Prints real counts, including the zero when the directory
    does not exist or holds nothing yet.
    """
    from lemely.db.question_bank_repo import QuestionBankService, import_generated_quiz_files
    from lemely.db.session import get_sessionmaker

    settings = _get_settings(ctx)
    directory = Path(questions_dir) if questions_dir else settings.paths.output_dir / "questions"
    service = QuestionBankService(get_sessionmaker(settings))
    result = import_generated_quiz_files(service, directory)

    if ctx.obj.get("json_output", False):
        _dump_json(
            {
                "directory": str(directory),
                "filesRead": result.files_read,
                "rowsCreated": result.rows_created,
                "skipped": [{"path": str(s.path), "reason": s.reason} for s in result.skipped],
            }
        )
        return

    click.echo(f"Directory: {directory}")
    click.echo(f"Files read: {result.files_read}")
    click.echo(f"Rows created: {result.rows_created}")
    click.echo(f"Skipped (malformed): {len(result.skipped)}")
    for s in result.skipped:
        click.echo(f"  - {s.path}: {s.reason}")


@question_bank_group.command("ingest-question-papers")
@click.argument("qp_dir", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--schemes-dir",
    type=click.Path(exists=True, file_okay=False),
    default=None,
    help="Directory of parsed MarkScheme JSON (default: <output_dir>/schemes).",
)
@click.pass_context
def question_bank_ingest_question_papers_cmd(
    ctx: click.Context, qp_dir: str, schemes_dir: str | None
) -> None:
    """Deterministically extract question-paper PDFs under QP_DIR and bank them (P4.1).

    Closes the D3.7 prerequisite: pairs each extracted question-paper leaf
    with its matching mark-scheme question (by ref) from the parsed-scheme
    cache and writes real `source=past_paper` bank rows. Never invents a
    question the mark scheme can't grade and never banks a stem that
    depends on a figure it cannot represent — every exclusion is counted
    and printed by reason, honestly, not hidden. Safe to re-run.
    """
    from lemely.db.question_bank_repo import QuestionBankService
    from lemely.db.session import get_sessionmaker
    from lemely.io.question_papers import ingest_question_papers_dir

    settings = _get_settings(ctx)
    schemes_directory = Path(schemes_dir) if schemes_dir else settings.paths.output_dir / "schemes"
    service = QuestionBankService(get_sessionmaker(settings))
    report = ingest_question_papers_dir(service, qp_dir, schemes_directory)

    if ctx.obj.get("json_output", False):
        _dump_json(
            {
                "papersScanned": report.papers_scanned,
                "papersExtractFailed": report.papers_extract_failed,
                "papersNoScheme": report.papers_no_scheme,
                "papersReconcileMismatch": report.papers_reconcile_mismatch,
                "leavesExamined": report.leaves_examined,
                "produced": report.produced,
                "skippedAlreadyBanked": report.skipped_already_banked,
                "skippedFigure": report.skipped_figure,
                "skippedNoSchemeMatch": report.skipped_no_scheme_match,
                "skippedNoMarkingPoints": report.skipped_no_marking_points,
                "skippedMarksMismatch": report.skipped_marks_mismatch,
                "extractFailures": report.extract_failures,
                "noSchemePapers": report.no_scheme_papers,
                "reconcileMismatchPapers": report.reconcile_mismatch_papers,
            }
        )
        return

    click.echo(f"Question papers scanned: {report.papers_scanned}")
    click.echo(f"Extraction failures: {report.papers_extract_failed}")
    click.echo(f"No paired mark scheme found: {report.papers_no_scheme}")
    click.echo(
        f"Reconcile mismatch (extracted total != stated total): {report.papers_reconcile_mismatch}"
    )
    click.echo(f"Leaves examined: {report.leaves_examined}")
    click.echo(f"Produced (banked): {report.produced}")
    click.echo(f"Skipped — already banked: {report.skipped_already_banked}")
    click.echo(f"Skipped — has_figure: {report.skipped_figure}")
    click.echo(f"Skipped — no scheme match / container: {report.skipped_no_scheme_match}")
    click.echo(f"Skipped — no marking points: {report.skipped_no_marking_points}")
    click.echo(f"Skipped — marks mismatch: {report.skipped_marks_mismatch}")
    if report.extract_failures:
        click.echo("Extraction failures:")
        for line in report.extract_failures:
            click.echo(f"  - {line}")
    if report.reconcile_mismatch_papers:
        click.echo("Reconcile-mismatch papers:")
        for name in report.reconcile_mismatch_papers:
            click.echo(f"  - {name}")


@cli.command("aggregate-subject")
@click.argument(
    "correction_jsons", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False)
)
@click.option(
    "--on-error", type=click.Choice(["continue", "fail"]), default="fail", show_default=True
)
@click.pass_context
def aggregate_subject_cmd(
    ctx: click.Context,
    correction_jsons: tuple[str, ...],
    on_error: str,
) -> None:
    from lemely.io.subject import aggregate_subject

    papers = [_load_correction_result(p) for p in correction_jsons]
    _print_result(ctx, aggregate_subject(papers))


@cli.command("measure-accuracy")
@click.option(
    "--golden",
    "golden_dir",
    default="tests/golden",
    type=click.Path(file_okay=False),
    show_default=True,
    help="Root directory containing golden test cases.",
)
@click.option(
    "--results-dir",
    default="tests/golden/results",
    type=click.Path(file_okay=False),
    show_default=True,
    help="Directory to write timestamped result JSON.",
)
@click.option(
    "--cache-mode",
    "cache_mode",
    default="read_write",
    type=click.Choice(["read_write", "bypass", "refresh"]),
    show_default=True,
    help=(
        "Gemini response-cache behaviour for this run. Use 'bypass' for "
        "repeat-run churn measurement (M0.3): without it every repeat after "
        "the first is served from cache and the measured churn is 0 by "
        "construction."
    ),
)
@click.option(
    "--arm",
    "arm",
    default=None,
    type=click.Choice(["extract+mark", "oracle+mark"]),
    show_default=True,
    help=(
        "Force every case in this run onto one ablation arm (#28/M0.4), "
        "overriding the default per-case selection by scan_path presence. "
        "'oracle+mark' ignores each case's scan and marks from injected "
        "ground-truth text; 'extract+mark' requires every case to carry a "
        "scan_path and errors otherwise (no silent fallback)."
    ),
)
@click.option(
    "--fail-on-skipped-rereads",
    "fail_on_skipped_rereads",
    is_flag=True,
    default=False,
    help=(
        "Exit non-zero when any crop-and-re-read was skipped by the wall-clock "
        "budget (#263): such a run's marks are timing-dependent, so a sweep meant "
        "for comparison should refuse to publish them."
    ),
)
@click.pass_context
def measure_accuracy_cmd(
    ctx: click.Context,
    golden_dir: str,
    results_dir: str,
    cache_mode: str,
    arm: str | None,
    fail_on_skipped_rereads: bool,
) -> None:
    """Measure correction accuracy against the golden dataset.

    Exits non-zero if any metric falls below its configured target.

    ``--cache-mode`` exists because the bypass seam (M0.2/#26) was reachable
    only from library code: no CLI flag, no settings field, no env var, so the
    single ``default_cache_mode=`` call site in the repo was a unit test.
    An A/A churn floor (M0.3/#27) measured through the default read-write cache
    would report **exactly 0.0 disagreement** — every repeat after the first
    replays the first one's cached responses — and a 0.0 floor makes every
    later A/B delta look "above noise" no matter how small it is (#77).

    The chosen mode is recorded in ``RunManifest.cache_mode`` (#73), which
    reads it back off the client, so the saved run states which cache
    behaviour actually produced it rather than assuming the default.
    """
    from lemely.accuracy.harness import (
        format_report,
        load_golden_cases,
        measure_accuracy,
        save_result,
    )
    from lemely.eval.analyses import coherence_trigger_rate, review_rate
    from lemely.eval.review_gate import evaluate_review_rate_gate
    from lemely.io.gemini import GeminiClient

    settings = _get_settings(ctx)
    golden_path = Path(golden_dir)

    if not golden_path.exists():
        raise click.ClickException(f"Golden directory not found: {golden_path}")

    cases = load_golden_cases(golden_path)
    if not cases:
        raise click.ClickException(f"No golden cases found in {golden_path}")

    # US-037: `load_golden_cases` used to only LOG a dropped case
    # (`golden_case_load_error`/`golden_case_marker_load_error`) with no
    # consumer anywhere — this command would print "Loaded N golden
    # case(s)." and publish an accuracy figure over N as though N were the
    # whole corpus. This command is specifically the one that turns a
    # corpus into a published figure, so it refuses outright rather than
    # recording-and-continuing (the choice a library caller of
    # `measure_accuracy` still has via its `n_unparseable` argument): an
    # operator must fix or remove the offending fixture before this figure
    # means what it claims to mean.
    if cases.unparseable:
        bad = ", ".join(str(p) for p in cases.unparseable)
        raise click.ClickException(
            f"{len(cases.unparseable)} golden case(s) could not be parsed and were "
            f"dropped, which would understate the corpus this run measures against: "
            f"{bad}. Fix or remove them before running measure-accuracy."
        )

    click.echo(f"Loaded {len(cases)} golden case(s). Running accuracy measurement…")

    client = GeminiClient(
        settings,
        default_cache_mode=cast("Literal['read_write', 'bypass', 'refresh']", cache_mode),
    )
    result = measure_accuracy(
        cases,
        client,
        settings,
        arm=cast("Literal['extract+mark', 'oracle+mark'] | None", arm),
        n_unparseable=len(cases.unparseable),
    )
    click.echo(format_report(result, settings.accuracy_eval))

    saved = save_result(result, Path(results_dir))
    click.echo(f"\nResult saved → {saved}")

    # Exit non-zero when any target is missed.
    m = result.metrics
    t = settings.accuracy_eval
    failed = []
    if m.mark_accuracy < t.mark_accuracy_target:
        failed.append(f"mark_accuracy {m.mark_accuracy:.3f} < {t.mark_accuracy_target}")
    if m.mark_accuracy_theory < t.mark_accuracy_target:
        failed.append(
            f"mark_accuracy_theory {m.mark_accuracy_theory:.3f} < {t.mark_accuracy_target}"
        )
    if m.id_match_rate is not None and m.id_match_rate < t.id_match_rate_target:
        failed.append(f"id_match_rate {m.id_match_rate:.3f} < {t.id_match_rate_target}")
    if m.flag_precision_high < t.flag_precision_target:
        failed.append(
            f"flag_precision_high {m.flag_precision_high:.3f} < {t.flag_precision_target}"
        )
    if m.flag_recall < t.flag_recall_target:
        failed.append(f"flag_recall {m.flag_recall:.3f} < {t.flag_recall_target}")
    if fail_on_skipped_rereads and result.reread_skipped_by_budget:
        failed.append(
            f"reread_skipped_by_budget {result.reread_skipped_by_budget} > 0 "
            "(--fail-on-skipped-rereads)"
        )

    # M0.9 (#33): the review-rate two-part ratchet gate. review_rate() must be
    # fed only a dev-split run's records (spec §5). measure_accuracy() always
    # builds a dev-split manifest by default and this command never overrides
    # split, but that is a convention, not a guarantee this function can see
    # for itself — assert it explicitly rather than silently computing a
    # wrong-split rate if that convention ever drifts (matches the explicit
    # check in scripts/check_review_rate_gate.py).
    if result.manifest.split != "dev":
        raise click.ClickException(
            "measure-accuracy: refusing to compute review_rate over a "
            f"'{result.manifest.split}'-split run — review_rate is only defined "
            "over the golden dev split (spec §5)."
        )
    rr = review_rate(result.eval_records)
    gate = evaluate_review_rate_gate(
        rr,
        last_merged_review_rate=t.review_rate_last_merged,
        armed=t.review_rate_ratchet_armed,
        signal_target=t.review_rate_signal_target,
        total_target=t.review_rate_total_target,
        p95_target=t.review_rate_p95_target,
    )
    click.echo(
        "\nReview rate: "
        f"signal={rr['review_rate_signal']:.3f} total={rr['review_rate_total']:.3f} "
        f"per_paper_p95={rr['per_paper_p95']:.3f} "
        f"ratchet_ceiling={gate['ratchet_ceiling']:.3f} "
        f"armed={gate['armed']} (n={rr['n']})"
    )
    if gate["breaches"]:
        click.echo("Review-rate gate breaches:", err=True)
        for b in gate["breaches"]:
            click.echo(f"  ! {b}", err=True)
        if not gate["armed"]:
            click.echo("  (ratchet unarmed — recorded, not blocking)", err=True)
    if gate["blocking_failure"]:
        failed.append("review_rate_gate: " + "; ".join(gate["breaches"]))

    # M1.5 (#40) bullet 4: the coherence gate's own contribution to review
    # volume, measured and reported SEPARATELY from review_rate above —
    # never folded into it, and never fed into the review-rate gate/ratchet.
    # This is reporting only: it does not affect `failed` or the exit code.
    #
    # Read that precisely: it is the coherence_trigger_rate METRIC that is
    # kept out of the gate. The coherence TRIGGER itself is NOT neutral —
    # `_check_coherence` is a fourth OR-branch of `needs_teacher_review`
    # (`correction_ai.py`), so a coherence-flagged leaf also carries the
    # generic "needs_teacher_review" trigger and therefore DOES raise
    # `review_rate_signal` and `review_rate_total`. This line exists to make
    # that cost visible; it does not make the cost zero.
    ctr = coherence_trigger_rate(result.eval_records)
    click.echo(f"Coherence trigger rate: {ctr['coherence_trigger_rate']:.3f} (n={ctr['n']})")

    if failed:
        click.echo("\nTargets missed:", err=True)
        for f in failed:
            click.echo(f"  x {f}", err=True)
        raise click.exceptions.Exit(1)


@cli.command("label")
@click.argument("paper_id")
@click.option(
    "--split",
    type=click.Choice(["train", "dev", "test"]),
    default="train",
    show_default=True,
    help="Split this paper belongs to, recorded in the label manifest (spec §6).",
)
@click.option(
    "--labeller-id",
    default=None,
    help="Labeller identity, recorded in the label manifest. Defaults to $USER.",
)
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", type=int, default=8765, show_default=True)
def label_cmd(paper_id: str, split: str, labeller_id: str | None, host: str, port: int) -> None:
    """Start the two-pass blind labeller server for PAPER_ID (spec §6, M2.3/#46).

    Delegates entirely into :mod:`lemely.labelling` — this command must not
    inline labeller logic here, so the "labeller stays blind to the
    correction pipeline" import-linter contract can target that module
    narrowly rather than this file (which imports the correction pipeline
    for other commands).
    """
    from lemely.labelling.server import run_labeller

    resolved_labeller_id = labeller_id or os.environ.get("USER", "anonymous")
    run_labeller(
        paper_id,
        split=cast("Literal['train', 'dev', 'test']", split),
        labeller_id=resolved_labeller_id,
        host=host,
        port=port,
    )


@cli.command("label-verify")
@click.argument("paper_id")
@click.pass_context
def label_verify_cmd(ctx: click.Context, paper_id: str) -> None:
    """Verify PAPER_ID's tamper-evident label hash chains (spec §6, #46 repair pass 3).

    Exits non-zero if either ``transcription.jsonl`` or ``marking.jsonl`` is
    broken. Without this command, ``verify_chain`` had no production
    caller — a human auditing the label corpus had no way to actually run
    the tamper-evidence check the spec calls for; this just delegates into
    :func:`lemely.labelling.verify.verify_paper_labels`.
    """
    from lemely.labelling.verify import verify_paper_labels

    verification = verify_paper_labels(paper_id)

    if ctx.obj.get("json_output", False):
        _dump_json(
            {
                "paperId": verification.paper_id,
                "ok": verification.ok,
                "files": {
                    name: (
                        None
                        if result is None
                        else {
                            "ok": result.ok,
                            "brokenIndex": result.broken_index,
                            "reason": result.reason,
                        }
                    )
                    for name, result in verification.files.items()
                },
            }
        )
    else:
        click.echo(f"Label chain verification for {paper_id}:")
        for name, result in verification.files.items():
            if result is None:
                click.echo(f"  {name}: no file (skipped)")
            elif result.ok:
                click.echo(f"  {name}: OK")
            else:
                click.echo(f"  {name}: BROKEN at record {result.broken_index} — {result.reason}")

    if not verification.ok:
        raise click.exceptions.Exit(1)


@cli.command("ui")
@click.option("--host", default=None)
@click.option("--port", default=None, type=int)
@click.pass_context
def ui_cmd(ctx: click.Context, host: str | None, port: int | None) -> None:
    from lemely.app.gradio_app import launch
    from lemely.runtime.config import GradioSettings

    settings = _get_settings(ctx)
    if host is not None or port is not None:
        cur = settings.gradio
        settings = settings.model_copy(
            update={
                "gradio": GradioSettings(
                    host=host or cur.host,
                    port=port or cur.port,
                    max_file_size_mb=cur.max_file_size_mb,
                )
            }
        )
    launch(settings)


def main(argv: list[str] | None = None) -> int:
    """Top-level entrypoint used by main.py and console-script."""
    import structlog

    from lemely.runtime.budget_notify import register_budget_ntfy

    register_budget_ntfy()

    # structlog's unconfigured default renders tracebacks with every local variable (rich,
    # ``show_locals``), and ``get_logger().bind(...)`` would freeze onto that default before the
    # ``cli`` group has applied the user's logging options. So configure the safe renderer first,
    # and bind only at the point of use, after the group has reconfigured it.
    configure_logging()
    try:
        # #279: in non-standalone mode Click (8.2+) RETURNS the code of a
        # ``click.exceptions.Exit`` raised by a command (``ctx.exit(n)``, ``raise Exit(n)``)
        # instead of raising it, so dropping the return value turned "Targets missed" into
        # exit 0. No command callback returns a value, so an int here is that exit code;
        # anything else (``None``) is a command that finished normally. The ``except Exit``
        # below still serves Click versions that raise it.
        rv = cli.main(args=argv, standalone_mode=False, prog_name="lemely")
        return rv if isinstance(rv, int) and not isinstance(rv, bool) else 0
    except click.UsageError as exc:
        click.echo(f"Error: {exc.format_message()}", err=True)
        return 2
    except click.ClickException as exc:
        # A deliberate refusal (the purge's safety rails, bad input): the message only, no
        # traceback, so nothing held in a local (settings, keys) can reach a log.
        click.echo(f"Error: {exc.format_message()}", err=True)
        return exc.exit_code
    except click.exceptions.Exit as exc:
        return int(exc.exit_code)
    except LemelyError as exc:
        log = structlog.get_logger().bind(component="cli")
        log.error(
            "lemely_error",
            error_type=type(exc).__name__,
            error=str(exc),
        )
        return exc.exit_code
    except KeyboardInterrupt:
        structlog.get_logger().bind(component="cli").warning("interrupted")
        return 130
    except Exception as exc:
        structlog.get_logger().bind(component="cli").exception(
            "unexpected_error", error_type=type(exc).__name__
        )
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
