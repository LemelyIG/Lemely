"""Settings loader: env > .env > lemely.toml > defaults. extra='forbid' everywhere."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal
from urllib.parse import urlsplit

import structlog
from dotenv import dotenv_values
from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

# A multi-label DNS name (letters, digits, inner hyphens); the matching rule proper is
# ``lemely.core.access`` (``runtime`` may not import ``core``).
_ACCESS_DOMAIN = re.compile(
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
)


def _blank_to_none(value: object) -> object:
    """Map an empty/whitespace-only string to ``None`` so it reads as *unset*.

    Found by P6.10's fresh-clone run. ``docker-compose.yml`` passes optional
    credentials through as ``${GEMINI_API_KEY:-}``, and a shell ``export VAR=``
    does the same thing: the variable is *present* and its value is the empty
    string. Pydantic then builds ``SecretStr("")``, which is not ``None`` — so
    every ``is None`` "not configured" check in the codebase silently reads as
    *configured*, with nothing behind it.

    Two live consequences, both observed on a `make up` stack with no keys
    exported: ``/api/health`` answered ``apiKeyConfigured: true`` while marking
    could not work (making ``docs/deployment.md``'s "or accept
    apiKeyConfigured:false" branch unreachable through Compose), and
    ``GoTrueClient._anon_key`` sent an empty ``apikey`` header instead of
    raising its explicit ``AuthError`` — which local Kong tolerates, so it
    works locally and fails confusingly against Supabase Cloud.

    Applied to the optional *credential* fields only. A blank value there can
    never be meaningful, whereas a blank ordinary string may be.
    """
    if isinstance(value, str) and not value.strip():
        return None
    return value


_ENVIRONMENTS = frozenset({"staging", "production"})


def _empty_is_none(value: object) -> object:
    """An empty or blank string is an unset value (an exported but empty variable)."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _known_environment(value: object) -> object:
    """``staging``/``production``, else ``None`` (read only), never a boot failure (D1).

    An unknown value is logged by its length and type only: it is configuration
    text and the log need not repeat it.
    """
    value = _blank_to_none(value)
    if value is None or (isinstance(value, str) and value in _ENVIRONMENTS):
        return value
    length = len(value) if isinstance(value, str | list | tuple) else None
    structlog.get_logger(__name__).warning(
        "environment_unknown", length=length, type=type(value).__name__
    )
    return None


#: An optional secret where a blank env var means "not set" — see :func:`_blank_to_none`.
OptionalSecret = Annotated[SecretStr | None, BeforeValidator(_blank_to_none)]
#: The plain-text counterpart, for credential fields that are deliberately not secrets.
OptionalCredential = Annotated[str | None, BeforeValidator(_blank_to_none)]


def _absolute_origin(value: object) -> object:
    """Require a fully-qualified ``http(s)://host`` origin, trailing slash trimmed.

    A missing scheme or host is the whole reason this validator exists. An
    origin of ``""`` joined onto the frontend route ``/verify-email/<token>``
    yields ``http:///verify-email/<token>`` — syntactically a URL, with an
    empty host, and unreachable. That reached a real inbox once. Rejecting it
    at settings-load time turns a silently broken link, discoverable only by a
    recipient clicking it, into a startup failure naming the bad value.
    """
    if not isinstance(value, str):
        return value
    trimmed = value.strip().rstrip("/")
    parsed = urlsplit(trimmed)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(
            "must be an absolute origin like https://lemelyig.com "
            f"(scheme and host both required), got {value!r}"
        )
    return trimmed


#: An origin that links can be safely joined onto — see :func:`_absolute_origin`.
AbsoluteOrigin = Annotated[str, BeforeValidator(_absolute_origin)]


class GradioSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = "127.0.0.1"
    port: int = Field(default=7860, ge=1, le=65535)
    max_file_size_mb: int = Field(default=25, ge=1)


class PathsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources_dir: Path = Path("Sources")
    output_dir: Path = Path("outputs")
    cache_dir: Path = Path(".lemely-cache")


class LoggingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    format: Literal["auto", "json", "console"] = "auto"


# F1 review FIX 3 (2026-09-17): a bare ``str`` accepted a typo like "hgih"
# silently — Pydantic's plain-string validator has no coercion error to
# raise, ``types.ThinkingLevel`` is a case-insensitive str-enum so the SDK
# call itself wouldn't reject it either, and the ordered gate in
# ``lemely.io.gemini.thinking_rank`` ranks any unrecognised string as 0 (same
# as "minimal") — so a typo would silently degrade every correction call to
# the weakest thinking level with no error anywhere. A ``Literal`` here makes
# config load reject it instead.
ThinkingLevel = Literal["minimal", "low", "medium", "high"]
ClaudeCacheSpot = Literal["system", "documents", "images", "prefix"]
# "none" (sub-project C levers a1/a2) turns thinking off for the call.
ClaudeEffort = Literal["none", "low", "medium", "high", "xhigh", "max"]

# Typed separately from the inline dict literal below: a bare `dict[str, str]`
# literal loses the `Literal` member type on assignment, so mypy strict
# rejects `default_factory=lambda: {...}` inline — this annotation is what
# lets the literal below actually type-check as `dict[str, ThinkingLevel]`.
_THINKING_LEVEL_FOR_DEFAULTS: dict[str, ThinkingLevel] = {
    "correction": "low",
    "correction_borderline": "high",
    "escalation": "high",
    "extraction": "minimal",
    "generation": "low",
    # The label binder's second read of a script (lemely.io.binding.orchestrate). It
    # runs on the same model as the first read, which goes out under "extraction";
    # independence comes from the separate task tag and cache key (both reads think
    # "low"). "low" since the cost-ladder B1 screen (36.4% cheaper, no extra
    # mismarks): BUILD/accuracy-runs/cost-ladder-2026-10-19/b1-second-read-low/verdict.json
    # Coupled to max_output_tokens_for: safe only at "low"; at "medium" second reads
    # reached 47-65k tokens at rung 0, so raise that cap before raising this level.
    "binding_second_read": "low",
}


def _shipped_claude_cache_for() -> dict[str, list[ClaudeCacheSpot]]:
    """The sub-project C cache plan (FLIP.md, rung F's base config)."""
    return {
        "extraction": ["system", "images"],
        "binding_second_read": ["system", "images"],
        "correction": ["system", "prefix"],
        "correction_borderline": ["system", "prefix"],
        "escalation": ["system", "prefix"],
    }


def _shipped_claude_effort_for() -> dict[str, ClaudeEffort]:
    """The sub-project C effort table (FLIP.md, rung F's base config)."""
    return {
        "correction:mcq": "low",
        "correction:numeric": "low",
        "correction:short": "low",
        "correction:extended": "medium",
    }


class GeminiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Sub-project C flip: every task tag defaults to claude-haiku-5-5. The
    # screened tags (extraction, correction, scan_metadata, the binder) passed the real-split
    # judgement (BUILD/accuracy-runs/claude-c-2026-10-26-live3/FLIP.md); generation, study_plan,
    # self_review_judge and question_validity (the `model` fallback) passed a live smoke
    # test (.superpowers/sdd/c-p4-smoke.md). The Gemini names these replaced:
    # gemini-2.5-flash (model), gemini-3.5-flash-lite (extraction, generation,
    # scan_metadata), gemini-3.1-flash-lite (correction). A gemini- model still works, by config,
    # for every tag but mark_scheme.
    model: str = "claude-haiku-5-5"
    # Per-task model overrides — each falls back to `model` when unset.
    # mark_scheme: the fin4 parse (docs/fin4-scheme-parse.md) runs on Claude Haiku, like
    # correction_model. Gemini is retired for scheme parsing: a gemini- value fails startup
    # (`_scheme_model_is_claude`). The fallback itself is off until `mark_scheme_fallback_enabled`.
    mark_scheme_model: str | None = "claude-haiku-5-5"
    # Rollout kill switch for the LLM mark-scheme fallback (fin4). Off in every environment
    # until it is turned on deliberately: a deterministic parse failure then reaches the user
    # as it always has. LEMELY_GEMINI__MARK_SCHEME_FALLBACK_ENABLED.
    mark_scheme_fallback_enabled: bool = False
    # The most one scheme parse may spend in all its calls together, USD: observed charges plus
    # a conservative bound on the next call must stay under it. A starting value, to be
    # calibrated from the staging measurement; the first call alone bounds near $0.16 deployed.
    mark_scheme_budget_usd: float = Field(default=1.5, gt=0, allow_inf_nan=False)
    # The wall-clock envelope of one scheme parse. ``mark_scheme_wall_seconds`` is the most a
    # parse may take from its start, page render included, over all its calls (provisional,
    # from the measured holdout maximum of 228 s). A student request also ends the parse early:
    # ``mark_scheme_request_seconds`` is the public service's request limit, counted from route
    # entry, and the parse stops ``mark_scheme_marking_reserve_seconds`` (what marking needs
    # afterwards; provisional until measured on staging) plus
    # ``mark_scheme_service_margin_seconds`` before it.
    mark_scheme_wall_seconds: float = Field(default=245.0, gt=0, allow_inf_nan=False)
    mark_scheme_request_seconds: float = Field(default=300.0, gt=0, allow_inf_nan=False)
    mark_scheme_marking_reserve_seconds: float = Field(default=45.0, ge=0, allow_inf_nan=False)
    mark_scheme_service_margin_seconds: float = Field(default=15.0, ge=0, allow_inf_nan=False)
    extraction_model: str | None = "claude-haiku-5-5"
    correction_model: str | None = "claude-haiku-5-5"
    generation_model: str | None = "claude-haiku-5-5"
    study_plan_model: str | None = None
    scan_metadata_model: str | None = "claude-haiku-5-5"
    # develop's self-review evidence judge. Left on the `model` fallback
    # (``None``) as develop shipped it — F1's per-task migration predates the
    # judge and made no ruling about it, and inventing one here would be a
    # model choice smuggled in through a merge.
    #
    # `integrity_model` is deliberately NOT re-added from develop's side: F4
    # deleted the AI-detection feature it configured, and the key is listed in
    # `_REMOVED_CONFIG_KEYS["gemini"]` below so `lemely doctor` warns a stale
    # config instead of the knob silently doing nothing. Taking develop's
    # declaration back would make that entry describe a key that still exists.
    self_review_judge_model: str | None = None
    # Escalation: re-mark with a stronger model when marker confidence is low.
    # NOTE (D2.2): this is a *budget* knob — "spend a thinking retry / a Pro call to
    # try to improve this mark before it is final". It is NOT the human-review
    # threshold, which is the separate, deliberately higher
    # ``lemely.core.schemas.REVIEW_CONFIDENCE_THRESHOLD`` (0.90) and is not
    # operator-tunable. The two were coincidentally equal (0.80) before D2.2 and
    # are now free to move independently: raising this one costs Gemini dollars,
    # raising that one costs teacher time.
    # Sub-project C flip: no default escalation (final review I5). Haiku with the borderline
    # retry, adjudication and a 0.72 review threshold beat the Gemini rung without it
    # (FLIP.md); a Sonnet escalation added cost for no measured accuracy. None: off.
    escalation_model: str | None = None
    escalation_confidence_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    # Sub-project C: at most this many escalation calls per script, most uncertain
    # leaves first (decided after every leaf is marked). None: escalate inline, as before.
    escalation_cap_per_script: int | None = Field(default=None, ge=0)
    # Per-model human-review threshold: model name -> the confidence below which
    # a FINAL AI mark from that model is flagged ``needs_teacher_review``. A model
    # missing from the map uses ``REVIEW_CONFIDENCE_THRESHOLD`` (0.90). Keyed by
    # the model whose mark is final, so an escalated leaf uses the escalation
    # model's threshold. Post-processing only: no prompt or cache key reads it.
    # Applies in ``lemely.io.correction_ai`` alone; the db/web layers still read
    # the 0.90 constant from the persisted ``confidence_score``.
    # Haiku's 0.72 is the fitted one (FLIP.md); the review-rate gate is 22%.
    review_confidence_threshold_for: dict[str, Annotated[float, Field(ge=0.0, le=1.0)]] = Field(
        default_factory=lambda: {"claude-haiku-5-5": 0.72}
    )
    # LLM cost-ladder levers. The `cache_mode_for`/cascade ones reproduce the pre-ladder behaviour.
    # Per-task-tag cache mode (unlisted tags behave as "read_write"). A tag mapped
    # to "refresh" overwrites existing entries (e.g. a frozen baseline).
    cache_mode_for: dict[str, Literal["read_write", "bypass", "refresh"]] = Field(
        default_factory=dict
    )
    # When False, ``GeminiClient.forget_cached`` is a no-op so measurement runs keep
    # every cached read (a frozen upstream across screens); production keeps True.
    cache_forget_enabled: bool = True
    # Cascade: mark with the cheap correction model first, escalate to the strong
    # model only when the cheap pass is unsure.
    cascade_enabled: bool = False
    # None means use ``escalation_model``.
    cascade_strong_model: str | None = None
    # Model name -> fitted confidence threshold; a model missing from the dict
    # uses ``escalation_confidence_threshold``.
    cascade_threshold_for: dict[str, Annotated[float, Field(ge=0.0, le=1.0)]] = Field(
        default_factory=dict
    )
    cascade_two_pass_disagreement: bool = False
    # Per-task-tag output-token cap (thinking tokens included); a tag's value
    # replaces the client's default cap (65,536) for that tag's Gemini calls. A
    # reply cut off at a set cap is billed, recorded unparsed, retried once
    # afresh, then fails. Which calls each cap covers:
    # - "extraction" (32,768): every call under that tag -- the label binder's
    #   first read of a whole script (lemely.io.binding), the crop re-reads
    #   (lemely.io.reread), and legacy whole-paper extraction, MCQ answers included
    #   (lemely.io.answer_extraction: the main read and the binding gate's retry).
    # - "binding_second_read" (16,384): the label binder's second read only.
    # For claude- models these defaults do not apply: the binder tags (extraction,
    # binding_second_read, binding_overview) default to 32,768 unless this map is set
    # in the settings with the tag named (GeminiClient._claude_output_cap).
    # Runaway guards, never hit in measurement. Evidence: the largest binder
    # output on golden is 1,608 tokens in the B12 screen (1,626 across all the
    # cost-ladder screens); a real 19-page scan (0625/41 Oct/Nov 2024,
    # tests/fixtures/binding/0625_w24_41/streams) replies in about 7,100 tokens
    # (text length / 4), 22% of the extraction cap; a 65,522-token runaway first
    # read was seen at rung 0:
    # BUILD/accuracy-runs/cost-ladder-2026-10-19/b12-binder-output-cap/verdict.json
    # Coupled to B1: the second-read cap is safe only because binding_second_read
    # thinks "low"; at "medium" second reads reached 47-65k tokens at rung 0, so
    # raise this cap before raising that level.
    max_output_tokens_for: dict[str, Annotated[int, Field(gt=0)]] = Field(
        default_factory=lambda: {"extraction": 32768, "binding_second_read": 16384}
    )
    cascade_unaddressed_points: bool = False
    # Put the question-invariant correction prompt first so providers can cache it.
    correction_shared_prefix: bool = True
    correction_prefix_cache: Literal["implicit", "explicit"] = "implicit"
    # Claude page images (spec 2026-10-19 §2): greyscaled and enhanced, stepped
    # down from 2576 px until the request is under this many estimated tokens
    # (95,000 keeps Haiku 5.5 under its 100k price tier), never below the floor
    # (about 135 DPI on A4). Gemini calls do not read either.
    claude_image_token_budget: int = Field(default=95_000, gt=0)
    claude_image_floor_px: int = Field(default=1568, ge=256)
    # Flow C1: Haiku 5.5 bills every token of a request at 5x once its TOTAL input (pages,
    # text, cache reads and writes) passes 100k. No request is sent above this many
    # estimated tokens (lemely.io.llm.token_budget): its pages are stepped down to fit (never
    # below the floor), and a script that cannot fit at the floor is read in chunks. Under
    # 100k on purpose: the estimate is checked against the count endpoint, not trusted.
    claude_request_token_ceiling: int = Field(default=90_000, gt=0, lt=100_000)
    # No page is sent larger than this long edge. Measured through the gateway (2026-12-08): a
    # page costs the same 3.75k tokens at 2576, 2200 or 2000 px, so a larger page buys nothing
    # if the API holds it to 2000 and costs 5-60% more tokens if it does not; at 2000 the
    # formula (w * h / 750) is exact either way. Enhancement is tuned to this scale.
    claude_image_max_px: int = Field(default=2000, ge=256)
    # Spec §2a: page images for a claude- call go through Claude's Files API, uploaded
    # once per job (1 h expiry, deleted at job end) and referenced by id. Files API
    # storage is not ZDR-eligible; the key must belong to a dedicated workspace.
    # Off: the pages are sent inline, under the 30 MB base64 limit.
    claude_files_api: bool = True
    # Spec §2 cost guard: a marked script whose model spend passes this logs
    # `script_over_cost_target` with the split by task tag. Never blocks marking.
    paper_cost_target_usd: float = Field(default=0.10, gt=0)
    # Spec §4 B1: prompt-cache breakpoints per task tag for claude- calls. A tag not
    # listed keeps the A1 behaviour (system prompt and shared-prefix paper marked).
    # "images" after the binder's pages lets its second read hit the first's cache;
    # with it on both binder tags and both reads on one claude- model, the reads run
    # one after the other. At most 4 spots per tag.
    claude_cache_for: dict[str, list[ClaudeCacheSpot]] = Field(
        default_factory=_shipped_claude_cache_for
    )
    # Spec §4 B3: Anthropic effort per task tag, or per "tag:kind" (kind: mcq,
    # numeric, short, extended, from the leaf's question type). Lookup: tag:kind,
    # then tag, then thinking_level_for[tag] mapped to effort. Claude calls only.
    claude_effort_for: dict[str, ClaudeEffort] = Field(default_factory=_shipped_claude_effort_for)
    # Spec §4 B2 (fallback; native citations cannot combine with structured output):
    # the marker quotes the mark-scheme words each awarded mark rests on, and a mark
    # without a valid quote goes to review as "uncited_mark". Both providers.
    correction_citations: bool = False
    # Spec §5.4: the correction reply's rationale is asked for in at most 25 words
    # and cut at 300 characters (output tokens). Screened with and without
    # correction_citations in sub-project C.
    correction_terse_rationale: bool = False
    # Sub-project C lever c1: False skips the borderline thinking retry; a leaf still
    # below escalation_confidence_threshold goes straight to escalation.
    correction_borderline_enabled: bool = True
    # Sub-project C lever c2: after a script is marked, this model re-marks at most
    # adjudication_max_leaves AI-marked leaves (confidence below
    # adjudication_confidence_threshold, or named by a failed G9 check), each from its
    # own page crops, its scheme points and the first mark. None: off. Needs the scan
    # pages (correct_paper's ``pages``).
    # Flipped on in sub-project C (FLIP.md, rung F): Haiku adjudicates up to 6 leaves below
    # 0.86 and needs the scan pages, which every marking path with a scan passes.
    adjudication_model: str | None = "claude-haiku-5-5"
    adjudication_max_leaves: int = Field(default=6, ge=0)
    adjudication_confidence_threshold: float = Field(default=0.86, ge=0.0, le=1.0)
    # Lever H2a: below `correction_retry_keep_higher_below` the borderline retry runs and
    # the leaf keeps the higher of the two marks, instead of the retry replacing the
    # first. Not with `correction_retry_median` (on by default). Evidence 0.86: Claude cells
    # at 0.85 are 18% wrong, at 0.90 7% (c-haiku-accuracy-ideas §1.3).
    correction_retry_keep_higher: bool = False
    correction_retry_keep_higher_below: float = Field(default=0.86, ge=0.0, le=1.0)
    # Lever H2b: the correction reply lists per-point verdicts and the rationale before
    # `awarded_marks`, and the mark is checked against the verdicts. Not with
    # `correction_citations`.
    correction_reason_first: bool = False
    # Lever H2c: the printed 0625 Paper 4 marking conventions (C marks, formulae in any
    # form, crossed-out work, brackets, units) go into the marking prompt.
    correction_syllabus_conventions: bool = False
    # Lever H2d: with `adjudication_model` set, leaves whose answer is the reader's
    # `Drawing:` description are adjudicated from their page crops, up to
    # `adjudication_drawing_max_leaves` per script, before the confidence candidates.
    adjudication_drawing_leaves: bool = True
    adjudication_drawing_max_leaves: int = Field(default=6, ge=0)
    # Lever H4a: with `adjudication_model` set, AI-marked leaves whose crop re-read disagreed
    # with the first read (`reread_agreement` below 0.8) are adjudicated from their crop first,
    # up to `adjudication_reread_max_leaves` per script. All 14 such cells in sub-project C's
    # runs were wrong (c-residual-errors §1, class e).
    adjudication_reread_disagreed: bool = True
    adjudication_reread_max_leaves: int = Field(default=3, ge=0)
    # Lever H4c: below `correction_retry_median_below` the borderline retry runs, a second
    # retry runs when it disagrees with the first pass, and the leaf takes the median of the
    # three marks. Not with `correction_retry_keep_higher`.
    correction_retry_median: bool = True
    correction_retry_median_below: float = Field(default=0.86, ge=0.0, le=1.0)

    @field_validator("pricing")
    @classmethod
    def _prices_are_finite_and_non_negative(
        cls, value: dict[str, list[float]]
    ) -> dict[str, list[float]]:
        for model, rates in value.items():
            if any(not math.isfinite(rate) or rate < 0 for rate in rates):
                raise ValueError(f"pricing[{model!r}]: rates must be finite and non-negative")
        return value

    @field_validator("claude_cache_for")
    @classmethod
    def _at_most_four_distinct_spots(
        cls, value: dict[str, list[ClaudeCacheSpot]]
    ) -> dict[str, list[ClaudeCacheSpot]]:
        for tag, spots in value.items():
            if len(spots) > 4 or len(set(spots)) != len(spots):
                raise ValueError(
                    f"claude_cache_for[{tag!r}]: at most 4 distinct spots, got {spots}"
                )
        return value

    @model_validator(mode="after")
    def _scheme_model_is_claude(self) -> GeminiSettings:
        """The scheme parse is Claude-only: a stale Gemini model fails here, at startup."""
        model = self.mark_scheme_model
        if model is None:
            if not self.model.startswith("claude-"):
                raise ValueError(
                    "[gemini] mark_scheme_model is unset and falls back to the global "
                    f"[gemini] model {self.model!r}, which is not a claude- model: the mark-scheme "
                    "parse runs on Claude only. Set mark_scheme_model "
                    "(LEMELY_GEMINI__MARK_SCHEME_MODEL) to claude-haiku-5-5."
                )
        elif not model.startswith("claude-"):
            raise ValueError(
                f"[gemini] mark_scheme_model is {model!r}: the mark-scheme parse runs on Claude "
                "only. Update mark_scheme_model (LEMELY_GEMINI__MARK_SCHEME_MODEL) to "
                "claude-haiku-5-5, or remove the override."
            )
        return self

    @model_validator(mode="after")
    def _max_edge_not_below_floor(self) -> GeminiSettings:
        if self.claude_image_max_px < self.claude_image_floor_px:
            raise ValueError("claude_image_max_px cannot be below claude_image_floor_px")
        return self

    @model_validator(mode="after")
    def _reason_first_excludes_citations(self) -> GeminiSettings:
        if self.correction_reason_first and self.correction_citations:
            raise ValueError("correction_reason_first cannot combine with correction_citations")
        return self

    @model_validator(mode="after")
    def _median_excludes_keep_higher(self) -> GeminiSettings:
        if self.correction_retry_median and self.correction_retry_keep_higher:
            raise ValueError(
                "correction_retry_median cannot combine with correction_retry_keep_higher"
            )
        return self

    # Greyscale pages for claude- calls are enhanced for readability (paper shading
    # divided out, levels stretched, light sharpening). False sends plain greyscale
    # (for A/B); it changes the pixels, so it is part of the reply cache key.
    claude_image_enhance: bool = True
    # Thinking budget: map of task_tag → token budget (0 = disabled / default).
    # Mark-scheme parsing is enabled by default: the extra reasoning headroom helps
    # the model tag "any N from" pools correctly (is_optional/is_alternative), which
    # avoids spurious mark-point-sum validation failures during structured extraction.
    # 2.5-only knob (F1): 3.x models read thinking_level_for instead.
    thinking_budget_for: dict[str, int] = Field(default_factory=lambda: {"mark_scheme": 8000})
    # F1 (Gemini 3.x migration): 3.x models replace the numeric thinking_budget
    # with a named thinking_level ("minimal"/"low"/"medium"/"high" — ordered
    # weakest to strongest). Only consulted for a model `_is_3x()` reports true
    # for (lemely.io.gemini); a 2.5 model ignores this dict entirely. Defaults:
    # "correction" runs cheap (low); "correction_borderline" and "escalation"
    # spend more thinking on a mark the first pass was unsure about;
    # "generation" stays low; "extraction" defaults to "minimal", which is only
    # honoured on 3.6-flash/3.5-flash-lite (B7) — gemini.py falls back to "low"
    # on any other 3.x model.
    thinking_level_for: dict[str, ThinkingLevel] = Field(
        default_factory=lambda: dict(_THINKING_LEVEL_FOR_DEFAULTS)
    )
    # Determinism substrate (M0.2 / #26): generation parameters that affect output
    # reproducibility and therefore must be part of the cache-key fingerprint (see
    # GeminiClient._cache_key / _resolved_gen_params). Global defaults below, with
    # optional per-task overrides analogous to thinking_budget_for. Unset (None)
    # means "let the API pick its own default" — the SDK accepts None for all three.
    temperature: float | None = None
    top_p: float | None = None
    seed: int | None = None
    temperature_for: dict[str, float] = Field(default_factory=dict)
    top_p_for: dict[str, float] = Field(default_factory=dict)
    seed_for: dict[str, int] = Field(default_factory=dict)
    # Pricing overrides: model_name → [input_usd_per_1k, output_usd_per_1k].
    # Built-in defaults exist for gemini-2.5-flash-lite/flash/pro; only set
    # this if you use a different model or the API pricing changes.
    pricing: dict[str, list[float]] = Field(default_factory=dict)
    max_retries: int = Field(default=3, ge=0)
    backoff_seconds: float = Field(default=2.0, gt=0)
    # Persistent, file-backed cumulative-USD hard cap (see lemely.io.cost_ledger).
    # Enforced across process restarts against the ledger, not a per-process global.
    # Default is ACTIVE at $14 (raised from $8 by the user 2026-09-17, F1/D4) —
    # this is the intended hard ceiling for unattended runs.
    total_usd_ceiling: float | None = Field(default=14.0, ge=0)
    # Cumulative-USD thresholds that emit a BUDGET_WARNING event (ntfy) exactly once.
    usd_warning_thresholds: list[float] = Field(default_factory=lambda: [4.0, 6.0])
    # Checked against the module-level process counters in lemely.io.gemini (M0.2 /
    # #26: this ceiling was previously dead in practice because a cache hit always
    # returned before the check ran — cache_mode="bypass" is exactly what arms it).
    # Those counters accumulate for the lifetime of the process deliberately: this
    # budgets one RUN, and one run may drive many sweeps. A multi-sweep run must
    # NOT reset between sweeps — that would turn a run-level budget guard into a
    # per-sweep one and let a runaway script spend without limit. Size it instead:
    # a golden sweep is ~115k tokens, and lemely.toml sets 2,000,000 (~17 sweeps).
    # Left as None (no default ceiling) here: the operative value is set per-run in
    # lemely.toml by whoever is sizing that run.
    per_run_token_ceiling: int | None = None
    # I3 (US-010, label-free half): which SecondReader variant, if any,
    # produces ExtractedAnswer.extraction_agreement (lemely.io.second_read).
    # "none" (default) issues no second call and leaves extraction_agreement
    # unset on every answer -- behaviour is unchanged on every existing path.
    # "cross_model"/"structural" are built and unit-tested but NOT YET
    # SELECTED: the plan's AUROC selection rule (adopt whichever variant
    # scores >= 0.70 predicting Phase-A transcription error, else keep
    # "none") needs Phase-A transcription labels that do not exist yet
    # (US-008, a human labelling gate). Do not flip this default without
    # that measurement.
    second_reader: Literal["none", "cross_model", "structural"] = "none"
    # Model for the "cross_model" second-read variant only (plan: primary
    # gemini-3.5-flash-lite, second gemini-3.8-flash). The "structural"
    # variant deliberately reuses extraction_model instead -- running the
    # SAME model as the primary, on a different prompt, is the whole point
    # of that variant.
    second_read_model: str | None = "gemini-3.8-flash"
    # Spec 2026-09-26 §4-5: the I1 crop-and-re-read stage. `max_rereads_per_paper`
    # caps the zoomed re-read calls per paper (0 disables the stage; the
    # default keeps I1's 15). `reread_concurrency` worker threads run them;
    # they are I/O-bound, so 4 costs nothing on one vCPU and finishes 15
    # re-reads in ~4 rounds. `reread_budget_seconds` is the wall clock for the
    # whole stage: no re-read STARTS after it (in-flight calls finish); 45 s
    # is 15% of Cloud Run's 300 s request window, which bounds the student
    # grading run end to end. `upload_concurrency` bounds the parallel Files
    # API uploads of page images before the extraction call (§7).
    max_rereads_per_paper: int = Field(default=15, ge=0)
    reread_concurrency: int = Field(default=4, ge=1, le=16)
    reread_budget_seconds: float = Field(default=45.0, gt=0, allow_inf_nan=False)
    upload_concurrency: int = Field(default=4, ge=1, le=16)
    # Flow step S1: how many leaves ``correct_paper`` marks at once. Only unrelated question
    # groups overlap -- sibling leaves still go one after another, because each is told its
    # earlier siblings' marks -- and the first call runs alone so it writes the paper's shared
    # prefix into the provider's cache before the rest read it. 6 matches the plan's measured
    # fan-out (marking p50 563 s -> ~90-150 s); 1 restores strictly one-at-a-time marking. It is
    # bounded by the provider's rate limit, not the CPU: a 429 backs off per call
    # (``max_retries``, ``backoff_seconds``, and the provider's ``Retry-After``, never retried
    # sooner; a longer ask than 60 s, the Anthropic SDK's own limit, ends that call). Each call
    # promises its projected cost against the USD and token ceilings before it is sent, so with
    # calls in flight no new one starts once the promises would cross a ceiling; the ones in
    # flight finish. A leaf whose call fails is flagged for review, never marked 0 silently.
    marking_concurrency: int = Field(default=6, ge=1, le=16)

    def model_for(self, task_tag: str) -> str:
        """Resolve the Gemini model name for a task, falling back to the global default.

        F1: ``correction_borderline`` (the Step-1 thinking retry) and
        ``escalation`` (the Step-2 Pro/stronger-model retry) both resolve to
        their own tags rather than falling through to ``correction`` — before
        this fix the borderline retry silently fell through to the global
        ``model`` (2.5-flash) instead of staying on the configured correction
        model (``correction_ai.py`` Step 1/Step 2 gates, plan F1 fix (1)).
        """
        mapping: dict[str, str | None] = {
            "mark_scheme": self.mark_scheme_model,
            "extraction": self.extraction_model,
            "correction": self.correction_model,
            "correction_borderline": self.correction_model,
            "escalation": self.escalation_model,
            "adjudication": self.adjudication_model,
            "generation": self.generation_model,
            "study_plan": self.study_plan_model,
            "scan_metadata": self.scan_metadata_model,
            "self_review_judge": self.self_review_judge_model,
        }
        return mapping.get(task_tag) or self.model


class AccuracyEvalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mark_accuracy_target: float = Field(default=0.95, ge=0.0, le=1.0)

    # #37 (M1.2), ruling B3 (2026-08-26): 0.99 is INHERITED, NOT MEASURED, and is
    # deliberately left untouched. The gate-9 sweep that was meant to re-derive it
    # could not: `id_positional_fallback` fired ZERO times across the 39 leaves it
    # covered, and `id_match_rate` came back 1.0 in BOTH arms. A corpus that scores
    # 1.0 either way says nothing about what genuine id agreement looks like when
    # extraction drifts, so re-deriving 0.99 from it would be PICKING a number, not
    # measuring one. Recorded as a limitation rather than dressed up as a
    # measurement. Do not cite tests/golden/results/2026-08-22-f7be062.json or
    # -79f5fa8.json as evidence the fallback never fired — they predate #37 and are
    # equally consistent with 0 fires and with all 71.
    id_match_rate_target: float = Field(default=0.99, ge=0.0, le=1.0)

    flag_precision_target: float = Field(default=0.99, ge=0.0, le=1.0)
    flag_recall_target: float = Field(default=0.85, ge=0.0, le=1.0)

    # M0.9 (#33): the review-rate two-part ratchet gate (spec §4 M0.9, §5).
    # See lemely.eval.review_gate.evaluate_review_rate_gate.
    review_rate_signal_target: float = Field(default=0.08, ge=0.0, le=1.0)
    review_rate_total_target: float = Field(default=0.10, ge=0.0, le=1.0)
    review_rate_p95_target: float = Field(default=0.15, ge=0.0, le=1.0)
    # Unarmed: a breach is recorded but does not fail the gate.
    #
    # This used to read "Armed at M1 acceptance (spec §7: M0.9 -> M1.1/#36)".
    # #36 is CLOSED, and it is "M1.1 - The confidence unit", different work
    # entirely - so that comment told every reader the arming trigger had
    # already passed and arming was simply not done. It has not passed.
    #
    # #161 has now done the distribution-aware restatement ruling C13 asked
    # for (see review_rate_last_merged below), and it did NOT unblock arming.
    # The measured blocker is not the ratchet limb at all:
    #
    #   signal 0.2903 vs target 0.08   - misses by 3.6x
    #   total  0.2903 vs target 0.10   - misses by 2.9x
    #   p95    0.8333 vs target 0.15   - misses by 5.6x
    #   ratchet ceiling min(0.10, last_merged) = 0.10, so the ratchet limb is
    #     pinned by total_target and CANNOT be moved by last_merged at all
    #     while the measured rate is above 10%.
    #
    # So all four limbs fail, and three of them fail on absolute targets that
    # last_merged does not touch. Arming needs the review rate to actually
    # COME DOWN - M1 accuracy work - not a different statistic.
    #
    # Do NOT flip this to True to "finish" the gate, and do NOT loosen
    # review_rate_signal/total/p95_target to make arming comfortable:
    # MISSION §14 names moving the target to fit the measurement as a
    # programme failure, and the ceiling only ever ratchets down.
    review_rate_ratchet_armed: bool = Field(default=False)
    # The ratchet's comparison rate. The effective ceiling is
    # min(review_rate_total_target, review_rate_last_merged), so this field can
    # only ever tighten the cap, never loosen it.
    #
    # RESTATED 2026-08-28 under ruling C13 (#161, DA33): 0.2903 -> 0.4838.
    #
    # 0.2903 was ONE DRAW - and, being truncated down from 0.29032258..., it
    # was the MINIMUM of the ten. Arming against it fails 10 of 10 unchanged
    # A/A repeats, not the 7 of 10 DA9a estimated. It was never a central
    # estimate and could not be used as one.
    #
    # 0.4838 is the 95th percentile of the beta-binomial predictive
    # distribution for a single new run's flagged-leaf count, Jeffreys prior
    # updated on the pooled 101/310 leaf-repeats of aa-floor-2026-08-23-a
    # (10 repeats x 31 distinct leaves, identical config, cache_mode=bypass).
    # Read it as: an unchanged run exceeds this rate about 5% of the time.
    # Zero of the ten observed repeats exceed it. Derivation and the checks
    # below: BUILD/accuracy-runs/ratchet-161-2026-08-28/.
    #
    # A PREDICTIVE bound, deliberately, not a confidence interval on the mean:
    # the gate judges ONE run, and a CI on the mean narrows with n until it
    # sits inside the spread unchanged code actually produces - which is the
    # DA9a single-figure trap wearing a different hat.
    #
    # Conservative, and not to be sold as tight: per-run counts are UNDER-
    # dispersed relative to binomial (observed sd 0.0415 against 0.0842),
    # because the same 31 leaves recur every repeat and most are
    # deterministic. So this bound is wider than the truth - which errs
    # toward not failing unchanged code, the safe direction for a gate.
    #
    # THIS IS NOT A LOOSENING. The effective ceiling is min(0.10, x) and was
    # 0.10 before this change and is 0.10 after it: 0.2903 and 0.4838 are both
    # above review_rate_total_target, so neither binds. What changed is what
    # the number MEANS - a property of a distribution instead of one draw -
    # and it is now honest about which statistic it is. Tests pin the
    # unchanged ceiling so this cannot be re-read as headroom.
    review_rate_last_merged: float = Field(default=0.4838, ge=0.0, le=1.0)


class DetParserSettings(BaseModel):
    """Tuning knobs for ``DeterministicMarkSchemeParser``.

    All values have sensible defaults; override via ``lemely.toml`` under the
    ``[det_parser]`` section or via ``LEMELY_DET_PARSER__*`` env vars.
    """

    model_config = ConfigDict(extra="forbid")

    # Maximum mark value considered valid for a single mark-point cell.
    # Prevents false-positive column detection on year numbers (e.g. "2019").
    max_mark_per_point: int = Field(default=40, ge=1)

    # PDF page range (0-indexed, exclusive end) to search for GMP text.
    gmp_pages_start: int = Field(default=1, ge=0)
    gmp_pages_end: int = Field(default=4, ge=1)

    # Header keywords used to filter out per-page table-header rows.
    # Extend this set (via TOML list-append) to suppress any additional
    # column-header words specific to your papers.
    header_keywords: frozenset[str] = frozenset(
        {"question", "answer", "marks", "guidance", "notes", "input", "output"}
    )

    # Words on a cover-page line that indicate it is NOT the subject name.
    skip_line_tokens: frozenset[str] = frozenset(
        {
            "cambridge",
            "igcse",
            "o level",
            "mark scheme",
            "©",
            "maximum",
            "published",
            "confidential",
        }
    )

    # Reconciliation: compare leaf-mark total to metadata.maximum_mark.
    # When True and the discrepancy exceeds the tolerance, raise ParseError
    # (→ ChainedMarkSchemeParser hands the paper to Gemini).
    escalate_on_mark_mismatch: bool = True
    mark_reconcile_tolerance: int = Field(default=0, ge=0)

    # When True, raise ParseError if any leaf question still has marks
    # derived from the default (mark-cell not parseable → assumed 1).
    escalate_on_defaulted_marks: bool = True
    # #110: two leaf questions in one paper sharing an id. Leaf identity is
    # (paper_id, question_id) per DA6, so duplicates COLLAPSE two questions
    # into one leaf and silently narrow every downstream denominator.
    #
    # Blocking. A scheme that prints the same label twice (`5070_s21_ms_31`
    # prints "2(b)(iii)" twice) reconciles on its total while one of the two
    # parts is marked against the other's tariff. Rejecting sends the paper to
    # the fallback parser; a wrong mark is worse than an absent scheme.
    # See lemely.io.det.reconcile.check for the measured prevalence.
    escalate_on_duplicate_leaf_ids: bool = True
    # Emit ``Question.scoring_rule`` for compensation ladders and alternative
    # routes the mark scheme's own text proves (lemely.io.det.routes). Off, a
    # question that needs a rule is rejected as before.
    emit_scoring_rules: bool = True
    # #39 bullet 1: a leaf question whose FILTERED primary point sum exceeds its
    # tariff. The invariant is already written, and correctly, on
    # Question.validate_mark_point_sum — but it never RUNS on det output,
    # because rows.py assigns marks/answer_points after construction and
    # pydantic's revalidate_instances defaults to "never". 4 questions across
    # the 479 source schemes reach output in breach.
    #
    # Reported, not blocking, for the same reason as the duplicate-id detector
    # above: arming routes the paper to the Gemini fallback, which #166/DA35
    # measured failing on ~50% of det-failures.
    escalate_on_primary_sum_breach: bool = False


class DatabaseSettings(BaseModel):
    """Connection settings for the application Postgres (local Supabase by default).

    The default URL targets the local Supabase stack (`supabase start`), whose
    Postgres listens on ``127.0.0.1:54322`` with the well-known local dev
    credentials (``postgres:postgres``) — these are non-secret local defaults,
    not production credentials. Override in production via
    ``LEMELY_DATABASE__URL`` (a full SQLAlchemy URL) or ``lemely.toml``.
    """

    model_config = ConfigDict(extra="forbid")

    # Full SQLAlchemy URL. psycopg (v3) sync driver by default.
    # repr=False: the URL carries the database password, and a settings object ends up in
    # tracebacks and logs. Type and readers are unchanged.
    url: str = Field(
        default="postgresql+psycopg://postgres:postgres@127.0.0.1:54322/postgres", repr=False
    )
    # Echo SQL to the logger (debugging only).
    echo: bool = False
    # QueuePool sizing.
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=10, ge=0)
    pool_pre_ping: bool = True
    # Seconds libpq waits for a TCP connection before giving up. Its own
    # default is unlimited, which is the wrong failure mode for a server: a
    # firewall or security-group change that *drops* packets (rather than
    # refusing them) leaves every connect blocked on the OS TCP timeout, and
    # because FastAPI runs sync routes in a bounded threadpool, a polled route
    # like ``GET /api/health`` exhausts that pool and takes the whole app down
    # with it. Bounding it turns the hang into a catchable OperationalError.
    # Floor is 2, not 1: libpq silently raises any smaller value to 2, so a
    # `1` here would quietly not mean what it says (measured: 1 -> 2.1s).
    connect_timeout_seconds: int = Field(default=5, ge=2)
    # Seconds to wait for a free slot in the QueuePool (SQLAlchemy's own
    # default is 30). Same reasoning: fail fast rather than pile up.
    pool_timeout_seconds: int = Field(default=5, ge=1)

    @model_validator(mode="after")
    def _pool_holds_a_sweep_pass(self) -> DatabaseSettings:
        """At least two connections: one for the sweep lock, one for the jobs it runs.

        ``POST /api/internal/jobs/sweep`` (and the in-process loop) holds one pooled connection,
        idle in its transaction, for the whole pass for the advisory lock, while every job opens
        its own session. With ``pool_size + max_overflow`` of 1 the first job would wait out
        ``pool_timeout_seconds`` for a connection the pass itself holds, on every pass.
        """
        if self.pool_size + self.max_overflow < 2:
            raise ValueError(
                "pool_size + max_overflow must be at least 2: a sweep pass holds one connection "
                "for its lock while its jobs use another"
            )
        return self


