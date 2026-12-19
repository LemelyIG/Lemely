"""Golden-dataset accuracy measurement harness for the Lemely pipeline."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

import structlog
from pydantic import BaseModel, Field

from lemely.core.loose_schemas import MarkScheme, QuestionType
from lemely.eval.analyses import exclusion_funnel
from lemely.eval.manifest import RunManifest, Split
from lemely.eval.records import Arm, EvalRecord
from lemely.eval.test_touch import DEFAULT_LEDGER_PATH, authorize_test_split_join
from lemely.io.answer_extraction import EXTRACTION_MEDIA_RESOLUTION
from lemely.io.binding.orchestrate import SECOND_READ_TASK_TAG
from lemely.io.correction_ai import COHERENCE_TRIGGER_MARKER
from lemely.io.gemini import _MAX_OUTPUT_TOKENS
from lemely.runtime.config import BindingSettings, log_marking_flags, marking_options_from
from lemely.runtime.errors import CostCeilingError

log = structlog.get_logger()


class GoldenAnswer(BaseModel):
    """Ground truth for a single leaf question."""

    student_answer: str
    awarded_marks: int = Field(..., ge=0)
    notes: str | None = None


#: Golden-fixture directory-name suffixes denoting which DA6 variant a case
#: is (spec §3.3's ``fixture_variant``, BUILD/DECISIONS.md DA6).
#:
#: ``_whitespace`` was added for B5 (#88 item 6). It is a variant rather than a
#: new paper on purpose: DA6 counts distinct leaves by ``(paper_id,
#: question_id)``, so a variant sharing its sibling's ``paper_id`` gives the
#: whitespace metamorphic property something to fire on **without** adding a
#: distinct leaf to the accuracy denominator. See BUILD/DECISIONS.md DA14.
_FIXTURE_VARIANT_SUFFIXES = ("_correct", "_partial", "_wrong", "_whitespace")


def _split_fixture_variant(dir_name: str) -> tuple[str, str | None]:
    """Split a golden-case directory name into ``(paper_id, fixture_variant)``.

    Strips a trailing ``_correct``/``_partial``/``_wrong``/``_whitespace``
    suffix, if present, from *dir_name* — this is what makes sibling
    directories (e.g. ``0625_s20_qp_31_theory_correct/_partial/_wrong``)
    collapse to the same ``paper_id`` for distinct-leaf purposes (DA6), while
    ``fixture_variant`` keeps the specific variant for record-keeping.
    Directories without one of these suffixes (e.g. the MCQ-only fixture) are
    returned unchanged with ``fixture_variant=None``.
    """
    for suffix in _FIXTURE_VARIANT_SUFFIXES:
        if dir_name.endswith(suffix):
            return dir_name[: -len(suffix)], suffix[1:]
    return dir_name, None


#: Name of the render served by ``scan.pdf`` — the one every fixture has and
#: the one ``scan_path`` points at.
DEFAULT_RENDER = "default"


@dataclass
class GoldenCase:
    """One paper-worth of ground truth data.

    **Two orthogonal axes, and conflating them would corrupt every
    denominator** (#137):

    - ``fixture_variant`` — *same paper, different answers* (``_correct`` /
      ``_partial`` / ``_wrong`` / ``_whitespace``). Variants are separate
      directories and separate ``GoldenCase`` objects that share one
      ``paper_id``, per DA6/DA14.
    - ``renders`` — *same paper, same answers, different image*. A render is
      **not** a new case, a new leaf or a new row: it is another picture of
      the same thing. #59 needs to compare a machine-rendered fixture against
      a real handwritten render of the same paper, and before this the model
      could not express it — ``GoldenCase`` held exactly one scan slot.

    The rejected alternative is recorded because it is the tempting one:
    minting a second ``paper_id`` for the other render. DA6 keys a distinct
    leaf on ``(paper_id, question_id)``, so that would present the same leaves
    twice as if independent, inflating ``n`` and understating variance — the
    trap #134 declined for the whitespace fixture (DA14).
    """

    paper_id: str
    mark_scheme: MarkScheme
    ground_truth: dict[str, GoldenAnswer]  # question_id -> GoldenAnswer
    scan_path: Path | None = None  # present only when extraction test is possible
    fixture_variant: str | None = None  # "correct"|"partial"|"wrong"|"whitespace"|None
    #: True when this fixture is a deliberate excerpt — it declares a full
    #: paper's ``maximum_mark`` while carrying only a subset of leaves (spec
    #: §2.3(d); M0.8/#32). Sourced from an explicit ``case.json`` sidecar
    #: marker (see `load_golden_cases`), never derived from
    #: ``maximum_mark`` vs. leaf-sum, and never stored inside
    #: ``mark_scheme.json``'s ``MarkSchemeMetadata`` — that model is the
    #: production Gemini-parser schema and would silently drop an unknown key.
    is_excerpt: bool = False
    #: Every available render of this paper, keyed by render name. Contains
    #: :data:`DEFAULT_RENDER` whenever ``scan_path`` is set, so ``scan_path``
    #: and ``renders[DEFAULT_RENDER]`` never disagree; empty when the fixture
    #: has no scan at all. Populated from ``scan.<name>.pdf`` siblings by
    #: :func:`load_golden_cases`.
    renders: dict[str, Path] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Enforce the ``scan_path``/``renders`` invariant documented above.

        US-029 review SF-1: `_corpus_digest` folds ``renders``, but
        `measure_accuracy` sends ``scan_path`` to extraction — two
        independent dataclass fields with no prior enforcement that they
        agree. A case constructed with a real ``scan_path`` and an empty (or
        disagreeing) ``renders`` would silently exclude its own scan bytes
        from the digest: exactly the pre-US-029 defect, one field away.

        Raises rather than silently populating ``renders`` from
        ``scan_path``: this dataclass is constructed directly at ~20 sites
        across the test suite (not only via `load_golden_cases`), and an
        auto-populate would hide the same class of mistake it exists to
        catch. `load_golden_cases` already satisfies this invariant
        (`renders[DEFAULT_RENDER] = scan_path` iff the scan exists), so
        enforcing it here does not move any digest that loader produces.

        The comparison is exact ``Path`` **equality, not same-file
        identity** — deliberately. A differently-spelled path to the same
        file (symlink-resolved vs. not, a ``..`` detour, absolute vs.
        relative) is rejected on purpose: most cases carry nonexistent scan
        paths (e.g. arm-override tests), so no same-file check
        (``os.path.samefile``) is even available — it requires both paths
        to exist. Resolving one or both sides first (``Path.resolve()``)
        would make this invariant depend on filesystem state and add a
        syscall to every construction, for a case this codebase does not
        exercise. Two fields meant to denote the same file should also
        simply *read* identically. This costs nothing in practice:
        ``pathlib`` already normalises ``.``, repeated separators, and
        trailing slashes at parse time, so the common ``Path(str(p))``
        round-trip compares equal.
        """
        if self.scan_path is not None and self.renders.get(DEFAULT_RENDER) != self.scan_path:
            raise ValueError(
                "GoldenCase invariant violated: renders[DEFAULT_RENDER] must "
                f"equal scan_path when scan_path is set (scan_path={self.scan_path!r}, "
                f"renders.get(DEFAULT_RENDER)={self.renders.get(DEFAULT_RENDER)!r}) "
                "(compared by exact path spelling, not same-file identity — "
                "pass the same Path to both fields)"
            )

    @property
    def render_names(self) -> list[str]:
        """Available render names, ``DEFAULT_RENDER`` first when present."""
        others = sorted(n for n in self.renders if n != DEFAULT_RENDER)
        return ([DEFAULT_RENDER] if DEFAULT_RENDER in self.renders else []) + others

    def render(self, name: str = DEFAULT_RENDER) -> Path | None:
        """Path of render *name*, or ``None`` when this case has no such render.

        Returns ``None`` rather than raising so a caller iterating renders
        across a mixed corpus reads the same way as one reading ``scan_path``:
        absence is the normal case, not an error.
        """
        return self.renders.get(name)


class GoldenCaseLoadResult(list[GoldenCase]):
    """``load_golden_cases``'s return value (US-037).

    A ``list[GoldenCase]`` plus the case directories it had to drop.
    ``golden_case_load_error``/``golden_case_marker_load_error`` (below) had
    exactly one producer and zero consumers before this fix: a structlog
    warning on a stream a batch sweep's operator is not reading, changing
    neither the case count, nor any metric, nor the exit code. A corpus of
    40 papers where one fails to parse printed "Loaded 39 golden case(s)."
    and proceeded as though 39 were the whole corpus. This subclass is the
    consumer: it makes the drop an attribute a caller can act on.

    Subclassing ``list`` rather than returning a tuple or a dataclass is
    deliberate (spec: "do not force a breaking signature change on callers
    that do not need it if an additive one works") — every existing call
    site (``len(cases)``, ``for case in cases``, ``cases[0]``, list
    comprehensions, passing it straight into ``measure_accuracy``) keeps
    working completely unmodified; only a caller that wants the new signal
    reads ``.unparseable``.
    """

    def __init__(self, cases: list[GoldenCase], unparseable: list[Path]) -> None:
        super().__init__(cases)
        #: Case directories dropped because they could not be turned into a
        #: usable ``GoldenCase`` — a broken ``mark_scheme.json``/
        #: ``answers.json``, or a ``case.json`` excerpt marker that could not
        #: be trusted. Deliberately does NOT include a directory that is
        #: legitimately not a case at all (not a directory, or missing
        #: ``mark_scheme.json``/``answers.json``) — that distinction already
        #: exists at the point of decision in `load_golden_cases`: those
        #: skips log nothing, while a genuine parse failure logs
        #: `golden_case_load_error`/`golden_case_marker_load_error` naming
        #: the directory and the reason.
        self.unparseable: list[Path] = unparseable


def load_golden_cases(golden_dir: Path) -> GoldenCaseLoadResult:
    """Load all golden cases from direct subdirectories of *golden_dir*.

    Each subdirectory must contain:
      mark_scheme.json  — already-parsed JSON mark scheme
      answers.json      — ground truth per leaf question
      scan.pdf          — optional; enables extraction tests
      scan.<render>.pdf — optional; additional renders of the SAME paper (#137)

    A directory name's trailing ``_correct``/``_partial``/``_wrong``/
    ``_whitespace`` suffix (if any) is split off: it becomes
    ``fixture_variant`` and is stripped from ``paper_id``, so the DA6 variants
    of the same underlying paper share one ``paper_id`` (spec §3.3;
    BUILD/DECISIONS.md DA6, and DA14 for ``_whitespace``).

    An optional ``case.json`` sidecar (``{"is_excerpt": true}``) marks a
    fixture as a deliberate excerpt (spec §2.3(d); M0.8/#32). It is a plain
    JSON file read directly here, never merged into ``mark_scheme.json`` —
    that file round-trips through ``MarkScheme.model_validate_json``, whose
    ``MarkSchemeMetadata`` is the production Gemini-parser schema and would
    silently drop an unrecognised key. A missing sidecar (or a missing
    ``is_excerpt`` key within it) defaults to ``False``. A sidecar that
    EXISTS but cannot be trusted (invalid JSON, or a non-bool ``is_excerpt``)
    is a different case from a missing one: defaulting it to ``False`` would
    silently promote what may actually be an EXCERPT case into a FULL-PAPER
    case, so the case is rejected instead (US-037) — see ``.unparseable`` on
    the returned :class:`GoldenCaseLoadResult`.

    **Extra renders never add cases.** ``scan.<render>.pdf`` siblings are
    collected onto the one ``GoldenCase`` for that directory (see
    :attr:`GoldenCase.renders`); the number of cases returned depends only on
    the number of directories. This is load-bearing rather than incidental —
    every interval and power figure in this programme is computed on distinct
    leaves keyed ``(paper_id, question_id)`` (DA6), so a render that produced
    its own case would inflate ``n`` with a duplicate of a leaf that already
    exists.

    **A directory that fails to parse is not the same as a directory that is
    not a case** (US-037): a missing ``mark_scheme.json``/``answers.json`` is
    a normal, silent skip — plenty of ``golden_dir`` entries are not cases at
    all. A directory that HAS both files but fails to parse them, or whose
    ``case.json`` marker cannot be trusted, is reported in
    :attr:`GoldenCaseLoadResult.unparseable` rather than only logged, because
    a caller iterating a batch sweep never reads stdout/stderr closely enough
    to notice its denominator shrank by one.
    """
    cases: list[GoldenCase] = []
    unparseable: list[Path] = []
    for case_dir in sorted(golden_dir.iterdir()):
        if not case_dir.is_dir():
            continue
        ms_path = case_dir / "mark_scheme.json"
        ans_path = case_dir / "answers.json"
        if not ms_path.exists() or not ans_path.exists():
            continue

        try:
            mark_scheme = MarkScheme.model_validate_json(ms_path.read_text(encoding="utf-8"))
            raw: dict[str, object] = json.loads(ans_path.read_text(encoding="utf-8"))
            ground_truth = {qid: GoldenAnswer.model_validate(v) for qid, v in raw.items()}
        except Exception as exc:
            log.warning("golden_case_load_error", case_dir=str(case_dir), error=str(exc))
            unparseable.append(case_dir)
            continue
        scan_path = case_dir / "scan.pdf"
        # Renders are siblings of scan.pdf, named scan.<render>.pdf (#137).
        # Discovered rather than declared, so adding one is a file drop and
        # cannot silently change any existing case's identity.
        renders: dict[str, Path] = {}
        if scan_path.exists():
            renders[DEFAULT_RENDER] = scan_path
        for alt in sorted(case_dir.glob("scan.*.pdf")):
            render_name = alt.name[len("scan.") : -len(".pdf")]
            if render_name and render_name != DEFAULT_RENDER:
                renders[render_name] = alt
        paper_id, fixture_variant = _split_fixture_variant(case_dir.name)
        is_excerpt = False
        case_marker_path = case_dir / "case.json"
        if case_marker_path.exists():
            try:
                marker: dict[str, object] = json.loads(case_marker_path.read_text(encoding="utf-8"))
                raw_flag = marker.get("is_excerpt", False)
                if not isinstance(raw_flag, bool):
                    raise TypeError(
                        f"is_excerpt must be a JSON boolean, got {raw_flag!r} "
                        f"({type(raw_flag).__name__})"
                    )
                is_excerpt = raw_flag
            except Exception as exc:
                # US-037 (second instance): this used to log and fall through
                # with is_excerpt left at its False default — silently
                # promoting a case whose EXCERPT status could not actually be
                # read into a FULL-PAPER case. That changes what the
                # denominator MEANS, not just its size, so the case is
                # rejected instead of guessed at: it is reported via
                # `.unparseable` exactly like a broken mark_scheme/answers
                # pair, not appended to `cases`.
                log.warning("golden_case_marker_load_error", case_dir=str(case_dir), error=str(exc))
                unparseable.append(case_dir)
                continue
        cases.append(
            GoldenCase(
                paper_id=paper_id,
                mark_scheme=mark_scheme,
                ground_truth=ground_truth,
                scan_path=scan_path if scan_path.exists() else None,
                fixture_variant=fixture_variant,
                is_excerpt=is_excerpt,
                renders=renders,
            )
        )
    return GoldenCaseLoadResult(cases, unparseable)


# ---------------------------------------------------------------------------
# Per-question result and aggregate metric types
# ---------------------------------------------------------------------------


@dataclass
class QuestionResult:
    """Outcome for a single question in an accuracy measurement run."""

    question_id: str
    question_type: str  # "mcq" | "theory"
    predicted_marks: int
    truth_marks: int
    confidence_score: float
    needs_teacher_review: bool
    #: US-039 consumer fixes, Finding H: True iff a marker actually formed an
    #: opinion about this leaf. ``_build_blank_corrected`` and
    #: ``_build_missing_corrected`` short-circuit to
    #: ``confidence_score=0.0``/``needs_teacher_review=False`` for a leaf no
    #: engine ever looked at (``not marker_scored(marker_source)``) --
    #: a genuine blank scored 0 against a truth of 0 is a real correct
    #: prediction for ``mark_accuracy``, but it is not a confidence signal:
    #: it manufactures a "correct at 0.0 confidence" datum that pollutes the
    #: calibration curve (see ``_build_calibration``). Defaults to True so
    #: every pre-existing call site (tests included) keeps its old meaning;
    #: only the real marker_source-aware construction site sets it False.
    scored: bool = True
    extraction_confidence: float | None = None
    maximum_marks: int | None = None
    review_reason: str | None = None
    #: The leaf's ``CorrectedQuestion.marker_source`` ("missing"/"dropped" for a
    #: marking or extraction that failed outright, "blank" for a blank answer).
    #: ``None`` for a result built without one.
    marker_source: str | None = None

    @property
    def is_correct(self) -> bool:
        return self.predicted_marks == self.truth_marks

    @property
    def is_confident(self) -> bool:
        """True when the system did NOT flag this question for teacher review."""
        return not self.needs_teacher_review


@dataclass
class CalibrationBucket:
    """One confidence bucket in the calibration curve."""

    label: str
    lower: float  # inclusive lower bound (0.00 for the bottom bucket)
    predictions: int = 0
    correct: int = 0

    @property
    def actual_accuracy(self) -> float | None:
        return self.correct / self.predictions if self.predictions > 0 else None

    @property
    def stated_midpoint(self) -> float:
        _upper = {0.90: 1.00, 0.80: 0.90, 0.70: 0.80, 0.60: 0.70, 0.00: 0.60}
        return (self.lower + _upper.get(self.lower, self.lower + 0.10)) / 2

    @property
    def calibration_gap(self) -> float | None:
        """actual_accuracy - stated_midpoint; negative = overconfident."""
        if self.actual_accuracy is None:
            return None
        return self.actual_accuracy - self.stated_midpoint


@dataclass
class AccuracyMetrics:
    mark_accuracy: float
    mark_accuracy_theory: float
    id_match_rate: float | None  # None when no extraction runs were performed
    flag_precision_high: float
    flag_recall: float


@dataclass
class FunnelCounts:
    """Intermediate counts behind the exclusion funnel (spec §4 M0.5).

    Tracked per ground-truth leaf while ``measure_accuracy`` runs, in
    pipeline order: ``leaves`` (every ground-truth leaf visited) ->
    ``extracted`` (leaf's id was present in the extractor's/bypass's output)
    -> ``matched`` (``correct_paper`` produced a `CorrectedQuestion` for this
    leaf, independent of extraction) -> ``marked`` (both were true, i.e. a
    `QuestionResult`/scored `EvalRecord` was actually built this run). The
    fifth stage, ``scored``, is deliberately NOT stored here: it is the
    DA6a-aware count from :func:`lemely.eval.analyses.exclusion_funnel`,
    computed from the final ``eval_records`` list so it can never disagree
    with the denominator it exists to explain.
    """

    leaves: int = 0
    extracted: int = 0
    matched: int = 0
    marked: int = 0


@dataclass
class AccuracyResult:
    metrics: AccuracyMetrics
    calibration: list[CalibrationBucket]
    question_results: list[QuestionResult]
    prompt_versions: dict[str, str]  # {"extraction": "5", "correction": "4", "mark_scheme": "3"}
    manifest: RunManifest  # spec §3.3: the run this result's EvalRecords join to
    eval_records: list[EvalRecord]  # spec §3.3: the rows manifest.run_id joins to
    funnel: FunnelCounts  # spec §4 M0.5: leaves -> extracted -> matched -> marked (-> scored)
    reread_skipped_by_budget: int = 0
    """#263: re-reads the extractor skipped because ``GeminiSettings.
    reread_budget_seconds`` ran out, summed over every case that ran
    extraction (``ExtractedAnswers.reread_skipped_by_budget``). Non-zero
    means this run's marks are timing-dependent and not comparable with
    another run's; ``format_report`` warns and ``measure-accuracy
    --fail-on-skipped-rereads`` fails on it."""
    cost_usd_by_paper: dict[str, dict[str, float]] = field(default_factory=dict)
    """#201: Gemini spend attributed to each case, ``{key: {task_tag: usd}}``.
    The key is ``paper_id``, or ``paper_id/fixture_variant`` for a sibling
    variant (variants share a ``paper_id``; summing them would report a
    four-variant paper as four times its cost). A case that spent nothing
    (e.g. every call cached) is present with ``{}``. Only a real cost at
    ``--cache-mode bypass`` or ``refresh``: cached calls record no spend."""
    cost_usd_total: float = 0.0
    """#201: the sum of every value in ``cost_usd_by_paper``."""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _cost_case_key(case: GoldenCase) -> str:
    """Return the ``cost_usd_by_paper`` key for *case* (#201).

    ``paper_id``, or ``paper_id/fixture_variant`` for a sibling variant.
    """
    if case.fixture_variant is None:
        return case.paper_id
    return f"{case.paper_id}/{case.fixture_variant}"


def _cost_delta(
    before: dict[str, float], after: dict[str, float], *, case_key: str
) -> dict[str, float]:
    """#201: per-tag spend between two probe snapshots, positive entries only.

    The probe is a monotonically accumulating counter, so a negative delta
    means it was reset (or is not process-wide) mid-case. The attribution
    for that tag is meaningless, so it is clamped out of the result and
    logged rather than silently dropped. A reset can also clear a tag, which
    then appears in ``before`` only: it reads as ``0.0`` after, so it is
    logged the same way (#282).
    """
    delta: dict[str, float] = {}
    vanished = (tag for tag in before if tag not in after)
    for tag in [*after, *vanished]:
        total = after.get(tag, 0.0)
        spent = total - before.get(tag, 0.0)
        if spent < 0.0:
            log.warning(
                "cost_probe_went_backwards",
                case=case_key,
                task_tag=tag,
                before=before.get(tag, 0.0),
                after=total,
            )
        elif spent > 0.0:
            delta[tag] = spent
    return delta


def _cost_p95(sorted_totals: list[float]) -> float:
    """Nearest-rank 95th percentile of an ascending list; 0.0 when empty."""
    if not sorted_totals:
        return 0.0
    rank = -(-95 * len(sorted_totals) // 100)  # ceil(0.95 * n) in integers
    return sorted_totals[max(0, min(rank, len(sorted_totals)) - 1)]


def _make_calibration_buckets() -> list[CalibrationBucket]:
    """Return buckets in descending order of lower bound (highest confidence first)."""
    return [
        CalibrationBucket("0.90-1.00", 0.90),
        CalibrationBucket("0.80-0.90", 0.80),
        CalibrationBucket("0.70-0.80", 0.70),
        CalibrationBucket("0.60-0.70", 0.60),
        CalibrationBucket("< 0.60", 0.00),
    ]


def _assign_to_bucket(buckets: list[CalibrationBucket], score: float, correct: bool) -> None:
    """Assign *score* to the first bucket where score >= bucket.lower."""
    for bucket in buckets:
        if score >= bucket.lower:
            bucket.predictions += 1
            if correct:
                bucket.correct += 1
            return


def _compute_metrics(
    results: list[QuestionResult], id_match_rate: float | None = None
) -> AccuracyMetrics:
    """Aggregate per-question :class:`QuestionResult` rows into :class:`AccuracyMetrics`.

    Whole-branch review Minor D: unlike :func:`_build_calibration`, this
    does NOT check ``r.scored`` before folding a row into
    ``flag_precision_high``/``flag_recall``. Post-US-039, a genuine blank
    (``scored=False``) is confident (``needs_teacher_review=False``, no
    marker was ever consulted) and, since it earns 0 marks against a truth
    of 0, also "correct" -- a free correct-unflagged row that inflates
    ``flag_precision_high``. A US-042 false blank is wrong-and-unflagged,
    which instead lowers ``flag_recall``. This is deliberate: filtering
    ``scored`` here (as ``_build_calibration`` does) is NOT recommended --
    the metric is honest about what the deployed system actually released
    on the leaf, which is exactly what these two gate. But it means
    ``flag_precision_high``/``flag_recall`` moved population for the same
    reason calibration did when 877869c9 landed, and that was not disclosed
    at the time. Numbers from these two metrics measured before US-039's
    blank short-circuit are not comparable to numbers measured after it;
    do not diff them as though they were. The next baseline for both should
    be taken post-merge.
    """
    total = len(results)
    if total == 0:
        return AccuracyMetrics(0.0, 0.0, id_match_rate, 0.0, 1.0)

    theory = [r for r in results if r.question_type == "theory"]

    mark_accuracy = sum(1 for r in results if r.is_correct) / total
    mark_accuracy_theory = sum(1 for r in theory if r.is_correct) / len(theory) if theory else 0.0

    confident = [r for r in results if r.is_confident]
    flag_precision_high = (
        sum(1 for r in confident if r.is_correct) / len(confident) if confident else 0.0
    )

    wrong = [r for r in results if not r.is_correct]
    flag_recall = sum(1 for r in wrong if r.needs_teacher_review) / len(wrong) if wrong else 1.0

    return AccuracyMetrics(
        mark_accuracy=mark_accuracy,
        mark_accuracy_theory=mark_accuracy_theory,
        id_match_rate=id_match_rate,
        flag_precision_high=flag_precision_high,
        flag_recall=flag_recall,
    )


def _review_triggers(needs_teacher_review: bool, review_reason: str | None) -> list[str]:
    """Build one leaf's ``EvalRecord.triggers`` list (spec §9 review-trigger discipline).

    ``"needs_teacher_review"`` is the generic trigger any review reason sets.
    ``"coherence_mismatch"`` (M1.5, #40) is a second, distinct trigger emitted
    additionally whenever the review reason came from the coherence gate —
    every message :func:`lemely.io.correction_ai._check_coherence` returns
    contains :data:`lemely.io.correction_ai.COHERENCE_TRIGGER_MARKER`, which
    is how this detects it without a second parallel boolean threaded through
    ``CorrectedQuestion``/``QuestionResult``. Importing the shared constant
    (rather than re-typing the literal here) means a reworded coherence
    message cannot silently desync the two sides — see
    ``tests/test_accuracy_harness.py::CoherenceTriggerWiringTests`` for the
    end-to-end regression guard. This keeps the coherence gate's contribution
    to ``review_rate`` separable downstream — see
    :func:`lemely.eval.analyses.coherence_trigger_rate` — without arming or
    re-tuning the M0.9 ratchet (``review_rate_ratchet_armed`` stays False;
    this function does not touch ``lemely/runtime/config.py`` or
    ``BUILD/review-rate-baseline.json``).

    **Separable is not free.** ``"coherence_mismatch"`` is appended *alongside*
    the generic ``"needs_teacher_review"`` trigger, never instead of it, and
    :func:`lemely.eval.analyses.review_rate` counts a leaf as reviewed on any
    non-``random_audit`` trigger. Because ``_check_coherence`` is a fourth
    OR-branch of ``needs_teacher_review`` in
    :func:`lemely.io.correction_ai._build_ai_corrected`, the coherence gate
    creates review flags that would not otherwise exist and so **raises**
    ``review_rate_signal`` and ``review_rate_total`` by an amount that has
    NOT been measured on any corpus (#40 acceptance bullet 4 — see
    BUILD/BLOCKERS.md and BUILD/DECISIONS.md DA10). Do not read the
    separate-reporting design as evidence the trigger is review-budget
    neutral; it is not.
    """
    if not needs_teacher_review:
        return []
    triggers = ["needs_teacher_review"]
    if review_reason and COHERENCE_TRIGGER_MARKER in review_reason:
        triggers.append("coherence_mismatch")
    return triggers


def question_result_to_eval_record(
    result: QuestionResult,
    *,
    run_id: str,
    paper_id: str,
    arm: Arm,
    fixture_variant: str | None = None,
) -> EvalRecord:
    """Adapt one legacy :class:`QuestionResult` into an :class:`EvalRecord` (M0.1, spec §3.3).

    ``arm`` follows the terminology table (spec §1): ``"extract+mark"`` when
    real vision extraction ran (``GoldenCase.scan_path`` set), ``"oracle+mark"``
    when ground-truth answer text was injected directly (the harness's
    correction-only bypass).

    ``parse_path`` is a known gap: spec §1 defines it as the *mark scheme's*
    parsing path (``det`` = deterministic pdfplumber parser, ``gemini`` = AI
    fallback), a per-paper property `load_golden_cases` does not observe (it
    deserializes an already-parsed `mark_scheme.json` directly). Lacking that
    signal, this adapter reuses the same two-value type for the closest
    per-question signal the harness *does* have — ``result.question_type``,
    i.e. which marker handled this question (``"mcq"`` → deterministic →
    ``"det"``; ``"theory"`` → Gemini → ``"gemini"``) — so `mark_accuracy_theory`
    is derivable from `list[EvalRecord]` alone. This is documented here rather
    than invented silently; wiring the real per-paper parse path through
    `GoldenCase` is out of scope for M0.1 (candidate for M0.2/M0.8).

    ``id_match`` is ``"exact"`` here because `measure_accuracy` (spec §4
    M0.5, #29) only calls this adapter for a leaf it has already confirmed
    the extractor DID return an answer for — the "unmatched" (extractor
    never returned this id) and "excluded" (`correct_paper` produced no
    `CorrectedQuestion` for this leaf at all) cases are built directly as
    `EvalRecord`s by `measure_accuracy` itself, bypassing this adapter
    entirely, since a `QuestionResult` has no "excluded"/"unmatched" concept
    to hold them.

    **That claim only became true with #37 (M1.2).** Until the positional
    fallback was deleted from `normalize_extracted_answers`, "the extractor
    returned an answer for this id" was manufactured rather than observed: any
    unmatched answer was handed a leftover manifest id, so it arrived here
    looking matched and was stamped ``"exact"``. The confirmation is now real.

    **``"fuzzy"`` is still never emitted, and that is a known gap, not an
    accident.** `normalize_extracted_answers` matches on canonical form, so
    "1 b" → "1(b)" is a *fuzzy* match that this adapter records as ``"exact"``.
    Telling the two apart needs raw-vs-canonical provenance carried out of
    extraction, which changes `extract_answers`' contract and its three web
    call sites — deliberately out of scope here and flagged on #37 rather than
    silently rounded to "exact" as if the distinction had been made.

    `extraction_conf` is read from `result.extraction_confidence`
    (spec §4 M1.1): extraction-side confidence, threaded from
    `ExtractedAnswer.confidence` through `CorrectedQuestion.extraction_confidence`.
    US-031 review SHOULD-FIX C: `None` here has TWO distinct causes, not
    one -- either the model genuinely returned no answer for this question,
    or it returned one that extraction discarded as malformed before it
    could reach `ExtractedAnswers.answers` (see
    `lemely.io.answer_extraction`'s per-answer salvage-or-drop step and
    `ExtractedAnswers.dropped_question_ids`). The two are NOT separable from
    `extraction_conf` alone; `result.review_reason` (threaded from
    `CorrectedQuestion.review_reason`, set by
    `lemely.io.correction_ai._build_dropped_corrected` to a fixed,
    distinguishing string for the dropped case) is the signal that tells
    them apart, when that distinction matters to a caller of this adapter.
    `QuestionResult` carries no dedicated boolean for this today -- reading
    `review_reason` is the only way to recover it.
    `maximum_marks` (spec §4 M1.1) is read from `result.maximum_marks` --
    the question's tariff, threaded from `CorrectedQuestion.maximum_marks`,
    used by `paper_grade_confidence` to weight by marks available rather
    than marks earned.
    """
    if result.predicted_marks == result.truth_marks:
        outcome: Literal["correct", "over", "under"] = "correct"
    elif result.predicted_marks > result.truth_marks:
        outcome = "over"
    else:
        outcome = "under"

    parse_path: Literal["det", "gemini"] = "det" if result.question_type == "mcq" else "gemini"

    return EvalRecord(
        run_id=run_id,
        arm=arm,
        paper_id=paper_id,
        fixture_variant=fixture_variant,
        question_id=result.question_id,
        mark_point_id=None,
        parse_path=parse_path,
        predicted_marks=result.predicted_marks,
        truth_marks=result.truth_marks,
        outcome=outcome,
        extraction_conf=result.extraction_confidence,
        marker_conf=result.confidence_score,
        id_match="exact",
        triggers=_review_triggers(result.needs_teacher_review, result.review_reason),
        maximum_marks=result.maximum_marks,
    )


def _parse_path_for_leaf(case: GoldenCase, question_id: str) -> Literal["det", "gemini"]:
    """Best-effort ``parse_path`` for an ``excluded`` leaf (spec §4 M0.5, #29).

    ``correct_paper`` produced no `CorrectedQuestion` for this ground-truth
    leaf, so there is no ``marker_source`` to read (contrast
    :func:`question_result_to_eval_record`'s mapping). Falls back to the mark
    scheme's own declared `QuestionType` for *question_id* when the id
    resolves to a real entry there (mirrors the marker_source mapping: MCQ ->
    ``"det"``, everything else -> ``"gemini"``); when *question_id* has no
    matching entry in the mark scheme at all — a stray ground-truth key with
    nothing to look up, the only case reachable in today's fixtures per the
    accepted #29 risk note — defaults to ``"gemini"``, documented here rather
    than left unexplained.
    """
    for q in case.mark_scheme.all_questions_flat():
        if q.id == question_id:
            return "det" if q.type == QuestionType.MCQ else "gemini"
    return "gemini"


def _metrics_from_eval_records(
    records: list[EvalRecord], id_match_rate: float | None = None
) -> AccuracyMetrics:
    """Derive :class:`AccuracyMetrics` from ``list[EvalRecord]`` (spec §4 M0.1).

    Mirrors :func:`_compute_metrics` exactly, reading the same information
    back out of the record fields instead of the legacy `QuestionResult`
    attributes — `outcome == "correct"` for `is_correct`, `triggers` non-empty
    for `needs_teacher_review`, `parse_path == "gemini"` for the theory-only
    subset (see :func:`question_result_to_eval_record`'s docstring for why).

    ``excluded`` rows (never attempted — no scan region, or a ground-truth id
    that isn't a leaf in the mark scheme) are dropped from the denominator,
    mirroring :func:`lemely.eval.analyses._scored`: they carry no marking
    evidence and must not be scored as wrong.

    Whole-branch review Minor D: a genuinely-blank leaf (``QuestionResult.scored
    is False``, ``question_result_to_eval_record`` does not read that field)
    is NOT an ``excluded`` row here -- it has an ``outcome`` and empty
    ``triggers`` like any other row -- so it is NOT dropped from
    ``flag_precision_high``/``flag_recall``'s population the way it is
    dropped from the calibration curve (see :func:`_build_calibration`).
    Post-US-039 this is a free correct-unflagged row for ``flag_precision_high``
    and, for a US-042 false blank, a free wrong-unflagged row that lowers
    ``flag_recall``. Filtering it out is deliberately NOT done: these two
    metrics gate what the deployed system actually released on the leaf,
    which a scored/unscored split would obscure. But the population moved
    for the same reason the calibration curve's did when 877869c9 disclosed
    that break -- this was not disclosed at the time. Numbers from these two
    metrics measured before US-039's blank short-circuit are not comparable
    to numbers measured after it; do not diff them as though they were. The
    next baseline for both should be taken post-merge.
    """
    qlevel = [r for r in records if r.mark_point_id is None and r.outcome != "excluded"]
    total = len(qlevel)
    if total == 0:
        return AccuracyMetrics(0.0, 0.0, id_match_rate, 0.0, 1.0)

    def _is_correct(r: EvalRecord) -> bool:
        return r.outcome == "correct"

    def _needs_review(r: EvalRecord) -> bool:
        return bool(r.triggers)

    theory = [r for r in qlevel if r.parse_path == "gemini"]

    mark_accuracy = sum(1 for r in qlevel if _is_correct(r)) / total
    mark_accuracy_theory = sum(1 for r in theory if _is_correct(r)) / len(theory) if theory else 0.0

    confident = [r for r in qlevel if not _needs_review(r)]
    flag_precision_high = (
        sum(1 for r in confident if _is_correct(r)) / len(confident) if confident else 0.0
    )

    wrong = [r for r in qlevel if not _is_correct(r)]
    flag_recall = sum(1 for r in wrong if _needs_review(r)) / len(wrong) if wrong else 1.0

    return AccuracyMetrics(
        mark_accuracy=mark_accuracy,
        mark_accuracy_theory=mark_accuracy_theory,
        id_match_rate=id_match_rate,
        flag_precision_high=flag_precision_high,
        flag_recall=flag_recall,
    )


def _build_calibration(results: list[QuestionResult]) -> list[CalibrationBucket]:
    """Build calibration buckets from every SCORED question result, MCQ and theory alike.

    D19 (spec §2.1): previously filtered to ``question_type == "theory"``
    only, silently excluding every MCQ result from the calibration curve.
    MCQ confidence is a real (deterministic, band-derived) signal too, so it
    belongs in the same curve. This does not touch `mark_accuracy_theory`'s
    own theory-only selection in `_compute_metrics` — D19 is specifically
    about the calibration curve.

    US-039 consumer fixes, Finding H: ``r.scored is False`` means no marker
    ever formed an opinion about this leaf (a genuine blank, or a leaf
    ``correct_paper`` skipped marking entirely) — its
    ``confidence_score=0.0`` is not a confidence judgement, it is the
    absence of one. Including it would add a "correct prediction at zero
    confidence" datum to the lowest bucket for every such leaf, flattening
    the calibration curve by an amount proportional to the corpus's blank
    rate. Excluding it here — and ONLY here, `mark_accuracy` still wants the
    row since a blank scored 0 against a truth of 0 is a genuinely correct
    prediction for that metric — invalidates every calibration baseline
    measured before this fix; that is accepted, not incidental. See the
    commit message and CHANGELOG.
    """
    buckets = _make_calibration_buckets()
    for r in results:
        if not r.scored:
            continue
        _assign_to_bucket(buckets, r.confidence_score, r.is_correct)
    return buckets


# ---------------------------------------------------------------------------
# Public measurement runner
# ---------------------------------------------------------------------------


def _current_git_sha() -> str:
    """Short git SHA of the working tree's HEAD, or ``"unknown"`` outside a repo."""
    import subprocess

    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def _corpus_digest(cases: list[GoldenCase]) -> str:
    """Digest of the exact golden corpus fed into this run.

    Folds in, per case (sorted by ``(paper_id, fixture_variant)`` for
    deterministic ordering):

    - ``paper_id`` and ``fixture_variant``
    - the mark scheme *content* (``mark_scheme.model_dump_json()``) — a
      superset of the mark-scheme JSON actually sent to the model (the
      per-question payload built at
      ``lemely/io/prompts/correction_ai.py``'s ``question.model_dump_json``
      is a further subset of this), so folding the whole model is the safe
      direction: it can only over-detect a change, never miss one. Two
      runs against different mark schemes must not produce the same digest
      (US-029; previously it did not, so two sweeps against different mark
      schemes could produce the same digest and look like a like-for-like
      A/B when they were not)
    - each ground-truth leaf's ``awarded_marks`` and ``student_answer``,
      sorted by question id
    - every declared render's *name*, and its scan *bytes* when the file
      exists on disk (streamed in chunks, sorted by render name) — bytes
      are the other input actually sent to the model, so a re-rendered scan
      must also move the digest. Folding the name before checking existence
      means a render that is declared but missing on disk still moves the
      digest relative to one that was never declared — the two are not the
      same corpus. A render whose file does not exist on disk (e.g. a case
      built directly in a test, without a real fixture) contributes no
      *bytes*, since such a case never had scan bytes to send in the first
      place.

    Deliberately excluded: paths and mtimes. An absolute path would make the
    digest machine-dependent, and ``mtime`` is not a change detector in this
    repo (pre-commit restores it on every run).

    Two runs over an unchanged corpus reproduce the same digest; a corpus
    change (a fixture's mark scheme, ground truth, or scan bytes
    added/edited/removed) changes it. Two known, deliberate
    over-approximations — both safe (they can only cause an unrelated digest
    move, never a missed one):

    - Adding a field to :class:`~lemely.core.loose_schemas.MarkScheme` (or
      ``MarkSchemeMetadata``) changes ``model_dump_json()`` for *every*
      case, moving every corpus's digest even though no fixture changed.
    - ``MarkSchemeMetadata.assessment_objectives_weighting``'s dict *key
      order* moves the digest for a semantically identical mark scheme,
      because ``model_dump_json()`` serialises dicts in their own key
      order, not sorted.

    Two things that do *not* move it, which is what makes the digest track
    *parsed* content rather than file text: the mark scheme JSON's top-level
    key order (Pydantic serialises fields in model-definition order), and
    unknown extra keys in the source JSON (``model_config`` defaults
    ``extra`` to ignore, so an unrecognised key is dropped before it ever
    reaches ``model_dump_json()``).
    """
    h = hashlib.sha256()
    for case in sorted(cases, key=lambda c: (c.paper_id, c.fixture_variant or "")):
        h.update(case.paper_id.encode())
        h.update(b"|")
        h.update((case.fixture_variant or "").encode())
        h.update(b"|")
        h.update(case.mark_scheme.model_dump_json().encode())
        for qid in sorted(case.ground_truth):
            gt = case.ground_truth[qid]
            h.update(f"|{qid}:{gt.awarded_marks}:{gt.student_answer}".encode())
        for render_name in sorted(case.renders):
            render_path = case.renders[render_name]
            # SF-2: fold the render's NAME before checking existence, so a
            # declared-but-missing render is distinguishable from one that
            # was never declared at all. Folding only after the check made
            # {default: real, handwritten: missing} and {default: real,
            # photo: missing} and {default: real} collide on one digest —
            # three different corpora reading as identical.
            h.update(f"|render:{render_name}:".encode())
            if not render_path.exists():
                continue
            with render_path.open("rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
    return h.hexdigest()[:16]


def _binding_settings(settings: object) -> BindingSettings | None:
    """The binding settings that change what extraction does, or ``None``.

    ``None`` for an untyped or absent settings object (unit tests), and for the
    legacy binder with the gate off, which is extraction as it was before the label
    binder existed: nothing then distinguishes the run from one made before, and
    ``_build_run_manifest`` gives it the fingerprint such a run had then.
    """
    binding = getattr(settings, "binding", None)
    if not isinstance(binding, BindingSettings):
        return None
    if binding.binder == "legacy" and binding.gate == "off":
        return None
    return binding


def _prompt_versions(settings: object) -> dict[str, str]:
    """The prompt versions a run on ``settings`` is made with.

    ``"extraction"`` is the legacy extraction prompt. With the label binder the
    script is read with the label-binding prompt, recorded as ``"label_binding"``,
    so that two runs that differ only in that prompt are not archived as the same.
    """
    from lemely.io.prompts.answer_extraction import VERSION as EXT_VERSION
    from lemely.io.prompts.correction_ai import VERSION as COR_VERSION
    from lemely.io.prompts.label_binding import VERSION as LABEL_VERSION
    from lemely.io.prompts.mark_scheme_parsing import VERSION as MS_VERSION

    versions = {
        "extraction": EXT_VERSION,
        "correction": COR_VERSION,
        "mark_scheme": MS_VERSION,
    }
    binding = _binding_settings(settings)
    if binding is not None and binding.binder == "label":
        versions["label_binding"] = LABEL_VERSION
    return versions


def _build_run_manifest(
    run_id: str,
    cases: list[GoldenCase],
    settings: object,
    prompt_versions: dict[str, str],
    gemini_client: object = None,
    split: Split = "dev",
    arm: Arm | None = None,
    n_unparseable: int = 0,
) -> RunManifest:
    """Construct the :class:`RunManifest` this run's `EvalRecord`s join to (spec §3.3).

    Every field is sourced honestly from what the harness actually knows:
    ``models_by_task``/``params_fingerprint`` come from ``settings.gemini``
    when a real :class:`~lemely.runtime.config.Settings` is supplied (empty
    dict / digest-of-nothing when it is not, e.g. in unit tests that pass
    ``settings=None``); ``cache_mode`` is read off *gemini_client*'s own
    ``default_cache_mode`` attribute — the client instance is the single
    source of truth for its cache behaviour (falls back to ``"read_write"``
    when no client, e.g. the correction-only bypass tests, was supplied);
    ``split`` is whatever the caller authorised — defaulting to ``"dev"``
    because the golden corpus *is* the golden dev split per spec §5's M1
    acceptance ("The population is the golden dev split") when no override is
    requested. ``corpus_digest`` is a real hash of the loaded corpus, not an
    invented value.

    This function does **not** gate the split itself. It is private and runs
    in ``measure_accuracy``'s final ``return``, long after the corpus has been
    read and the budget spent, so a gate here would refuse too late to prevent
    the very access it guards (spec §4 M0.7a). ``measure_accuracy`` authorises
    up front instead, and this function trusts the already-authorised value —
    which also keeps the ledger at exactly one entry per run rather than two.

    ``n_cases`` (US-037) is always ``len(cases)`` -- the count of cases this
    run actually measured, recorded honestly regardless of whether the
    corpus that produced ``cases`` was complete. It is the complement to
    ``corpus_digest``: the digest is a real hash of the loaded corpus, but it
    hashes the SAME already-shrunken corpus, so two sweeps over 40 and 39
    papers are not distinguishable from ``corpus_digest`` alone.
    ``n_unparseable`` is threaded through from the caller (``measure_accuracy``
    does not itself call ``load_golden_cases``, so it cannot discover this on
    its own) and defaults to ``0`` -- "no caller told me otherwise", not "the
    corpus was verified clean".
    """
    gemini = getattr(settings, "gemini", None)
    if gemini is not None:
        models_by_task = {
            "mark_scheme": gemini.model_for("mark_scheme"),
            "extraction": gemini.model_for("extraction"),
            "correction": gemini.model_for("correction"),
            # F1 review MUST-FIX 1: correction_borderline and escalation are
            # independently resolvable tags (config.py model_for()) — a run
            # can differ on escalation without differing on "correction"
            # itself (e.g. escalation_model == correction_model but a
            # different thinking_level_for["escalation"]). Both must be
            # named here for the same reason "correction" is: two runs that
            # actually issued different calls must not archive the same
            # fingerprint.
            "correction_borderline": gemini.model_for("correction_borderline"),
            "escalation": gemini.model_for("escalation"),
            # US-028: scan_metadata_model is a resolvable tag of the pipeline
            # config this run is an instance of, recorded for the same
            # reason "mark_scheme" is above — not because this harness path
            # issues a scan-metadata call itself (it doesn't: scan_metadata
            # is only ever resolved on the ingestion path, lemely/io/
            # scan_metadata.py, same as mark_scheme's golden schemas are
            # loaded pre-parsed off disk rather than generated by a call
            # made here). Recording the whole resolved pipeline config,
            # including tags this run's own calls never touch, is the
            # existing "mark_scheme" bar and this is consistent with it.
            "scan_metadata": gemini.model_for("scan_metadata"),
        }
        # The models MUST be in the hash. Without them two runs on different
        # models record the same params_fingerprint, and M0.3's A/B reads that
        # as "same parameters" — a false zero delta produced by the instrument
        # rather than by the models (spec §3.3 names all seven components).
        # ``_MAX_OUTPUT_TOKENS`` is included for the same reason
        # ``GeminiClient._params_fingerprint`` includes it: it can change the
        # output. ``arm`` (#28/M0.4) is included for the same reason again:
        # it is a run-level knob that changes what a case actually runs
        # (real vision extraction vs. the ground-truth bypass), so two arms
        # of the same ablation sweep — identical models, temperature, etc. —
        # must NOT hash to the same params_fingerprint, or the pair of
        # archived runs the sweep exists to produce becomes indistinguishable
        # evidence the moment a cross-run comparator reads them. The per-call
        # response-schema hash is deliberately absent — this manifest is
        # run-level and a run issues calls under several schemas, so there is
        # no single schema to name here. That is a narrower claim than the
        # per-call fingerprint, not a weaker version of it. The ``arm``
        # suffix is appended only when an override is actually in effect
        # (``arm is not None``) so a run with no override keeps hashing
        # exactly as it did before this knob existed — "no override" is not
        # itself a fourth, distinguishable value.
        #
        # F1 review MUST-FIX 1 (2026-09-17): ``thinking_level_for`` is folded
        # in too — after the Gemini 3.x migration it is the dominant knob on
        # the correction/escalation models (2.5's ``thinking_budget_for`` is
        # kept for the mark_scheme tag and 2.5-and-earlier models). Without
        # this, two sweeps differing only in
        # ``thinking_level_for["correction"]`` archived the same
        # params_fingerprint despite issuing genuinely different API calls —
        # exactly the failure this hash exists to prevent.
        # The second read of the label binder is the only call that reads the
        # `binding_second_read` thinking level, so the level is hashed only for a
        # run that can make that call. The default table gained the entry with the
        # binder; hashing it for every run would move the fingerprint of runs that
        # never make the call (the legacy binder, the label binder reading once),
        # and a legacy, ungated run would no longer hash as it did before the binder
        # existed.
        binding = _binding_settings(settings)
        reads_twice = binding is not None and binding.binder == "label" and binding.second_read
        thinking_levels = {
            tag: level
            for tag, level in gemini.thinking_level_for.items()
            if reads_twice or tag != SECOND_READ_TASK_TAG
        }
        fingerprint_raw = (
            f"{sorted(models_by_task.items())}"
            f"|{gemini.temperature}|{gemini.top_p}|{gemini.seed}"
            # US-028: temperature_for/top_p_for/seed_for are live only for a
            # 2.5-and-earlier tag — GeminiClient._resolved_gen_params (F1)
            # returns temperature=top_p=seed=None unconditionally for any 3.x
            # model and never reads these dicts at all (gemini.py), so on
            # today's config only "mark_scheme" (still 2.5-flash, D20) can
            # actually differ by them; correction/correction_borderline/
            # escalation/extraction/scan_metadata are all 3.x and inert here.
            # A sweep may still repoint any tag at a 2.5 model, so the dicts
            # are hashed unconditionally rather than only for tags currently
            # on 2.5 — a deliberate over-approximation, not a precise
            # per-call claim: it can move this fingerprint for a change that
            # is inert on an all-3.x run (errs toward "different", the safe
            # direction for two runs to be told apart), but it will never
            # miss the case where the dicts genuinely do change a 2.5-tag
            # call.
            f"|{sorted(gemini.temperature_for.items())}"
            f"|{sorted(gemini.top_p_for.items())}"
            f"|{sorted(gemini.seed_for.items())}"
            f"|{sorted(gemini.thinking_budget_for.items())}"
            f"|{sorted(thinking_levels.items())}"
            f"|{_MAX_OUTPUT_TOKENS}"
            # US-028: escalation_confidence_threshold decides WHICH calls a
            # run issues (whether a low-confidence mark escalates to the
            # stronger escalation_model at all), not just what a given call
            # looks like — a legitimate knob for a measurement sweep to vary
            # (spec §3.3's "changes what the run does" bar), so two sweeps
            # differing only here must not collide either.
            f"|{gemini.escalation_confidence_threshold}"
            # I1: media_resolution is a per-call knob on the extraction task
            # (GeminiClient._params_fingerprint takes it directly, not via a
            # settings.gemini field), and nothing set it before this story.
            # Folding the constant in here means a run made after I1 landed
            # (every extraction call now carries media_resolution) never
            # archives the same params_fingerprint as a pre-I1 run that set
            # none at all — the exact false-zero-delta failure every other
            # line in this hash already guards against.
            f"|extraction_media_resolution={EXTRACTION_MEDIA_RESOLUTION}"
        )
        # Spec 2026-09-26: the marking flags decide which calls a run issues
        # (the verdicts path, ECF re-marks), so two sweeps differing only in
        # them must not share a fingerprint. Each segment is appended only
        # when its flag is ON, so a flags-off run hashes exactly as it did
        # before the flags were read here and every existing baseline stays
        # comparable.
        marking = marking_options_from(settings)
        if marking.equivalence_gate:
            fingerprint_raw += "|equivalence_gate=True"
        if marking.ecf_substitution:
            fingerprint_raw += "|ecf_substitution=True"
        if marking.reread_substitution:
            fingerprint_raw += "|reread_substitution=True"
        # How answers are bound to questions decides which extraction calls a run
        # issues and on which model (lemely.io.binding.orchestrate): the label
        # binder's one or two reads on `read_model`, or the legacy call and, when
        # gated, its retry on `retry_model`. Two runs that differ in any of it must
        # not share a fingerprint. The segment is left out for the legacy binder
        # with the gate off, which is extraction exactly as it was before the
        # binder existed, so such a run hashes as a run made then and those
        # baselines stay comparable. A run on today's defaults does not, and should
        # not. All five settings are hashed whenever any of them is, though
        # `retry_model` is inert under the label binder and `read_model` and
        # `second_read` under the legacy one: an over-approximation in the safe
        # direction, as for the per-task dicts above. The second read's thinking
        # level is an entry of `thinking_level_for`, hashed above when the run can
        # make that read and left out when it cannot. Pinned on a real `Settings`
        # by tests/test_accuracy_harness.py, against the value the default run had
        # on the commit before the binder.
        if binding is not None:
            fingerprint_raw += (
                f"|binder={binding.binder}|gate={binding.gate}"
                f"|read_model={binding.read_model}|second_read={binding.second_read}"
                f"|retry_model={binding.retry_model}"
            )
        if arm is not None:
            fingerprint_raw += f"|arm={arm}"
    else:
        models_by_task = {}
        fingerprint_raw = "" if arm is None else f"|arm={arm}"

    return RunManifest(
        run_id=run_id,
        git_sha=_current_git_sha(),
        timestamp=datetime.now(UTC),
        prompt_versions=prompt_versions,
        params_fingerprint=hashlib.sha256(fingerprint_raw.encode()).hexdigest()[:12],
        models_by_task=models_by_task,
        cache_mode=getattr(gemini_client, "default_cache_mode", "read_write"),
        split=split,
        corpus_digest=_corpus_digest(cases),
        arm=arm,
        n_cases=len(cases),
        n_unparseable=n_unparseable,
    )


def _ceiling_aborted_sweep(
    exc: CostCeilingError,
    paper_id: str,
    stage: Literal["extraction", "marking"],
    position: int,
    cases: list[GoldenCase],
) -> CostCeilingError:
    """Re-label a ceiling breach as the sweep abort it is (US-030).

    A :class:`~lemely.runtime.errors.CostCeilingError` reaching the per-case
    body means the run blew its budget partway through. ``measure_accuracy``
    must not return an :class:`AccuracyResult` for it: no ``RunManifest`` is
    built, so nothing downstream (``save_result``, ``format_report``, the
    review-rate gate) can archive a partial run as a completed measurement.

    The breach carries no position of its own, so this folds in the paper and
    the stage it stopped at — a partial run's reach is evidence about how much
    of the corpus was actually paid for, and "aborted after 3 of 40 cases" is
    the difference between a usable partial and a run to discard. The relabelled
    exception is returned rather than raised so the caller can chain it with
    ``raise ... from exc``, keeping the original breach as ``__cause__``.
    """
    return CostCeilingError(
        f"{exc} Sweep ABORTED during {stage} of paper {paper_id} "
        f"(case {position} of {len(cases)}); no accuracy report and no RunManifest "
        f"were archived for this partial run."
    )


def measure_accuracy(
    cases: list[GoldenCase],
    gemini_client: object,  # GeminiClient | None
    settings: object,  # Settings
    *,
    run_id: str | None = None,
    split: Split = "dev",
    test_split_token: str | None = None,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
    arm: Literal["extract+mark", "oracle+mark"] | None = None,
    n_unparseable: int = 0,
    cost_probe: Callable[[], dict[str, float]] | None = None,
) -> AccuracyResult:
    """Run correction over all golden cases; compute metrics.

    ``cost_probe`` (#201): returns the process-wide accumulated Gemini USD
    spend by task tag; the delta across each case is attributed to it in
    ``AccuracyResult.cost_usd_by_paper``. ``None`` reads
    ``lemely.io.gemini.process_token_totals_by_task``; tests inject a fake.

    ``n_unparseable`` (US-037): the count of golden-case directories the
    caller's `load_golden_cases` call could not parse and dropped before
    building *cases* — this function does not call `load_golden_cases`
    itself, so it has no way to discover this on its own. Recorded onto
    `RunManifest.n_unparseable` (alongside `RunManifest.n_cases`) purely so
    the run's own archived record states honestly whether it measured a
    complete corpus, regardless of what a caller upstream chose to do about
    an incomplete one. Defaults to ``0`` for the many existing call sites
    (this file's own tests included) that construct *cases* directly and
    have no unparseable count to report.

    Cases with ``scan_path`` set run the real end-to-end pipeline: Gemini vision
    extraction (:func:`lemely.web.services.grading.extract_answers`) followed by
    correction — this is the only path that exercises answer transcription and
    feeds ``id_match_rate``. Cases without ``scan_path`` keep the correction-only
    bypass: ground-truth answer text is wrapped in a synthetic, full-confidence
    ``ExtractedAnswers`` and fed straight into correction, useful for testing
    marking logic without needing a rendered scan.

    ``arm`` (#28/M0.4) overrides the default per-case arm selection (which
    arm a case runs is otherwise decided purely by whether it has a
    ``scan_path``): pass ``"oracle+mark"`` to force every case onto the
    ground-truth bypass regardless of ``scan_path``, or ``"extract+mark"`` to
    force real extraction on every case (raising ``ValueError`` up front if
    any case lacks a ``scan_path``). This is what lets the same golden corpus
    be run through both arms for the extraction-attributable-error ablation;
    see :func:`lemely.eval.analyses.ablation_2x2` for how the resulting
    records are cross-tabulated and for caveats about interpreting the
    result.

    ``run_id`` (spec §3.3) is the join key between the `EvalRecord`s this run
    produces and its `RunManifest`. It defaults to a fresh id per call (never
    a constant) so repeat runs of the same arm are distinguishable — required
    for M0.3's repeat-run churn measurement.

    ``split`` defaults to ``"dev"``; requesting ``"test"`` requires
    ``test_split_token`` to match the ``LEMELY_TEST_SPLIT_TOKEN`` environment
    variable via :func:`lemely.eval.test_touch.authorize_test_split_join`
    (spec §4 M0.7a), raising
    :class:`~lemely.eval.test_touch.TestSplitAccessError` otherwise.

    That gate fires **here, before any case is read or any Gemini call is
    made** — not down in :func:`_build_run_manifest`, which runs only in the
    final ``return``. Authorising at the end would let an unauthorised
    ``split="test"`` run read the whole test split and spend real budget
    before being refused, which is precisely what M0.7a exists to prevent.
    ``_build_run_manifest`` therefore trusts the ``split`` it is handed and
    does not re-gate, so exactly one ledger entry is written per run.
    """
    marking_options = marking_options_from(settings)
    log_marking_flags(marking_options)
    if run_id is None:
        run_id = f"run-{uuid.uuid4().hex[:12]}"

    authorize_test_split_join(
        split,
        token=test_split_token,
        run_id=run_id,
        caller="lemely.accuracy.harness.measure_accuracy",
        ledger_path=ledger_path,
    )
    if arm == "extract+mark":
        missing = [c.paper_id for c in cases if c.scan_path is None]
        if missing:
            raise ValueError(
                f"measure_accuracy(arm='extract+mark') requires every case to have "
                f"a scan_path; missing for: {missing}"
            )
    from lemely.core.schemas import ExtractedAnswer, ExtractedAnswers, marker_scored
    from lemely.io.adjudication import adjudication_pages
    from lemely.io.correction_ai import correct_paper
    from lemely.io.gemini import process_token_totals_by_task
    from lemely.web.services.grading import extract_answers

    all_results: list[QuestionResult] = []
    eval_records: list[EvalRecord] = []
    ran_extraction = False
    matched_extraction_ids = 0
    total_extraction_questions = 0
    funnel = FunnelCounts()
    reread_skipped_by_budget = 0
    probe = cost_probe if cost_probe is not None else process_token_totals_by_task
    cost_usd_by_paper: dict[str, dict[str, float]] = {}

    for case_position, case in enumerate(cases, start=1):
        cost_before = probe()
        # Terminology (spec §1): real vision extraction is "extract+mark"; the
        # correction-only bypass injects ground-truth text and marks only,
        # i.e. "oracle+mark". Default per-case selection is by scan_path
        # presence; ``arm`` (#28/M0.4) overrides that selection uniformly
        # across every case when set.
        if arm is None:
            case_arm: Literal["extract+mark", "oracle+mark"] = (
                "extract+mark" if case.scan_path is not None else "oracle+mark"
            )
        else:
            case_arm = arm
        extracted_ids: set[str]
        if case_arm == "extract+mark":
            # Guaranteed non-None here: either scan_path is not None (the
            # arm=None auto-selection branch above only picks "extract+mark"
            # when that holds), or arm="extract+mark" was forced explicitly,
            # in which case the pre-loop validation above already raised for
            # any case lacking a scan_path.
            scan_path = case.scan_path
            if scan_path is None:  # pragma: no cover - invariant, see comment above
                raise RuntimeError(
                    f"unreachable: case_arm='extract+mark' but {case.paper_id} has no "
                    "scan_path; the pre-loop validation should have caught this"
                )
            ran_extraction = True
            try:
                extracted = extract_answers(
                    scan_path,
                    case.mark_scheme,
                    gemini_client=gemini_client,  # type: ignore[arg-type]
                )
            except CostCeilingError as exc:
                raise _ceiling_aborted_sweep(
                    exc, case.paper_id, "extraction", case_position, cases
                ) from exc
            extracted_ids = {a.question_id for a in extracted.answers}
            reread_skipped_by_budget += extracted.reread_skipped_by_budget
            total_extraction_questions += len(case.ground_truth)
            matched_extraction_ids += sum(1 for qid in case.ground_truth if qid in extracted_ids)
        else:
            extracted = ExtractedAnswers(
                paper_id=case.paper_id,
                source_scan="golden",
                answers=[
                    ExtractedAnswer(
                        question_id=qid,
                        answer=gt.student_answer,
                        confidence=1.0,
                    )
                    for qid, gt in case.ground_truth.items()
                ],
            )
            extracted_ids = set(case.ground_truth)

        try:
            correction = correct_paper(
                case.mark_scheme,
                extracted,
                gemini_client=gemini_client,  # type: ignore[arg-type]
                options=marking_options,
                pages=adjudication_pages(gemini_client, case.scan_path),  # type: ignore[arg-type]
            )
        except CostCeilingError as exc:
            raise _ceiling_aborted_sweep(
                exc, case.paper_id, "marking", case_position, cases
            ) from exc
        # The probe reads the process-wide spend counters, so this delta is
        # attributable to the case only because the sweep is serial: any
        # concurrent Gemini work in the process would be counted against
        # whichever case happened to be open. Sample it AFTER correct_paper.
        cost_after = probe()
        cost_key = _cost_case_key(case)
        case_cost = _cost_delta(cost_before, cost_after, case_key=cost_key)
        # A repeated key (the same paper_id/variant listed twice) adds up
        # rather than overwriting the earlier case's spend.
        merged = cost_usd_by_paper.setdefault(cost_key, {})
        for tag, usd in case_cost.items():
            merged[tag] = merged.get(tag, 0.0) + usd
        cq_by_id = {cq.question_id: cq for cq in correction.questions}

        # Iterate the ground-truth leaves, not correction.questions (D18,
        # #29): correction.questions only covers leaves correct_paper could
        # mark, and the old loop additionally dropped any leaf the extractor
        # never returned an answer for via a silent `continue` — shrinking
        # the denominator instead of recording the miss, which let a run
        # with FEWER extracted answers score HIGHER than one with more. Every
        # ground-truth leaf this case attempted now produces exactly one
        # EvalRecord (spec §3.3 outcome table).
        for qid, gt in case.ground_truth.items():
            funnel.leaves += 1
            extracted_this_leaf = qid in extracted_ids
            if extracted_this_leaf:
                funnel.extracted += 1

            cq = cq_by_id.get(qid)
            if cq is None:
                # correct_paper produced no CorrectedQuestion for this leaf at
                # all (not a marked leaf in the mark scheme) — never
                # attempted, not silently dropped.
                eval_records.append(
                    EvalRecord(
                        run_id=run_id,
                        arm=case_arm,
                        paper_id=case.paper_id,
                        fixture_variant=case.fixture_variant,
                        question_id=qid,
                        mark_point_id=None,
                        parse_path=_parse_path_for_leaf(case, qid),
                        predicted_marks=None,
                        truth_marks=gt.awarded_marks,
                        outcome="excluded",
                        extraction_conf=None,
                        marker_conf=None,
                        id_match="unmatched",
                        triggers=[],
                    )
                )
                continue
            funnel.matched += 1

            q_type = "mcq" if cq.marker_source == "deterministic" else "theory"
            parse_path: Literal["det", "gemini"] = "det" if q_type == "mcq" else "gemini"

            if not extracted_this_leaf:
                # Attempted (correct_paper marked it, typically
                # marker_source="missing"/"blank") but the extractor never returned
                # an answer for it — stays in the denominator as unmatched,
                # never counted as correct.
                eval_records.append(
                    EvalRecord(
                        run_id=run_id,
                        arm=case_arm,
                        paper_id=case.paper_id,
                        fixture_variant=case.fixture_variant,
                        question_id=qid,
                        mark_point_id=None,
                        parse_path=parse_path,
                        predicted_marks=None,
                        truth_marks=gt.awarded_marks,
                        outcome="unmatched",
                        extraction_conf=None,
                        marker_conf=cq.confidence_score,
                        id_match="unmatched",
                        triggers=_review_triggers(cq.needs_teacher_review, cq.review_reason),
                        maximum_marks=cq.maximum_marks,
                    )
                )
                continue
            funnel.marked += 1

            question_result = QuestionResult(
                question_id=cq.question_id,
                question_type=q_type,
                predicted_marks=cq.awarded_marks,
                truth_marks=gt.awarded_marks,
                confidence_score=cq.confidence_score,
                needs_teacher_review=cq.needs_teacher_review,
                # Finding H (US-039 consumer fixes): "missing"/"dropped"/
                # "blank" all mean no engine ever formed an opinion about this
                # leaf -- its confidence_score is a placeholder, not a signal,
                # and must not enter the calibration curve. The set itself is
                # `lemely.core.schemas.UNSCORED_MARKER_SOURCES`; see
                # QuestionResult.scored and _build_calibration.
                scored=marker_scored(cq.marker_source),
                # Only real vision extraction produces a measured extraction
                # confidence; the oracle+mark bypass injects a constant 1.0
                # `ExtractedAnswer.confidence` purely to satisfy the schema
                # (ground-truth text has no genuine extraction confidence),
                # so it must not flow into the measured `extraction_conf`
                # field as if it were a real signal.
                extraction_confidence=(
                    cq.extraction_confidence if case_arm == "extract+mark" else None
                ),
                maximum_marks=cq.maximum_marks,
                review_reason=cq.review_reason,
                marker_source=cq.marker_source,
            )
            all_results.append(question_result)
            eval_records.append(
                question_result_to_eval_record(
                    question_result,
                    run_id=run_id,
                    paper_id=case.paper_id,
                    arm=case_arm,
                    fixture_variant=case.fixture_variant,
                )
            )

    id_match_rate = (
        matched_extraction_ids / total_extraction_questions
        if ran_extraction and total_extraction_questions > 0
        else None
    )

    prompt_versions = _prompt_versions(settings)

    return AccuracyResult(
        metrics=_metrics_from_eval_records(eval_records, id_match_rate=id_match_rate),
        calibration=_build_calibration(all_results),
        question_results=all_results,
        prompt_versions=prompt_versions,
        manifest=_build_run_manifest(
            run_id,
            cases,
            settings,
            prompt_versions,
            gemini_client=gemini_client,
            split=split,
            arm=arm,
            n_unparseable=n_unparseable,
        ),
        eval_records=eval_records,
        funnel=funnel,
        reread_skipped_by_budget=reread_skipped_by_budget,
        cost_usd_by_paper=cost_usd_by_paper,
        cost_usd_total=sum(sum(d.values()) for d in cost_usd_by_paper.values()),
    )


# ---------------------------------------------------------------------------
# Reporting + persistence
# ---------------------------------------------------------------------------


def format_report(result: AccuracyResult, targets: object) -> str:
    """Return a printable ASCII report with metric table and calibration curve."""
    m = result.metrics

    def _pct(v: float | None) -> str:
        return f"{v * 100:.1f}%" if v is not None else "N/A"

    def _target(v: float) -> str:
        return f">{v * 100:.0f}%"

    rows = [
        (
            "Correction",
            "mark_accuracy",
            m.mark_accuracy,
            targets.mark_accuracy_target,  # type: ignore[attr-defined]
            "% of questions where awarded_marks == ground truth",
        ),
        (
            "Correction",
            "mark_accuracy (theory)",
            m.mark_accuracy_theory,
            targets.mark_accuracy_target,  # type: ignore[attr-defined]
            "Same, theory-only (MCQ excluded)",
        ),
        (
            "Extraction",
            "id_match_rate",
            m.id_match_rate,
            targets.id_match_rate_target,  # type: ignore[attr-defined]
            "% of leaf questions found in extracted output",
        ),
        (
            "Confidence",
            "flag_precision (HIGH)",
            m.flag_precision_high,
            targets.flag_precision_target,  # type: ignore[attr-defined]
            "Of HIGH-confidence decisions, % actually correct",
        ),
        (
            "Confidence",
            "flag_recall",
            m.flag_recall,
            targets.flag_recall_target,  # type: ignore[attr-defined]
            "Of wrong marks, % flagged for review",
        ),
    ]

    sep = "─" * 100
    header = f"{'Stage':<12} {'Metric':<26} {'Score':>8} {'Target':>8}   {'Description'}"
    lines = [sep, header, sep]
    for stage, metric, score, target, desc in rows:
        score_s = _pct(score)
        ok = "?" if score is None else ("✓" if score >= target else "✗")
        lines.append(f"{stage:<12} {metric:<26} {score_s:>8} {_target(target):>8} {ok}  {desc}")
    lines.append(sep)
    lines.append(
        "NOTE: flag_precision (HIGH) / flag_recall population changed under "
        "US-039 (see _metrics_from_eval_records docstring, whole-branch review "
        "Minor D) -- numbers from before that fix are not comparable to "
        "numbers measured after it. Take the next baseline post-merge."
    )

    lines.append("")
    lines.append(
        f"{'Confidence bucket':<20} {'Predictions':>12} {'Accuracy':>10} {'Gap (actual-stated)':>20}"  # noqa: E501
    )
    lines.append("─" * 66)
    for b in result.calibration:
        acc = _pct(b.actual_accuracy)
        gap = f"{b.calibration_gap:+.3f}" if b.calibration_gap is not None else "N/A"
        lines.append(f"{b.label:<20} {b.predictions:>12} {acc:>10} {gap:>20}")

    lines.append("")
    lines.append(
        f"Prompt versions — extraction: {result.prompt_versions.get('extraction', '?')}, "
        f"correction: {result.prompt_versions.get('correction', '?')}, "
        f"mark_scheme: {result.prompt_versions.get('mark_scheme', '?')}"
    )

    # Exclusion funnel (spec §4 M0.5): how many ground-truth leaves survived
    # each stage. `funnel_scored` comes from analyses.exclusion_funnel() —
    # the single, DA6a-aware source of truth for the mark_accuracy/wilson/
    # review_rate denominator — not recomputed here. Named `funnel_scored`
    # rather than `scored` (whole-branch review Minor E) because it is a
    # different thing from `QuestionResult.scored` ("a marker ran"): this is
    # "the leaf was attempted" per DA6a. The printed label stays `scored=`
    # -- that is the funnel stage's name, not this Python identifier.
    f = result.funnel
    funnel_scored = exclusion_funnel(result.eval_records)["scored"]
    lines.append("")
    lines.append(
        f"Exclusion funnel: leaves={f.leaves} -> matched={f.matched} -> "
        f"marked={f.marked} -> scored={funnel_scored}"
    )
    # `extracted` is NOT a nested stage of this chain: it counts leaves the
    # extractor returned an id for, while `matched` counts leaves
    # correct_paper produced a CorrectedQuestion for. Neither implies the
    # other, so a leaf can be matched without being extracted and the two
    # rise independently. Printing it inside the arrow chain produced a
    # sequence that could increase (e.g. extracted=2 -> matched=3), which
    # reads as a denominator growing mid-funnel. Reported separately instead.
    lines.append(f"  (extracted={f.extracted} — independent count, not a stage of the chain above)")

    lines.append("")
    cache_mode = result.manifest.cache_mode
    if not result.cost_usd_by_paper:
        lines.append(f"Cost per paper (cache_mode={cache_mode}): no cost recorded (no cases)")
    else:
        per_case_totals = sorted(sum(d.values()) for d in result.cost_usd_by_paper.values())
        cost_mean = sum(per_case_totals) / len(per_case_totals)
        lines.append(
            f"Cost per paper (cache_mode={cache_mode}): mean=${cost_mean:.4f} "
            f"p95=${_cost_p95(per_case_totals):.4f} total=${result.cost_usd_total:.4f} "
            f"over {len(per_case_totals)} case(s)"
        )
        # Only read_write can serve a call from cache (no spend). bypass and
        # refresh both always call the API, so their figure is a real cost.
        if cache_mode == "read_write":
            lines.append(
                "  (cached calls record no spend; this is a real cost only at "
                "--cache-mode bypass or refresh)"
            )

    if result.reread_skipped_by_budget:
        lines.append("")
        lines.append(
            f"WARNING: {result.reread_skipped_by_budget} re-read(s) were skipped by the "
            "wall-clock budget (GeminiSettings.reread_budget_seconds) -- this run's marks "
            "are timing-dependent and not comparable with another run's (#263)"
        )

    return "\n".join(lines)


def save_result(result: AccuracyResult, output_dir: Path) -> Path:
    """Write result JSON to output_dir/YYYY-MM-DD-<git-sha>.json; return the path."""
    import json as _json
    import subprocess
    from datetime import date

    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        sha = "unknown"

    filename = f"{date.today()}-{sha}.json"
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / filename
    data = {
        "metrics": {
            "mark_accuracy": result.metrics.mark_accuracy,
            "mark_accuracy_theory": result.metrics.mark_accuracy_theory,
            "id_match_rate": result.metrics.id_match_rate,
            "flag_precision_high": result.metrics.flag_precision_high,
            "flag_recall": result.metrics.flag_recall,
        },
        "calibration": [
            {
                "label": b.label,
                "lower": b.lower,
                "predictions": b.predictions,
                "correct": b.correct,
                "actual_accuracy": b.actual_accuracy,
                "calibration_gap": b.calibration_gap,
            }
            for b in result.calibration
        ],
        "prompt_versions": result.prompt_versions,
        "reread_skipped_by_budget": result.reread_skipped_by_budget,
        "cost_usd_by_paper": result.cost_usd_by_paper,
        "cost_usd_total": result.cost_usd_total,
        "question_results": [
            {
                "question_id": r.question_id,
                "question_type": r.question_type,
                "predicted_marks": r.predicted_marks,
                "truth_marks": r.truth_marks,
                "confidence_score": r.confidence_score,
                "needs_teacher_review": r.needs_teacher_review,
                "is_correct": r.is_correct,
            }
            for r in result.question_results
        ],
        "manifest": result.manifest.model_dump(mode="json"),
        "eval_records": [r.model_dump(mode="json") for r in result.eval_records],
    }
    out_path.write_text(_json.dumps(data, indent=2), encoding="utf-8")
    return out_path