DEFAULT_JWT_SECRET = "super-secret-jwt-token-with-at-least-32-characters-long"  # noqa: S105
"""The published development JWT secret: right for a laptop, never for a deployed service."""


def jwt_secret_problem(secret: str) -> str | None:
    """Why ``secret`` must not sign tokens on a deployed service, or ``None``."""
    stripped = secret.strip()
    if stripped == DEFAULT_JWT_SECRET:
        return "it is the published development default"
    if len(stripped.encode()) < 32:
        return "it is empty or shorter than 32 bytes"
    return None


class SupabaseSettings(BaseModel):
    """Supabase Auth (GoTrue) validation + admin settings.

    All defaults are the standard local-dev values printed by ``supabase status``.
    The JWT secret and service-role key are used only server-side (JWT validation
    and admin user creation); the anon key is the public client key. None of these
    are production secrets — override via ``LEMELY_SUPABASE__*`` for real deploys.
    """

    model_config = ConfigDict(extra="forbid")

    # Base URL of the local Supabase API gateway (Kong).
    url: str = "http://127.0.0.1:54321"
    # Shared HS256 secret GoTrue signs local JWTs with (well-known local default).
    jwt_secret: SecretStr = SecretStr(DEFAULT_JWT_SECRET)
    # Expected `aud` claim for user tokens.
    jwt_audience: str = "authenticated"
    # Public anon key (client-side). Populated from `supabase status` for local dev.
    anon_key: OptionalSecret = None
    # Service-role key (server-side admin: create users, etc.).
    service_role_key: OptionalSecret = None


class AuthSettings(BaseModel):
    """Auth lifecycle tuning (token lifetimes + the phone-OTP challenge store).

    Email/password identity is delegated to Supabase GoTrue; these knobs govern
    the token lifetimes the backend mints under (D1.5 — the backend is the sole
    issuer), the ``auth_tokens`` verification/reset lifetimes
    ``lemely.db.auth_token_repo.AuthTokenService`` mints under (D7.7), the
    in-memory parent phone-OTP challenge lifecycle, and the two
    ``lemely.auth.cooldown.CooldownStore`` resend windows (D7.12) — the first
    three owned by ``lemely.auth.service.AuthService``, the cooldowns enforced
    one layer up in ``lemely.web.routers.auth`` (a ``CooldownStore`` is a
    router-level throttle, not a fact about an identity, so it is not a
    constructor argument of ``AuthService`` the way the token services are).
    Override via ``lemely.toml`` under the ``[auth]`` section or via
    ``LEMELY_AUTH__*`` env vars.
    """

    model_config = ConfigDict(extra="forbid")

    # Lifetime of a minted access token. Deliberately short: it is a bearer
    # credential with no revocation of its own, so the window in which a leaked
    # one is useful is bounded by this. The client refreshes silently, so
    # shortening it costs the user nothing — see `refresh_token_ttl_seconds`.
    access_token_ttl_seconds: int = Field(default=3600, ge=60)
    # Lifetime of a refresh token — how long a signed-in device stays signed in
    # without re-entering a credential. Long by design; the security comes from
    # the token being bound to a `devices` row, so signing that device out (or
    # evicting it past the 3-device cap) kills it immediately regardless of exp.
    refresh_token_ttl_seconds: int = Field(default=60 * 60 * 24 * 30, ge=300)
    # Lifetime of an email-verification token (D7.4/D7.7), 24 hours. Generous on
    # purpose: verification only soft-gates the Gemini spend behind
    # `POST /api/student/correct` (D7.5) — the account itself is fully usable
    # while unverified — so there is little cost to a link that is still good
    # the next day, and a lot of value in not making a student re-signup because
    # they read their inbox after dinner instead of immediately.
    email_verification_ttl_seconds: int = Field(default=60 * 60 * 24, ge=300)
    # Lifetime of a password-reset token (D7.7), 1 hour. Deliberately much
    # shorter than verification: a reset token is a bearer credential that lets
    # its holder take the account over outright (set a new password, no old one
    # required, and `AuthService.reset_password` then signs out every device) —
    # a stale copy of that sitting in an inbox for a day is a materially
    # different risk from a stale verification link, which unlocks nothing an
    # attacker could not already reach by other means (D7's binding design
    # decision: the two purposes must not share a lifetime).
    password_reset_ttl_seconds: int = Field(default=60 * 60, ge=300)
    # Time-to-live for a pending OTP challenge, in seconds.
    otp_ttl_seconds: int = Field(default=300, ge=1)
    # Maximum verify attempts before a challenge is locked out.
    otp_max_attempts: int = Field(default=5, ge=1)
    # Number of digits in a generated OTP code.
    otp_length: int = Field(default=6, ge=4, le=10)
    # Minimum seconds between successive OTP issues for the same phone. Stops an
    # attacker resetting the attempt counter by re-requesting before lockout.
    otp_min_resend_seconds: int = Field(default=30, ge=0)
    # Time-to-live for a pending email-channel OTP challenge (spec §4.4), in
    # seconds — independent of the phone challenge's `otp_ttl_seconds`. Longer
    # than the phone default: the code sits in an inbox rather than an SMS a
    # parent is expected to act on within a minute or two. Length, attempt cap
    # and resend cooldown are shared with the phone code (`otp_length`,
    # `otp_max_attempts`, `otp_min_resend_seconds`).
    email_otp_ttl_seconds: int = Field(default=600, ge=60)
    # D7.12: reuses D1.7 item 2's OTP-resend-cooldown mechanism
    # (``lemely.auth.cooldown.CooldownStore``) for the cheapest abuse shape on
    # the two *public, unauthenticated* auth routes that mint an account or
    # trigger a mail-like send from a caller-supplied address: signup and
    # password-reset-request. Both are keyed by the submitted email and share
    # this one window — they are the same question ("how often may this
    # address trigger a side effect") asked twice, so a second knob would add
    # a number to tune without buying any real independence between the two.
    signup_and_reset_cooldown_seconds: int = Field(default=30, ge=0)
    # D7.12, the authenticated counterpart of the knob above. Guards
    # ``verify-email/resend``, which is reached only by a signed-in caller
    # asking to re-send *their own* verification mail — a different trust
    # level and a different key (``user_id``, not an attacker-suppliable
    # email) from ``signup_and_reset_cooldown_seconds``, so it is tuned
    # separately rather than sharing that store.
    resend_verification_cooldown_seconds: int = Field(default=30, ge=0)


class IntegritySettings(BaseModel):
    """Advisory integrity-check tuning.

    F4 removed the AI-generated-answer detector and the two knobs that used
    to gate it here: it was a zero-shot classifier with no measured
    false-positive rate, and JCQ guidance is that such a detector must never
    be sole evidence. Only the plagiarism check (stdlib ``difflib`` against
    the mark scheme's model answer, no Gemini call) remains. ``lemely
    doctor`` warns — via :func:`find_removed_config_keys` — if a
    ``lemely.toml`` still sets either removed key.
    """

    model_config = ConfigDict(extra="forbid")
    plagiarism_enabled: bool = True
    plagiarism_threshold: float = Field(default=0.85, ge=0.0, le=1.0)


class BindingSettings(BaseModel):
    """How answers on a scanned script are tied to questions, and how far that is checked.

    ``binder`` picks who decides which question an answer belongs to. ``"label"``: the
    model lists the question labels and the writing it sees, with no question ids, and
    ``lemely.core.label_sequence`` binds the list to the mark scheme. ``"legacy"``: the
    model hands out the ids itself, as extraction did before the binder existed.

    ``gate`` picks what the checks on a binding do. ``"enforce"``: a paper whose
    binding cannot be trusted is held. ``"observe"``: the checks run and are
    published in the ``binding_gate_result`` event, and nothing else changes: the
    extraction carries no report, so no paper is held and the check made after
    marking does not run. ``"off"``: no checks and no report.
    With ``binder="legacy"`` and ``gate="off"`` extraction is exactly what it was
    before either existed.

    The label binder requires ``gate="enforce"``; ``"observe"`` and ``"off"`` are
    for the legacy binder only. The gate's coverage and lost-item checks are part of
    reading a script safely with the label binder: they are what stops a part whose
    writing the reader lost, or listed out of place, from being published as a blank
    or under another question. Observing is for watching the gate on the old path.

    ``read_model`` is the label binder's model. It is passed on every call and is not
    ``gemini.extraction_model``: only ``gemini-3.8-flash`` returned a usable list when
    this was measured on Gemini, and the Gemini extraction default was a cheaper model that
    did not. Since the sub-project C flip (FLIP.md) the binder reads on ``claude-haiku-5-5``
    and its one retry runs on ``claude-sonnet-5-5``.
    ``second_read`` reads the script a second time on that model, under the task tag
    ``binding_second_read`` (its own thinking level, see
    ``gemini.thinking_level_for``), so that two reads can be compared and a bad first
    read replaced. It doubles the cost of the binding step. ``retry_model`` is the model
    the legacy binder's one retry uses.

    ``second_read_model`` is the second read's model; ``None`` (the default) reads it on
    ``read_model``, as before. A ``claude-`` model makes the second read a cross-model
    one: the Anthropic adapter is sent the same page images, under the same task tag
    (``binding_second_read``: its thinking level maps to Anthropic effort) and its own
    cache key, and ``lemely doctor`` requires an Anthropic key for it.

    ``second_read_mode`` says when that second read is made, with ``second_read`` on.
    ``"always"``: on every script, at the same time as the first. ``"on_trigger"``: the
    first read is made alone, and the second only when something about the first gives
    a reason for it (``lemely.io.binding.second_read_triggers``: a leaf not bound or
    left with nothing under its label, a label missing, out of place or seen twice, a
    gate check failed). With no trigger the paper goes on with the first read, as it
    does with ``second_read`` off. Trigger recall is measured on recorded reads only:
    a second read that disagrees with a first read that looks whole is not seen.

    Unsafe as shipped: a first read with every label present but writing under the
    wrong labels fires no trigger, so the G9 cross-read check is lost and those answers
    go out verified. Not screened; keep ``always``. Its cost is not what the golden
    screen shows either: the ``blank_leaf`` trigger fires on every script with a
    genuinely skipped part (5/5 reads of the one real scan on disk), so on real scripts
    the second read is made far more often than on the golden set (0/20 reads).
    """

    model_config = ConfigDict(extra="forbid")
    binder: Literal["label", "legacy"] = "label"
    gate: Literal["enforce", "observe", "off"] = "enforce"
    read_model: str = Field(default="claude-haiku-5-5", min_length=1)
    second_read: bool = True
    second_read_mode: Literal["always", "on_trigger"] = "always"
    second_read_model: str | None = Field(default=None, min_length=1)
    #: Spec §2b: a claude- read whose pages are still over the token budget at the
    #: floor is read as an overview plus chunks. Off by default; screened in C.
    claude_chunked_read: bool = False
    #: Sub-project C lever a3: make the two binder reads in turn (so the second can read
    #: the first's prompt cache) even when their efforts differ. Off: equal effort is
    #: required, as the prompt-caching docs say a changed setting invalidates the cache.
    claude_cache_ignores_effort: bool = False
    retry_model: str = Field(default="claude-sonnet-5-5", min_length=1)

    @model_validator(mode="after")
    def _label_binder_requires_the_gate(self) -> BindingSettings:
        if self.binder == "label" and self.gate != "enforce":
            raise ValueError(
                f'binder="label" cannot run with gate="{self.gate}": the label binder\'s '
                "coverage and lost-item checks are part of reading a script safely, and "
                "without them writing the reader lost is published as a blank answer. "
                'Set gate="enforce", or set binder="legacy" to watch the gate '
                '(gate="observe") or switch it off (gate="off") on the old path.'
            )
        return self


@dataclass(frozen=True)
class MarkingOptions:
    """The marking flags every ``correct_paper`` caller forwards together.

    Built by :meth:`GradingSettings.marking_options`. All three flags travel
    in one object so a caller cannot pass one and forget the others: three of
    six callers once passed ``equivalence_gate`` and none passed
    ``ecf_substitution``. Defaults are off, which marks exactly as a
    caller that sets nothing.

    ``reread_substitution`` (spec 2026-09-26 §4) marks an answer on its crop
    re-read text when the re-read disagrees with the first read; it works on
    its own and does not depend on ``equivalence_gate``.
    """

    equivalence_gate: bool = False
    ecf_substitution: bool = False
    reread_substitution: bool = False


class GradingSettings(BaseModel):
    """Teacher grading run tuning (spec 2026-09-03 §4.2).

    ``stale_run_after_seconds``: a ``teacher_papers`` row in ``processing``
    whose ``updated_at`` is older than this is a dead run — its instance died
    — and may be reclaimed by the next regrade. Progress is written at every
    stage and every question, so a silent quarter-hour is not a slow run.
    """

    model_config = ConfigDict(extra="forbid")
    stale_run_after_seconds: int = Field(default=900, ge=60)
    # US-005b (I8 wiring): when a matched point's `calculated_answer.value`
    # is not literally present in the student's answer/working,
    # `_verify_calculated_answers` may consult `lemely.core.equivalence` as
    # a fallback before rejecting it. Defaults False -- with it off, the
    # golden marking path is byte-identical to before this flag existed.
    # Even with it on, this story never acts on an `equal` verdict to raise
    # a mark (D12: `auto_awardable` means "could justify", not "does");
    # a conflict only earns extra detail in the review reason. Acting on
    # the signal is a separate, later story.
    #
    # Post-whole-branch-review C1 fix: this was previously an ASPIRATIONAL
    # claim, not an enforced one -- `equivalence_gate` was declared here but
    # read by no `correct_paper` caller off a loaded config, so no
    # `lemely.toml` could ever enable US-005b's marking gate (US-040).
    # Every `correct_paper` caller now reads this field through
    # `GradingSettings.marking_options()` (spec 2026-09-26): the CLI, both
    # web grading flows, quiz marking, the accuracy harness and the Gradio
    # app. `tests/test_marking_options_wiring.py` fails if a call site omits
    # `options=`. Setting `equivalence_gate = true` changes how every one of
    # them marks non-MCQ answers. In the deployed service it is set by
    # `LEMELY_GRADING__EQUIVALENCE_GATE`; see `docs/ci-cd.md`.
    equivalence_gate: bool = False
    # I7 (US-013, D19): error-carried-forward by substitution. Defaults
    # False, threaded INDEPENDENTLY of `equivalence_gate` above -- neither
    # flag implies the other in this config. `ecf_substitution` has no
    # observable effect unless `equivalence_gate` is ALSO True: the
    # `ecf_applied` marker it sets lives on `PointVerdict`
    # (`core/schemas.py`), and `PointVerdict`s are only populated on the
    # verdicts marking path, which `equivalence_gate` alone controls. Post-
    # I7-review fix A: this was previously an ASPIRATIONAL claim, not an
    # enforced one -- `point_verdicts` is absent from the wire schema's
    # `required` list, so a model could volunteer it unasked, and
    # `_maybe_apply_ecf_substitution` gated only on `mark.point_verdicts`
    # being non-empty, so `ecf_substitution=True, equivalence_gate=False`
    # could spend an extra BILLED marking call per eligible question with
    # its result silently discarded. `_maybe_apply_ecf_substitution` now
    # checks `equivalence_gate` explicitly, so the claim is enforced by
    # code, not merely by where a field happens to live.
    #
    # See `correction_ai._maybe_apply_ecf_substitution` for the gate/chain
    # rules and the measured activation ceiling, published as three
    # separate numbers rather than one (a single number invited reading a
    # true zero as a regression): GATE population 26 points / 10 of 289
    # committed schemes (`_ECF_MARKER_RE`); genuine CROSS-LEAF chain
    # population 438; their INTERSECTION -- the actual number of points I7
    # can activate on -- 0. The gated and M/A/B/C-typed populations are
    # disjoint on this det-parsed corpus, so I7 is provably inert on it BY
    # CONSTRUCTION; this is an input-data limit (the feature targets
    # Gemini-parsed schemes), not a reason to widen the gate.
    #
    # Read by every `correct_paper` caller through `marking_options()`, the
    # same as `equivalence_gate`. Setting it without `equivalence_gate` is
    # legal but inert, and each process logs a `marking_flags` warning at
    # startup when that is the case. In the deployed service it is set by
    # `LEMELY_GRADING__ECF_SUBSTITUTION`.
    ecf_substitution: bool = False
    # Spec 2026-09-26 §4 (#9): when on, an answer whose crop re-read disagrees
    # with the first read (`reread_agreement` below 0.8) is marked on the
    # re-read text instead. Independent of `equivalence_gate`; applies to the
    # deterministic MCQ path and the AI path alike. The review flag still
    # fires either way -- substitution never hides a disagreement from the
    # teacher. Off by default: it changes how papers are marked, and no
    # accuracy evidence yet says the re-read is the better reading.
    # Deployed, it is set by LEMELY_GRADING__REREAD_SUBSTITUTION.
    reread_substitution: bool = False

    def marking_options(self) -> MarkingOptions:
        """Return the marking flags as the object ``correct_paper`` takes."""
        return MarkingOptions(
            equivalence_gate=self.equivalence_gate,
            ecf_substitution=self.ecf_substitution,
            reread_substitution=self.reread_substitution,
        )


_ECF_INERT_REASON = "ecf_substitution has no effect unless equivalence_gate is also on"


def marking_options_from(settings: object) -> MarkingOptions:
    """Read marking flags off an untyped or absent settings object.

    For callers such as the accuracy harness, whose ``settings`` is typed
    ``object`` and is ``None`` in unit tests. Anything without a real
    ``GradingSettings`` at ``.grading`` yields the defaults.
    """
    grading = getattr(settings, "grading", None)
    if isinstance(grading, GradingSettings):
        return grading.marking_options()
    return MarkingOptions()


def marking_flags_event(
    options: MarkingOptions,
) -> tuple[Literal["info", "warning"], dict[str, object]]:
    """Decide the level and fields of the startup ``marking_flags`` line.

    ``ecf_substitution`` on with ``equivalence_gate`` off is a legal but
    inert configuration: ECF is applied only on the verdicts path, which
    the gate controls. It logs at warning level so the mismatch is visible
    in Cloud Run logs; the process keeps running.
    """
    fields: dict[str, object] = {
        "equivalence_gate": options.equivalence_gate,
        "ecf_substitution": options.ecf_substitution,
        "reread_substitution": options.reread_substitution,
    }
    if options.ecf_substitution and not options.equivalence_gate:
        fields["ecf_inert"] = True
        fields["reason"] = _ECF_INERT_REASON
        return "warning", fields
    return "info", fields


def log_marking_flags(options: MarkingOptions) -> None:
    """Emit one ``marking_flags`` line recording the process's marking mode."""
    level, fields = marking_flags_event(options)
    log = structlog.get_logger("lemely.marking")
    getattr(log, level)("marking_flags", **fields)


class SandboxSettings(BaseModel):
    """The two scan-render child processes (#260; see `lemely.runtime.sandbox`).

    Each worker's child runs under ``RLIMIT_DATA`` (the real bound: heap and
    private mappings) plus a looser ``RLIMIT_AS`` backstop (address space,
    which also counts shared libraries and reserved-but-untouched memory).
    The extraction worker serves extraction and the upload check; the
    interactive worker serves preview and crop. The limits and the extraction
    timeout are set from the worst admitted scans measured inside each child
    (Task 11; the numbers, the rule and the headroom are in the
    ``lemely.runtime.sandbox`` docstring). The two data limits are part of
    the 2 GiB budget's worst case, which does not fit and which the owner
    accepted on 2026-10-05 (``docs/ci-cd.md``, "Memory budget"). The
    timeouts bound one call, including any wait for a busy worker, except
    where a caller bounds that wait apart (``lock_timeout``: a scheme parse
    on the grading path and a marking run's scan render, #294).
    ``scheme_parse_timeout_seconds`` cuts a user mark-scheme parse short, on
    both paths (memory limits do not bound pdfplumber's CPU time).
    ``enabled=False`` runs every target in the calling process, for tests
    that patch a library in that process; it is not a deploy knob.
    Set in the environment as ``LEMELY_SANDBOX__<FIELD>``.
    """

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    start_timeout_seconds: float = Field(default=30.0, gt=0)
    extraction_data_limit_bytes: int = Field(default=640 * 1024 * 1024, ge=64 * 1024 * 1024)
    extraction_address_limit_bytes: int = Field(default=768 * 1024 * 1024, ge=128 * 1024 * 1024)
    interactive_data_limit_bytes: int = Field(default=640 * 1024 * 1024, ge=64 * 1024 * 1024)
    interactive_address_limit_bytes: int = Field(default=768 * 1024 * 1024, ge=128 * 1024 * 1024)
    extraction_timeout_seconds: float = Field(default=180.0, gt=0)
    upload_check_timeout_seconds: float = Field(default=20.0, gt=0)
    scheme_parse_timeout_seconds: float = Field(default=20.0, gt=0)
    preview_timeout_seconds: float = Field(default=15.0, gt=0)
    crop_timeout_seconds: float = Field(default=10.0, gt=0)

    @model_validator(mode="after")
    def _data_limits_fit_their_address_limits(self) -> SandboxSettings:
        """``RLIMIT_DATA`` above ``RLIMIT_AS`` would make the backstop the real bound."""
        for worker in ("extraction", "interactive"):
            data = getattr(self, f"{worker}_data_limit_bytes")
            address = getattr(self, f"{worker}_address_limit_bytes")
            if data > address:
                raise ValueError(
                    f"sandbox.{worker}_data_limit_bytes ({data}) must not exceed "
                    f"sandbox.{worker}_address_limit_bytes ({address})"
                )
        return self


#: The placeholder default of ``StorageSettings.tutor_evidence_bucket``. A
#: directory name for the ``local`` backend; for ``gcs`` it is a bucket name in
#: Google's global namespace that no Lemely project owns, so
#: :class:`~lemely.io.storage_gcs.GcsStorageBackend` refuses every operation on
#: it, at first use rather than at startup (SC-22).
DEFAULT_TUTOR_EVIDENCE_BUCKET = "lemely-tutor-evidence"
#: Placeholders too, refused by :class:`~lemely.io.storage_gcs.GcsCorpusStore` the same way.
DEFAULT_CORPUS_BUCKET = "lemely-corpus"
DEFAULT_CORPUS_UPLOADS_BUCKET = "lemely-corpus-uploads"


class StorageSettings(BaseModel):
    """Object storage for uploads (P2.5) and profile pictures (spec 2026-09-03, DS7/DS12).

    ``backend`` selects the implementation ``lemely.web.deps.get_storage_backend``
    builds: ``local`` (the default — files under ``paths.output_dir/storage``,
    for dev, compose and CI) or ``gcs`` (Google Cloud Storage via the official
    SDK, authenticated with application-default credentials — the Cloud Run
    runtime service account in production). Overrides via ``[storage]`` in
    ``lemely.toml`` or ``LEMELY_STORAGE__*`` env vars.

    There is no Supabase Storage backend: DS7 removed it, and #220's
    ``provider = "supabase"`` path came off with it. The two names are
    deliberately different — a config written for ``provider`` fails loudly
    against ``extra="forbid"`` rather than silently selecting a backend that
    no longer exists.

    **Why the bucket defaults carry a ``lemely-`` prefix.** GCS bucket names
    are a single *global* namespace shared by every Google Cloud customer, so
    bare ``uploads`` and ``avatars`` are long since taken and could never be
    created — a default that can only ever fail is worse than no default. For
    ``local`` these are directory names under ``paths.output_dir/storage``,
    where the prefix is merely harmless. The deployed pipeline does not rely
    on these defaults at all: ``.github/workflows/deploy.yml`` sets
    ``LEMELY_STORAGE__BUCKET``/``__AVATAR_BUCKET``/``__TUTOR_EVIDENCE_BUCKET``
    per environment (project id + environment suffix), which is what keeps
    staging and production from sharing one bucket.

    The evidence bucket's default is the one a deploy must never use, because
    whoever owned a bucket of that name would receive tutors' identity and
    qualification documents: the gcs backend refuses every evidence operation
    on it (fail closed, at first use, so the app and its other buckets still
    start), and checks any other configured bucket is private and owned by
    project ``gcs_project_number`` before its first use. The check is in the
    backend, not here, because ``local`` keeps the default (and ignores the
    number) and a settings-level refusal would also reject a ``gcs``
    configuration that never touches tutoring.
    """

    model_config = ConfigDict(extra="forbid")
    backend: Literal["local", "gcs"] = "local"
    # `min_length=1` is not decoration: an unset GitHub Actions variable
    # renders as the empty string, so a mistyped `vars.` reference in
    # deploy.yml would otherwise boot a service that writes every object to
    # bucket "" and fails at the first upload instead of at startup.
    bucket: str = Field(default="lemely-uploads", min_length=1)
    signed_url_ttl_seconds: int = Field(default=3600, ge=1)
    # Profile pictures (student/teacher avatars) live in their own bucket,
    # separate from `bucket` (self-mark scans/mark schemes) — the two have
    # different retention/access shapes and no reason to share a namespace.
    avatar_bucket: str = Field(default="lemely-avatars", min_length=1)
    avatar_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1)
    # Tutor evidence documents (qualification scans for admin approval) live in
    # their own PRIVATE bucket: they are PII, are only ever opened by an admin
    # through a short-lived signed URL, and must never share a namespace with
    # the public-ish avatars or the student scans. `lemely-` prefix: see above;
    # unlike the other two, the gcs backend refuses every operation on this default.
    tutor_evidence_bucket: str = Field(default=DEFAULT_TUTOR_EVIDENCE_BUCKET, min_length=1)
    # TTL of the admin evidence signed URL. Far shorter than `signed_url_ttl_seconds`
    # on purpose: the link is minted per open, served as an attachment, and a
    # leaked one should die in minutes.
    tutor_evidence_signed_url_ttl_seconds: int = Field(default=300, ge=1)
    # Admin corpus files: verified files in one private bucket (never deleted or
    # overwritten by the app), unverified browser uploads in another (emptied
    # after two days). Checked like the evidence bucket; must be two buckets.
    corpus_bucket: str = Field(default=DEFAULT_CORPUS_BUCKET, min_length=1)
    corpus_uploads_bucket: str = Field(default=DEFAULT_CORPUS_UPLOADS_BUCKET, min_length=1)
    # Production only: staging's corpus bucket, the one bucket a release may copy
    # files from (`lemely.io.corpus_copy`). A copy link naming any other bucket is
    # refused, and unset refuses every link. deploy.yml renders it blank outside
    # production; blank reads as unset.
    release_source_bucket: Annotated[str | None, BeforeValidator(_blank_to_none)] = None
    # GCP project id for the GCS client. Optional: Application Default
    # Credentials usually carry (or can infer) a project on their own; set
    # this only when ADC's own inference is wrong or absent (e.g. a
    # user-account credential with no associated quota project).
    gcs_project: OptionalCredential = None
    # This project's NUMBER (not its id). The gcs backend uses the tutor
    # evidence bucket only if the bucket's owning project is this one: a
    # stranger who registered `<project>-tutor-evidence-<env>` first could make
    # it private and grant our runtime account access, and only the owner's
    # number tells that bucket from ours (SC-22). Unset under gcs refuses the
    # evidence bucket (fail closed) and leaves the other buckets alone; `local`
    # ignores it. deploy.yml derives it from the workload identity provider's
    # resource name. Blank reads as unset, like the credentials above, because
    # an unset GitHub Actions output renders as the empty string.
    gcs_project_number: Annotated[int | None, BeforeValidator(_blank_to_none)] = Field(
        default=None, ge=1
    )


class PushSettings(BaseModel):
    """Web-push (VAPID) application-server credentials (P5.6 chunk B, D5.10).

    Overrides via ``lemely.toml`` under the ``[push]`` section or
    ``LEMELY_PUSH__*`` env vars.

    **All three credential fields default to ``None`` and that is a supported
    state, not a misconfiguration** (D5.9 §4): with any of them missing the
    transport reports itself unavailable and the notification inbox keeps
    working. This machine has no VAPID keys, so treating their absence as an
    error would fail every notification in exactly the environment the tests
    run in.

    ``vapid_public_key`` is deliberately a plain ``str`` and not a
    :class:`SecretStr`: it is handed to every browser that subscribes, so
    wrapping it would imply a confidentiality it does not have. The private
    key is a secret and is typed as one.
    """

    model_config = ConfigDict(extra="forbid")
    # Base64url-encoded uncompressed P-256 point (65 bytes), the value the
    # browser passes to ``pushManager.subscribe`` as ``applicationServerKey``.
    vapid_public_key: OptionalCredential = None
    # Base64url-encoded 32-byte P-256 private scalar.
    vapid_private_key: OptionalSecret = None
    # RFC 8292 ``sub`` claim: a ``mailto:`` or ``https:`` contact for whoever
    # operates this application server, so a push service can reach us.
    vapid_subject: OptionalCredential = None
    # RFC 8030 ``TTL``: how long the push service may hold an undelivered
    # message. A day matches the cadence of the notifications this build sends.
    ttl_seconds: int = Field(default=86400, ge=0)
    # Per-request timeout when talking to a push service. Kept short because
    # every push is a best-effort side effect of an already-committed action
    # (D5.9 §1) and must never make a student wait.
    timeout_seconds: float = Field(default=10.0, gt=0)


class NotificationsSettings(BaseModel):
    """The in-process notification sweeper (push-delivery spec §4).

    Overrides via ``lemely.toml`` under the ``[notifications]`` section or
    ``LEMELY_NOTIFICATIONS__*`` env vars.

    ``create_app`` starts one asyncio task that, every ``sweep_poll_seconds``,
    runs the three jobs in :mod:`lemely.web.scheduled_notifications` — due
    announcements, ``streak_warning``, ``study_plan_reminder`` — each wrapped
    so a job that throws is a logged warning and the other two still run.

    **``sweeper_enabled`` is ``False`` under test** (``tests/conftest.py``
    sets the env var for the whole suite) so the suite never races a
    background task; the default is ``True`` because a deployment that forgot
    to enable it would silently deliver nothing on a timer.

    The two hours are civil hours **in each recipient's own zone**
    (``users.timezone``, spec §3), never the server's: a student in Los
    Angeles is warned at their 19:00, not Cairo's.
    """

    model_config = ConfigDict(extra="forbid")
    sweeper_enabled: bool = True
    # How often the sweep loop runs. A minute is fine-grained enough for a
    # 19:00 warning and coarse enough that an idle deployment does almost
    # nothing between ticks (the per-zone memo skips a zone once it is done).
    sweep_poll_seconds: int = Field(default=60, ge=1)
    # ``streak_warning`` fires once the recipient's local time is at or past
    # this hour (spec §2: late enough that "nothing logged today" is true of
    # most of the day, early enough to act on).
    streak_warning_hour: int = Field(default=19, ge=0, le=23)
    # ``study_plan_reminder`` fires once the recipient's local time is at or
    # past this hour, for every incomplete session dated today.
    study_plan_reminder_hour: int = Field(default=8, ge=0, le=23)
    # Guards ``POST /api/internal/jobs/sweep``, which Cloud Scheduler calls every minute with
    # this value in an ``X-Cron-Secret`` header to run one sweeper pass (Cloud Run scales the
    # in-process loop to nothing when idle). Unset (the default) the endpoint answers 503.
    # Never put it in ``lemely.toml``: deployed it is ``LEMELY_NOTIFICATIONS__JOBS_SECRET``.
    jobs_secret: OptionalSecret = None
    # The value ``jobs_secret`` had before a rotation, accepted beside it while Cloud Scheduler is
    # still sending it (docs/deployment.md section 5.2: set this to the old value and
    # ``jobs_secret`` to the new one, deploy, confirm one Scheduler run, clear this, deploy).
    # Unset or blank means
    # no rotation is in progress. Deployed it is ``LEMELY_NOTIFICATIONS__JOBS_SECRET_PREVIOUS``.
    jobs_secret_previous: OptionalSecret = None
    # Wall-clock budget of one sweep pass through ``Sweeper.sweep_exclusive`` (the trigger route
    # and the loop). Once spent, the jobs not yet started are skipped and run next tick. It must
    # leave at least 30 s under Cloud Scheduler's attempt deadline (90 s in ``scheduler-jobs.json``)
    # for the cold start, the proxy and the job in flight when the budget runs out.
    sweep_pass_budget_seconds: int = Field(default=60, ge=1)
    # What the sweep expects one unit of work to take, so it starts a unit only while the pass
    # budget still has room for it: a database-only row, plus this much for each outbound Paymob
    # request the unit makes. A saved-card charge (two requests) comes to about 15 s.
    sweep_row_seconds: float = Field(default=1.0, gt=0)
    sweep_paymob_request_seconds: float = Field(default=7.0, gt=0)
    # The longest one unit's database work may take, part of a unit's worst case. The worst case
    # of every unit the sweep starts must end under the sweep lock's idle timeout.
    sweep_row_hard_seconds: float = Field(default=5.0, gt=0)


#: Postgres ends the sweep's lock transaction after it has been idle this long
#: (``Sweeper.sweep_exclusive`` sets it for that transaction alone). The lock connection is idle
#: for the whole pass, so past this the lock is gone and the pass fails at commit. Postgres
#: enforces it whatever the process does; the sweep's own timeout arithmetic only plans under it.
SWEEP_LOCK_IDLE_TIMEOUT_SECONDS: Final = 240
#: Kept free under that limit for the commit and for scheduling slack.
SWEEP_HARD_LIMIT_MARGIN_SECONDS: Final = 30
#: Outbound requests inside one claimed saved-card charge: the intention, then the payment.
CHARGE_REQUESTS: Final = 2


def sweep_unit_typical_seconds(notifications: NotificationsSettings, *, requests: int) -> float:
    """What a sweep unit with ``requests`` outbound Paymob requests is expected to take."""
    return notifications.sweep_row_seconds + requests * notifications.sweep_paymob_request_seconds


def sweep_unit_hard_seconds(
    notifications: NotificationsSettings, paymob: PaymobSettings, *, requests: int
) -> float:
    """The longest a sweep unit with ``requests`` Paymob requests can take before it gives up.

    Each request is bounded by the sum of its four client timeouts (a read timeout bounds each
    read, so a server that trickles bytes can exceed it; that case is not covered). This is an
    estimate for planning, not a wall-clock guarantee: it assumes the process keeps its CPU.
    """
    return notifications.sweep_row_hard_seconds + requests * paymob.request_hard_seconds


class UsageSettings(BaseModel):
    """Usage metering (paymob billing spec §2.4, §5.7).

    Overrides via ``lemely.toml`` under ``[usage]`` or ``LEMELY_USAGE__*`` env vars.

    ``enforce`` is true in every deployed environment: every LLM-backed route reserves
    against the usage ledger and answers 402 when the payer chain cannot cover the top of
    the estimate. ``tests/conftest.py`` sets it false for the suite, so route tests written
    before metering need no ledger; the metering tests build an enforcing ``UsageMeter``
    themselves. Not emitted to ``lemely.toml.example``: nobody setting Lemely up turns it off.
    """

    model_config = ConfigDict(extra="forbid")
    enforce: bool = True


class TutoringSettings(BaseModel):
    """The tutoring marketplace (spec docs/tutoring/SPEC.md §b).

    Overrides via ``lemely.toml`` under the ``[tutoring]`` section or
    ``LEMELY_TUTORING__*`` env vars.

    ``email_daily_cap`` bounds the tutoring-email outbox job: once this many
    tutoring mails were sent in the last 24 hours, further pending rows are
    marked ``skipped`` rather than sent. A skipped row is final: it is not retried.

    ``parent_instant_email_daily_cap`` is the same bound for the parents' instant emails (a new
    marked paper, a message from a teacher, something to look at), counted on their own: only
    instant mails count against it, and they never count against ``email_daily_cap``, so a busy
    day of parent mail cannot drop a booking mail, nor the reverse.

    The defaults are 35 each: 70 of Resend's 100/day free quota, which account mail
    (:class:`EmailSettings`: sign-up and reset) and the contact form share. That leaves 30 a day
    as a reserve for them. It is a reserve, not a guarantee: the contact form's own daily limit
    draws on the same quota, and a provider refusal marks a row ``failed``, which is not retried
    either.
    """

    model_config = ConfigDict(extra="forbid")
    email_daily_cap: int = Field(default=35, ge=0)
    parent_instant_email_daily_cap: int = Field(default=35, ge=0)


class TeamSettings(BaseModel):
    """Teacher seats and assistants (paymob billing spec §2.2, §4.4).

    Overrides via ``lemely.toml`` under ``[team]`` or ``LEMELY_TEAM__*`` env vars.

    ``enforce_teacher_seats`` is true in every deployed environment: a student's join
    of a school-less class whose teacher has no free seat is refused (409
    ``no_free_seat``). ``tests/conftest.py`` sets it false for the suite, so class-join
    tests written before seats need no plan; the seat tests enforce explicitly. Not
    emitted to ``lemely.toml.example``: nobody setting Lemely up turns it off.
    """

    model_config = ConfigDict(extra="forbid")
    enforce_teacher_seats: bool = True


class EdgeSettings(BaseModel):
    """What proves a request came through the Cloudflare Worker.

    The Worker adds ``X-Lemely-Edge-Secret`` to every request it forwards. Where a route uses
    the edge guard (:func:`lemely.web.edge.edge_caller`), a request without the matching header
    is refused when ``origin_secret`` is set, and only then is ``CF-Connecting-IP`` trusted as
    the caller's address. Unset (dev, tests) the guard is off and the socket peer is used.
    Deployed it is ``LEMELY_EDGE__ORIGIN_SECRET``; never put it in ``lemely.toml``.
    """

    model_config = ConfigDict(extra="forbid")
    origin_secret: OptionalSecret = None
    # The value being rotated out: still accepted (never sent by the Worker) so a rotation can
    # roll out without refusing requests that carry the old one. Blank means unset.
    origin_secret_previous: OptionalSecret = None


class WaitlistSettings(BaseModel):
    """The landing-page waitlist's scheduled digest.

    ``digest_secret`` guards ``POST /api/internal/waitlist/digest``, which Cloud Scheduler
    calls once a day with the value in an ``X-Cron-Secret`` header. Unset (the default) the
    endpoint answers 404, so a machine with no secret never exposes a trigger. Never put it
    in ``lemely.toml``: deployed it is the ``LEMELY_WAITLIST__DIGEST_SECRET`` environment
    variable.
    """

    model_config = ConfigDict(extra="forbid")
    digest_secret: OptionalSecret = None
    # Cloudflare Turnstile for step 1 (``POST /api/waitlist``). With no secret the check is
    # skipped (dev, tests); with one, a missing or invalid token is refused. The site key is
    # public and reaches the SPA through ``GET /api/waitlist/config``.
    turnstile_secret_key: OptionalSecret = None
    turnstile_site_key: OptionalCredential = None


class AutomationSettings(BaseModel):
    """The admin console's reference-data automations (staging only).

    ``secret`` guards ``POST /api/internal/automations/tick``, which Cloud Scheduler calls every
    minute in staging with the value in an ``X-Cron-Secret`` header. Unset (the default, and
    production, where the deploy renders it blank) the endpoint answers 404. Never put it in
    ``lemely.toml``: deployed it is the ``LEMELY_AUTOMATION__SECRET`` environment variable.
    """

    model_config = ConfigDict(extra="forbid")
    secret: OptionalSecret = None


class TasksSettings(BaseModel):
    """Background work run as Cloud Tasks requests on the ``lemely-worker`` service.

    ``backend="inline"`` (the default, and the only mode for local dev and tests) runs a
    job on a daemon thread in this process, which is today's behaviour. ``"cloud"`` creates
    an HTTP task that Cloud Tasks delivers to ``worker_url`` with an OIDC token for
    ``invoker_service_account`` and the ``X-Cron-Secret`` header set to ``secret``.
    ``serve_worker_routes`` mounts ``/api/internal/tasks/*`` and is true only on the worker
    service. ``serve_task_routes`` mounts the same secret-guarded routes on the backend, which
    receives flashcard-deck tasks (``backend_url``, queue ``flashcards_queue``) so they never
    wait behind marking on the worker's queue; unlike the worker flag it leaves the sweeper on,
    except with ``backend="cloud"``, where the sweep is a self-rescheduling task on that route
    (``POST /sweep``) and the in-process loop is off.
    ``marking_via_tasks`` sends quiz marking to the worker queue; with it false, ``backend="cloud"``
    leaves marking on a thread in the API process. ``student_marking_via_tasks`` is the same
    switch for student paper marking alone (off by default; quiz marking is unaffected, and
    either can be turned off without the other). The backend routes check the secret and a
    verified OIDC token for ``backend_url`` from ``invoker_service_account``; unset, they 404.
    Deployed, every field is a ``LEMELY_TASKS__*`` environment variable; never put
    ``secret`` in ``lemely.toml``.
    """

    model_config = ConfigDict(extra="forbid")
    backend: Literal["inline", "cloud"] = "inline"
    secret: OptionalSecret = None
    project: str | None = None
    location: str = "us-central1"
    queue: str = "lemely-local-worker"
    worker_url: str | None = None
    flashcards_queue: str = "lemely-local-flashcards"
    backend_url: str | None = None
    invoker_service_account: str | None = None
    serve_worker_routes: bool = False
    serve_task_routes: bool = False
    marking_via_tasks: bool = False
    student_marking_via_tasks: bool = False
    # Cloud Tasks allows 15 s to 30 min for HTTP targets; the worker's --timeout matches.
    dispatch_deadline_seconds: int = Field(default=1800, ge=15, le=1800)


class AccessSettings(BaseModel):
    """Who may create or use an account while Lemely is not launched.

    ``allowed_email_domains`` is the allow-list. **Empty means open** (local dev, tests, and the
    day access is opened): no check runs anywhere. Non-empty, only accounts whose verified email
    domain equals an entry may sign up, log in or call any authenticated route; everyone else
    gets 403 ``access_restricted``. Matching is exact and case-insensitive
    (:func:`lemely.core.access.is_allowed_email`); a subdomain is not its parent.

    Deployed it is ``LEMELY_ACCESS__ALLOWED_EMAIL_DOMAINS``, a comma-separated list
    (``lemelyig.com`` or ``lemelyig.com,example.org``); in ``lemely.toml`` a list. A JSON array
    in the environment works too. Setting it empty opens access again.
    """

    model_config = ConfigDict(extra="forbid")

    # ``NoDecode`` keeps pydantic-settings from JSON-parsing the env value, so a plain
    # ``lemelyig.com`` is accepted as well as ``["lemelyig.com"]``.
    allowed_email_domains: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator("allowed_email_domains", mode="before")
    @classmethod
    def _parse_domains(cls, value: object) -> object:
        """Accept a comma/space-separated string or a list; normalise and validate each entry."""
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                import json

                value = json.loads(stripped)
            else:
                value = stripped.replace(",", " ").split()
        if not isinstance(value, list | tuple):
            return value
        domains: list[str] = []
        for entry in value:
            if not isinstance(entry, str):
                raise ValueError(f"allowed_email_domains entries must be strings, got {entry!r}")
            text = entry.strip()
            if not text:
                continue
            domain = text.lower().removeprefix("@")
            if not text.isascii() or not _ACCESS_DOMAIN.fullmatch(domain):
                raise ValueError(f"{entry!r} is not a domain such as 'lemelyig.com'")
            if domain not in domains:
                domains.append(domain)
        return domains

    @property
    def restricted(self) -> bool:
        """Whether access is limited to :attr:`allowed_email_domains` (a non-empty list)."""
        return bool(self.allowed_email_domains)


class EmailSettings(BaseModel):
    """Transactional-email credentials for the account-lifecycle mails (D7.7).

    Overrides via ``lemely.toml`` under the ``[email]`` section or
    ``LEMELY_EMAIL__*`` env vars.

    **``api_key`` defaults to ``None`` and that is a supported state, not a
    misconfiguration**, exactly as :class:`PushSettings` treats its VAPID keys:
    with no key, ``lemely.web.deps`` wires
    :class:`~lemely.auth.email.MockEmailProvider` and signup still completes —
    the link is logged instead of posted. Every developer machine and every CI
    run is in that state, so treating absence as an error would fail the suite
    in exactly the environment it runs in.

    **Why Resend and not Cloudflare.** The domain's DNS is on Cloudflare and the
    SPF/DKIM/DMARC records that authorise this sender live in that zone (see
    ``docs/email-delivery.md``), but Cloudflare Email Sending is *not available*
    on the Workers Free plan — only inbound Email Routing is, plus outbound to
    addresses already verified inside the account, which a stranger signing up
    never is. Resend's free tier (3,000 mails/month, 100/day) covers the same
    ground at no cost. The transport is a detail behind
    :class:`~lemely.auth.email.EmailProvider`; the ``From:`` domain the
    recipient sees is ``lemelyig.com`` either way.
    """

    model_config = ConfigDict(extra="forbid")
    # Resend API key (``re_...``). Absent => the mock provider, see above. Never
    # commit this. Deployed it arrives from the ``RESEND_API_KEY`` GitHub
    # Actions environment secret, which ``deploy.yml`` hands to Cloud Run as
    # ``LEMELY_EMAIL__API_KEY``; locally, export that variable in the shell.
    api_key: OptionalSecret = None
    # Public origin of the SPA that the emailed links point at. Required
    # because AuthService mints links as *frontend routes*, not URLs:
    # ``_mint_verification_link`` returns ``/verify-email/<token>``, which the
    # SPA can navigate to directly but which is meaningless in an inbox — a
    # mail client resolving that root-relative href against no base produced
    # ``http:///verify-email/<token>``, an unreachable URL with an empty host.
    # A real provider therefore joins this origin onto the link before sending.
    # It lives here rather than in ``[auth]`` because the emailed mail is its
    # only consumer; the dev link returned through the API stays relative,
    # which is what the SPA wants. ``deploy.yml`` sets it per environment
    # (staging.lemelyig.com vs lemelyig.com) rather than leaning on this
    # default, so a misconfigured staging cannot mail production links.
    app_base_url: AbsoluteOrigin = "https://lemelyig.com"
    # Envelope sender. Must be on a domain verified with the provider *and*
    # carrying this sender's SPF/DKIM records in the Cloudflare zone, or mail is
    # rejected outright rather than merely landing in spam.
    from_address: str = "noreply@lemelyig.com"
    # Display name shown beside the address in a recipient's client.
    from_name: str = "Lemely"
    # Where a recipient's reply goes. ``None`` means replies return to
    # ``from_address`` — an unattended mailbox, which is why this is worth
    # setting to a real inbox once one exists.
    reply_to: OptionalCredential = None
    # Inbox that receives landing-page questions (``POST /api/contact``). The
    # visitor's own address is set as Reply-To on that mail, not here.
    contact_address: str = "contact@lemelyig.com"
    # Inbox that receives automation alerts. Separate from ``contact_address`` so
    # operational mail never lands among visitor questions.
    alert_address: str = "alerts@lemelyig.com"
    # Per-request timeout. Short on purpose: verification mail is a best-effort
    # side effect of an already-created account (``AuthService`` rule 4 — see
    # ``_try_send_verification``), and must never make a signup hang.
    timeout_seconds: float = Field(default=10.0, gt=0)
    # Base URL of the Resend REST API. A field rather than a constant purely so
    # a test can point it at a local stub without monkeypatching the module.
    api_base_url: str = "https://api.resend.com"


#: An optional positive integer id where a blank env var means "not set".
OptionalId = Annotated[int | None, BeforeValidator(_blank_to_none)]

#: Paymob's key prefixes carry the mode: ``egy_sk_test_...``, ``egy_pk_live_...`` (skill
#: ``intention-api.md``; the same shape without a region prefix also exists). A key with no
#: such prefix has no readable mode.
_PAYMOB_KEY_MODE_RE = re.compile(r"^(?:[a-z]{2,4}_)?[sp]k_(test|live)_")


def _paymob_key_mode(key: str | None) -> Literal["test", "live"] | None:
    """``"test"`` or ``"live"`` from a Paymob key's prefix, ``None`` when it shows neither."""
    match = _PAYMOB_KEY_MODE_RE.match(key or "")
    if match is None:
        return None
    return "live" if match.group(1) == "live" else "test"


class PaymobKeyModeError(RuntimeError):
    """Startup refused: a test-mode Paymob key where live keys are required (``expect_live``)."""


class PaymobSettings(BaseModel):
    """Paymob (Egypt) credentials and endpoints (billing spec §3, §7).

    Overrides via ``LEMELY_PAYMOB__*`` env vars (``lemely.toml`` ``[paymob]`` also
    works but is not emitted in ``lemely.toml.example``: every field here is a
    credential or a deploy-time origin, never a knob someone sets up locally).

    **Every credential defaults to ``None`` and that is a supported state**, as for
    :class:`EmailSettings` and :class:`PushSettings`: an unregistered GitHub secret
    renders as ``""``, ``_blank_to_none`` maps it to ``None``, ``checkout_configured``
    is ``False``, checkout answers 503 and the webhook answers 503. Metering never
    calls Paymob, so allowances and credits keep working (spec §6).

    ``secret_key`` (``Authorization: Token``) authorises intentions, refunds and voids;
    ``api_key`` mints the one-hour auth token used for inquiry and subscriptions;
    ``hmac_secret`` verifies callbacks; ``card_token_key`` (urlsafe base64 of 32
    bytes) encrypts saved-card tokens at rest. All four are server-only and typed
    :class:`SecretStr`. ``public_key`` is handed to the browser inside the Unified
    Checkout URL and is deliberately a plain ``str``, like ``vapid_public_key``.

    ``notification_base_url`` / ``redirection_base_url`` are the public origins the
    webhook route and the SPA return page are joined onto; ``deploy.yml`` sets them
    per environment so a staging intention never calls back into production.
    """

    # A validation error echoes its input by default, which here is the credentials.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    secret_key: OptionalSecret = None
    public_key: OptionalCredential = None
    api_key: OptionalSecret = None
    hmac_secret: OptionalSecret = None
    card_integration_id: OptionalId = Field(default=None, ge=1)
    moto_integration_id: OptionalId = Field(default=None, ge=1)
    apple_pay_integration_id: OptionalId = Field(default=None, ge=1)
    card_token_key: OptionalSecret = None
    api_base: AbsoluteOrigin = "https://accept.paymob.com"
    checkout_base: AbsoluteOrigin = "https://eg.checkout.paymob.com"
    notification_base_url: AbsoluteOrigin = "https://lemelyig.com"
    redirection_base_url: AbsoluteOrigin = "https://lemelyig.com"
    # ``timeout_seconds`` bounds each read. Connecting, sending the body and waiting for a pooled
    # connection have their own shorter limits, because the sweep starts a saved-card charge only
    # when the worst case of its requests, the sum of all four limits each, still ends well under
    # the sweep lock's idle timeout (``Settings`` checks this).
    timeout_seconds: float = Field(default=20.0, gt=0)
    connect_timeout_seconds: float = Field(default=5.0, gt=0)
    write_timeout_seconds: float = Field(default=5.0, gt=0)
    pool_timeout_seconds: float = Field(default=5.0, gt=0)
    # Whether Paymob's ``PUT subscriptions/{id}`` can change ``amount_cents`` on a
    # ``use_transaction_amount=true`` plan (spec section 10 question 7, sandbox S14). When
    # false, upgrades are refused, seat reductions that need a lower amount are refused, and
    # extra seats are charged at each renewal by Phase 06's fallback job (index R19). Default
    # true until the sandbox answers.
    subscription_amount_updatable: bool = True
    # Test and live share one base URL, so the mode comes only from the keys and Integration
    # IDs. ``deploy.yml`` sets this for production alone: a production start on test keys
    # would sell real credits for test cards (skill audit I2).
    expect_live: bool = False

    @property
    def request_hard_seconds(self) -> float:
        """The longest one request can take before the client gives up on it."""
        return (
            self.connect_timeout_seconds
            + self.write_timeout_seconds
            + self.timeout_seconds
            + self.pool_timeout_seconds
        )

    @property
    def key_mode_mismatch(self) -> bool:
        """True when the public and secret keys are readably in different modes (test vs live).

        Paymob answers 404 at checkout for a mixed pair. Only a key whose prefix shows its mode
        is judged (the suite's fixtures use bare ``sk``/``pk``), and an unset key is a supported
        state. Not fatal: the app starts, :attr:`checkout_configured` is ``False`` and the
        client refuses writes until the keys are fixed (:meth:`log_key_mode_mismatch` alerts).
        """
        secret_mode = _paymob_key_mode(
            self.secret_key.get_secret_value() if self.secret_key is not None else None
        )
        public_mode = _paymob_key_mode(self.public_key)
        return secret_mode is not None and public_mode is not None and secret_mode != public_mode

    def require_live_keys(self) -> None:
        """Refuse to start on a test-mode key when ``expect_live`` is set (production).

        Raises :class:`PaymobKeyModeError`, a plain ``RuntimeError`` and deliberately not a
        pydantic ``ValidationError``: those carry the whole offending input, credentials
        included, in ``errors()`` and ``json()``. The message names the field, never the key.
        Integration IDs carry no mode marker, so "the IDs are the Live ones" stays on the
        go-live checklist.
        """
        if not self.expect_live:
            return
        secret = self.secret_key.get_secret_value() if self.secret_key is not None else None
        for name, key in (("secret_key", secret), ("public_key", self.public_key)):
            if _paymob_key_mode(key) == "test":
                raise PaymobKeyModeError(
                    f"paymob.{name} is a test-mode key but paymob.expect_live is set "
                    "(production): refusing to start on test keys"
                )

    def log_key_mode_mismatch(self) -> bool:
        """Log ``paymob_key_mode_mismatch`` (error, ``alert=True``) and return ``True`` if any."""
        if not self.key_mode_mismatch:
            return False
        structlog.get_logger("lemely.paymob").error(
            "paymob_key_mode_mismatch",
            alert=True,
            detail="paymob.secret_key and paymob.public_key are in different modes; "
            "checkout and Paymob writes answer 503 until they match",
        )
        return True

    @property
    def key_mode(self) -> Literal["test", "live"]:
        """The mode objects made with these keys live in (Paymob plan ids exist in one mode only).

        Read from the secret key's prefix. A key with no readable prefix (the suite's bare
        fixtures, an unset key) is judged by ``expect_live``: live where production insists on
        it, test everywhere else.
        """
        mode = _paymob_key_mode(
            self.secret_key.get_secret_value() if self.secret_key is not None else None
        )
        return mode or ("live" if self.expect_live else "test")

    @property
    def checkout_configured(self) -> bool:
        """True when a one-off card checkout can be created and its callback verified."""
        return not self.key_mode_mismatch and all(
            value is not None
            for value in (
                self.secret_key,
                self.public_key,
                self.api_key,
                self.hmac_secret,
                self.card_integration_id,
            )
        )


class _RemovedKeysDotEnvSource(DotEnvSettingsSource):
    """pydantic-settings' ``.env`` source minus every F4-removed key.

    The same filter :func:`_pop_removed_env_vars` applies to ``os.environ``
    and :func:`_drop_removed_config_keys` applies to TOML, on the third
    source ``Settings`` reads (spec 2026-09-26 §11, #6). Keys arrive
    lower-cased under ``case_sensitive=False``, hence the ``.upper()``.
    """

    def _load_env_vars(self) -> Mapping[str, str | None]:
        lookup = _removed_env_var_lookup()
        return {k: v for k, v in super()._load_env_vars().items() if k.upper() not in lookup}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LEMELY_",
        env_nested_delimiter="__",
        env_file=".env",
        extra="forbid",
        # gemini_api_key uses a validation_alias (see below). Without this,
        # model_validate(model_dump()) round-trips (used by test fixtures and
        # any code that reconstructs Settings from a dump) would reject the
        # field-name key as an extra input. Allow both field name and aliases.
        populate_by_name=True,
        # A validation error echoes its input by default, and this model's input holds every
        # credential. ``str(exc)`` is what a startup traceback prints to the logs.
        hide_input_in_errors=True,
    )
    # Which deployment this is. Reference data is writable only in staging, and
    # unset is read only (lemely/reference_admin/gate.py); it never blocks boot,
    # so a misspelt value is also unset (D1).
    environment: Annotated[
        Literal["staging", "production"] | None, BeforeValidator(_known_environment)
    ] = None
    gradio: GradioSettings = GradioSettings()
    paths: PathsSettings = PathsSettings()
    logging: LoggingSettings = LoggingSettings()
    gemini: GeminiSettings = GeminiSettings()
    accuracy_eval: AccuracyEvalSettings = AccuracyEvalSettings()
    det_parser: DetParserSettings = DetParserSettings()
    integrity: IntegritySettings = IntegritySettings()
    binding: BindingSettings = BindingSettings()
    grading: GradingSettings = GradingSettings()
    sandbox: SandboxSettings = SandboxSettings()
    storage: StorageSettings = StorageSettings()
    push: PushSettings = PushSettings()
    notifications: NotificationsSettings = NotificationsSettings()
    email: EmailSettings = EmailSettings()
    tutoring: TutoringSettings = TutoringSettings()
    usage: UsageSettings = UsageSettings()
    team: TeamSettings = TeamSettings()
    paymob: PaymobSettings = PaymobSettings()
    waitlist: WaitlistSettings = WaitlistSettings()
    flashcard_worker_secret: OptionalSecret = None
    tasks: TasksSettings = TasksSettings()
    automation: AutomationSettings = AutomationSettings()
    access: AccessSettings = AccessSettings()
    edge: EdgeSettings = EdgeSettings()
    database: DatabaseSettings = DatabaseSettings()
    supabase: SupabaseSettings = SupabaseSettings()
    auth: AuthSettings = AuthSettings()
    # Accept the app-specific ``LEMELY_GEMINI_API_KEY`` plus the two unprefixed
    # names the google-genai SDK reads directly (``GEMINI_API_KEY`` /
    # ``GOOGLE_API_KEY``). Without these aliases only ``LEMELY_GEMINI_API_KEY``
    # populated ``settings.gemini_api_key``, so a user who exported only
    # ``GEMINI_API_KEY`` got a working CLI/Gradio but a silently-degraded web
    # portal (which gates AI features on ``settings.gemini_api_key``). One env
    # var now works everywhere. Priority follows declaration order.
    gemini_api_key: OptionalSecret = Field(
        default=None,
        validation_alias=AliasChoices("LEMELY_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
    )
    # Anthropic provider key (cost-ladder). Env-only, like the Gemini key.
    anthropic_api_key: OptionalSecret = Field(
        default=None,
        validation_alias=AliasChoices("LEMELY_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
    )
    # The Claude gateway the local wrapper supplies (a base URL plus the key above). The
    # mark-scheme call goes through it when ``environment`` is unset, as ``claude/<model>``;
    # deployed (staging, production) it goes to the API directly on the bare model id. An
    # empty value counts as unset.
    anthropic_base_url: Annotated[str | None, BeforeValidator(_empty_is_none)] = Field(
        default=None,
        validation_alias=AliasChoices("LEMELY_ANTHROPIC_BASE_URL", "ANTHROPIC_BASE_URL"),
    )

    @model_validator(mode="after")
    def _a_charge_ends_inside_the_sweep_lock(self) -> Settings:
        """A charge started at the end of the pass budget must end before the lock is lost.

        The sweep starts a saved-card charge only while the pass budget has room for it, and
        never stops one once it is claimed, so the latest a charge can end is the budget plus
        the charge's worst case. That must stay under the lock's idle timeout less its margin.
        """
        budget = self.notifications.sweep_pass_budget_seconds
        worst = sweep_unit_hard_seconds(self.notifications, self.paymob, requests=CHARGE_REQUESTS)
        limit = SWEEP_LOCK_IDLE_TIMEOUT_SECONDS - SWEEP_HARD_LIMIT_MARGIN_SECONDS
        if budget + worst > limit:
            raise ValueError(
                f"a sweep pass budget of {budget} s plus the worst case of one saved-card charge "
                f"({worst:g} s from the Paymob timeouts) exceeds {limit} s, the sweep lock's "
                "idle timeout less its margin: lower the budget or the Paymob timeouts"
            )
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Precedence: env > .env > init (which we use for TOML) > file-secrets > defaults
        return (
            env_settings,  # highest: LEMELY_* env vars
            # .env file, minus F4-removed keys. Built from `dotenv_settings`'
            # own resolved `env_file`/`env_file_encoding` (rather than letting
            # `_RemovedKeysDotEnvSource` re-derive them from `settings_cls`
            # alone) so a caller that overrides either via
            # ``Settings(_env_file=..., _env_file_encoding=...)`` keeps
            # working through this source too.
            _RemovedKeysDotEnvSource(
                settings_cls,
                env_file=getattr(dotenv_settings, "env_file", None),
                env_file_encoding=getattr(dotenv_settings, "env_file_encoding", None),
            ),
            init_settings,  # TOML payload from load_settings(**toml_data)
            file_secret_settings,
        )


def anthropic_key_missing_tags(settings: Settings, models: Mapping[str, str]) -> list[str]:
    """Task tags in ``models`` that resolve to a ``claude-`` model while no Anthropic key is set.

    A ``claude-`` model with no key fails on the first call to it
    (``ExternalServiceError``, not retried), so every paper dies late. Callers
    that run at startup (``lemely doctor``, the web lifespan) use this to say so
    up front. Empty when a key is configured or no tag routes to Anthropic.

    ``mark_scheme`` is Claude-only but counts only once the fallback is switched on
    (``[gemini] mark_scheme_fallback_enabled``): while it is off the tag is never called, so a
    deployment that runs the rest of its tags on Gemini needs no Anthropic key for it.
    """
    if settings.anthropic_api_key is not None and settings.anthropic_api_key.get_secret_value():
        return []
    return [
        tag
        for tag, model in models.items()
        if model.startswith("claude-")
        and (tag != "mark_scheme" or settings.gemini.mark_scheme_fallback_enabled)
    ]


def llm_key_configured(settings: Settings, task_tag: str) -> bool:
    """Whether the API key of the provider ``task_tag``'s model needs is set.

    A ``claude-`` model needs the Anthropic key, any other the Gemini key. The web gates that
    switch a feature off without a key (scan-metadata detection, the self-review judge, quiz
    generation, ``/api/health``) read this, so a Claude-only deployment keeps them on.
    """
    if settings.gemini.model_for(task_tag).startswith("claude-"):
        key = settings.anthropic_api_key
    else:
        key = settings.gemini_api_key
    return key is not None and bool(key.get_secret_value())


def _discover_toml(cwd: Path) -> Path | None:
    cwd_toml = cwd / "lemely.toml"
    if cwd_toml.is_file():
        return cwd_toml
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    home_toml = Path(xdg) / "lemely" / "lemely.toml"
    if home_toml.is_file():
        return home_toml
    return None


# F4-removed keys, by the TOML section they used to live under. Every
# settings model in this file uses ``extra="forbid"``, so — without the carve
# out below — a stale ``lemely.toml``, environment variable, or ``.env`` line
# that still sets one of these would fail ``Settings(...)`` with a bare Pydantic
# ValidationError that does not say *why*, for every single caller of
# ``load_settings`` (the CLI, the web app, every test that loads real
# config), not just ``lemely doctor``. These keys are dropped silently before
# validating, from every one of the three sources: the TOML dict
# (:func:`_drop_removed_config_keys`), the environment
# (:func:`_pop_removed_env_vars`, used by ``load_settings``), and the
# ``.env`` file (:class:`_RemovedKeysDotEnvSource`, wired into every
# :class:`Settings` construction via ``settings_customise_sources``, not
# just ``load_settings``) — so a still-shipped config with one of them
# keeps working exactly as it did before F4 removed the feature, however it
# was supplied. ``lemely doctor`` is what surfaces the fact via
# :func:`find_removed_config_keys`, reading the raw TOML and the raw
# environment before either drop happens, so a developer actually learns
# their config is stale instead of the key silently doing nothing forever.
# All three supply paths (TOML, env var, ``.env``) get the same outcome
# deliberately: a user who moved a setting from ``lemely.toml`` into
# ``LEMELY_INTEGRITY__AI_DETECTION_ENABLED``
# after upgrading deserves the same warning as one who left it in the file,
# not a crash one way and a silent no-op the other.
_REMOVED_CONFIG_KEYS: dict[str, tuple[str, ...]] = {
    "gemini": ("integrity_model",),
    "integrity": ("ai_detection_enabled", "ai_detection_threshold"),
}


def _removed_env_var_name(section: str, key: str) -> str:
    """The ``LEMELY_<SECTION>__<KEY>`` env var name for a removed TOML key.

    Matches ``Settings.model_config``'s ``env_prefix="LEMELY_"`` and
    ``env_nested_delimiter="__"`` — the same nesting scheme every other
    section (e.g. ``LEMELY_GEMINI__CORRECTION_MODEL``) already uses.
    """
    return f"LEMELY_{section.upper()}__{key.upper()}"


def _removed_env_var_lookup() -> dict[str, tuple[str, str]]:
    """Map every removed key's uppercased env var name to its ``(section, key)``."""
    return {
        _removed_env_var_name(section, key): (section, key)
        for section, keys in _REMOVED_CONFIG_KEYS.items()
        for key in keys
    }


def _load_toml(toml_path: Path | None, cwd: Path | None) -> dict[str, Any] | None:
    cwd = cwd or Path.cwd()
    toml = toml_path if toml_path is not None else _discover_toml(cwd)
    if toml is None:
        return None
    try:
        import tomllib  # Python 3.11+
    except ModuleNotFoundError:  # pragma: no cover
        import tomli as tomllib  # type: ignore[no-redef]
    with toml.open("rb") as fh:
        return dict(tomllib.load(fh))


def _drop_removed_config_keys(toml_data: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``toml_data`` with every F4-removed key deleted.

    Only the affected sections are copied (shallow); everything else is
    shared with the input, which is fine because nothing here mutates it.
    """
    result = dict(toml_data)
    for section, keys in _REMOVED_CONFIG_KEYS.items():
        section_data = result.get(section)
        if isinstance(section_data, dict):
            section_copy = dict(section_data)
            for key in keys:
                section_copy.pop(key, None)
            result[section] = section_copy
    return result


def find_removed_config_keys(
    *, toml_path: Path | None = None, cwd: Path | None = None
) -> list[str]:
    """Return dotted ``section.key`` names for F4-removed keys set via TOML, env vars or ``.env``.

    Reads the TOML file, ``os.environ`` and the ``.env`` file directly,
    without constructing a :class:`Settings`. Returns an empty list when no
    removed key is set any of those ways. A key set in more than one place is
    reported once. The ``.env`` file, if any, is the one named by
    ``Settings.model_config["env_file"]`` (``None`` disables it, as the
    suite's own ``tests/conftest.py::_disable_dotenv_file`` fixture does — see
    :class:`_RemovedKeysDotEnvSource`, which follows the same setting) —
    resolved against the PROCESS working directory, exactly as pydantic
    resolves it for ``Settings`` itself, not against the ``cwd`` argument
    above (which only steers TOML discovery).
    """
    found: list[str] = []
    toml_data = _load_toml(toml_path, cwd)
    if toml_data is not None:
        for section, keys in _REMOVED_CONFIG_KEYS.items():
            section_data = toml_data.get(section)
            if not isinstance(section_data, dict):
                continue
            found.extend(f"{section}.{key}" for key in keys if key in section_data)

    matched_upper = {name.upper() for name in os.environ}

    env_file = Settings.model_config.get("env_file")
    if env_file is not None:
        # `env_file` is pydantic-settings' `DotenvType`: a single path, or a
        # sequence of them (later files may override earlier ones for
        # `Settings` itself, but for "was this key set anywhere" a plain
        # union of the files' keys is all this check needs). A bare `str` is
        # itself a `Sequence[str]`, so it must be checked before the
        # sequence branch or it would be iterated character by character.
        env_files = [env_file] if isinstance(env_file, str | os.PathLike) else env_file
        for raw_path in env_files:
            dotenv_path = Path(raw_path)
            if not dotenv_path.is_absolute():
                dotenv_path = Path.cwd() / dotenv_path
            if dotenv_path.is_file():
                matched_upper |= {name.upper() for name in dotenv_values(dotenv_path)}

    for env_name, (section, key) in _removed_env_var_lookup().items():
        dotted = f"{section}.{key}"
        if env_name in matched_upper and dotted not in found:
            found.append(dotted)
    return found


def _pop_removed_env_vars() -> dict[str, str]:
    """Remove every F4-removed key's env var from ``os.environ`` and return what was popped.

    Case-insensitive, matching pydantic-settings' own default env-var
    matching (``Settings`` does not set ``case_sensitive``, so it defaults to
    ``False``) — a lowercase or mixed-case spelling would otherwise still
    reach ``Settings(...)`` unfiltered. Callers must restore the returned
    mapping once the ``Settings(...)`` call this exists to protect is done;
    see :func:`load_settings`.

    This mutates the process-global ``os.environ``, which is a real, if
    narrow, latent hazard: two concurrent ``load_settings()`` calls racing on
    the same removed key could have the second see an already-empty
    ``os.environ`` (nothing left to pop, so it restores nothing) while a
    third thread constructing ``Settings()`` directly inside that window
    would miss the var entirely. Deliberately accepted rather than engineered
    around, because in practice this is startup-only: ``lemely.web.deps
    .get_settings`` — the sole production caller — is ``@lru_cache(maxsize=1)``,
    so ``load_settings()`` itself runs at most once per process; the CLI's
    call sites are single-threaded. The blast radius if the race were ever
    hit is also bounded to exactly the keys this mechanism exists to
    discard — nothing else can be affected.
    """
    lookup = _removed_env_var_lookup()
    popped: dict[str, str] = {}
    for name in list(os.environ):
        if name.upper() in lookup:
            popped[name] = os.environ.pop(name)
    return popped


def load_settings(*, toml_path: Path | None = None, cwd: Path | None = None) -> Settings:
    """Load Settings with precedence: env > .env > TOML > defaults.

    Args:
        toml_path: explicit TOML path (from --config). If None, discover.
        cwd: working directory for TOML discovery (defaults to Path.cwd()).
    """
    toml_data = _load_toml(toml_path, cwd)
    popped_env = _pop_removed_env_vars()
    try:
        if toml_data is None:
            return Settings()
        return Settings(**_drop_removed_config_keys(toml_data))
    finally:
        os.environ.update(popped_env)
