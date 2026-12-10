"""The fin4 mark-scheme parser: one guarded automaton from page input to an accepted scheme.

This is the LLM fallback for a mark-scheme PDF the deterministic parser could not read
(:class:`~lemely.io.parsers.ChainedMarkSchemeParser`). It sends the measured fin4 request
(:mod:`lemely.io.scheme_parse_input` pages, the ``fin4`` prompt selection) through
:meth:`lemely.io.gemini.GeminiClient.complete_mark_scheme`, one metered attempt at a time, and
accepts a scheme only when it passes, in this order:

1. typed validation (:func:`~lemely.io.scheme_parse_repair.check_reply`: plain or fenced JSON,
   then the narrow structural repairs, then the targeted or full schema correction);
2. :func:`~lemely.io.scheme_parse_post.normalize_scheme` on every full candidate and on every
   candidate reassembled from a targeted retry, so a conflicting duplicate never gets as far as a
   leaf total, and a candidate whose ids do not form a hierarchy (a part under the wrong parent, a
   missing container, a numbered piece the paper does not print) is rejected like one;
3. the printed-maximum rules: a repaired reply needs a known maximum and a matching leaf total
   (:func:`~lemely.io.scheme_parse_repair.recovery_trusted`), a reply below 80 percent of the
   maximum or a repaired one that does not match earns one strict redo, kept only when it lands
   strictly closer, and a known total mismatch fails closed. The verifier
   (:func:`~lemely.io.scheme_parse_post.diagnose_totals`) only flags: its suggestions are never
   applied. A clean reply with no discoverable maximum is accepted, with ``total_unavailable``
   telemetry.

Limits, all enforced before a call is sent: at most :data:`MAX_CALLS` generation calls across the
initial request, every retry, any redo and the verifier; an aggregate spend budget
(``[gemini] mark_scheme_budget_usd``) that counts observed charges, the conservative bound of calls
in flight and the bound of calls whose outcome is unknown; and one wall deadline for the whole
parse (``mark_scheme_wall_seconds``, further cut short by the request's own deadline less the
marking reserve and the service margin), with a floor of time per call kind taken from the
measured latencies. A late reply is never accepted or cached. A claim lost, a refused paid-call
guard or the cost ceiling propagates as it was raised; every other stop becomes
:class:`SchemeFallbackFailed`, a :class:`~lemely.io.scheme_parse.SchemeReadFailedError`, so the
user reads the established failure and the reason code is only in the log.

Only an accepted scheme is cached, in a namespace of its own keyed by the PDF's SHA-256 and every
version that changes what the parse means; concurrent identical misses in a process share one paid
execution. Existing parsed schemes are not touched.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import dataclasses
import functools
import hashlib
import json
import os
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import structlog
from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme
from lemely.core.paper_selection import available_marks, rubric_selection
from lemely.io.gemini import run_paid_call_guard
from lemely.io.llm.errors import SchemeDeadlineExceeded
from lemely.io.llm.request import (
    SCHEME_EFFORT,
    SCHEME_MAX_OUTPUT_TOKENS,
    SCHEME_TASK_TAG,
    MarkSchemeRequest,
)
from lemely.io.prompts.mark_scheme_parsing import MARK_SCHEME_PROMPTS, scheme_request_texts
from lemely.io.providers import ProviderError, ProviderTransientError
from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.io.scheme_parse_input import (
    FIN4_INPUT_VERSION,
    FIN4_LONG_EDGE_PX,
    Fin4Input,
    load_fin4_pages,
)
from lemely.io.scheme_parse_post import (
    NORMALIZATION_VERSION,
    VERIFIER_SYSTEM_PROMPT,
    SchemeNormalizationError,
    VerificationOutcome,
    VerificationReport,
    diagnose_totals,
    leaf_marks,
    normalize_scheme,
    require_hierarchy,
    scheme_total,
    verifier_user_prompt,
    without_untrusted_fields,
)
from lemely.io.scheme_parse_repair import (
    REPAIR_VERSION,
    ReplyCheck,
    apply_question_patch,
    check_reply,
    correction_user_text,
    failing_indexes,
    recovery_trusted,
    revalidate_object,
    strict_redo_reason,
    targeted_user_text,
)
from lemely.runtime.errors import ExternalServiceError, RunStopError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from lemely.io.llm.provider import ProviderReply
    from lemely.runtime.config import Settings

__all__ = [
    "FIN4_CACHE_VERSION",
    "MAX_CALLS",
    "Fin4MarkSchemeParser",
    "Fin4RunInfo",
    "PageLoader",
    "SchemeClient",
    "SchemeFallbackFailed",
]

log = structlog.get_logger(__name__)

#: Generation calls in one parse, across the initial request, resend, targeted fixes, schema
#: correction, strict redo and the verifier.
MAX_CALLS = 6
#: Failing top-level questions a targeted retry will re-emit, and how many run at a time.
MAX_TARGETED = 3
TARGETED_PARALLEL = 2
#: Joins every cache key with the other versions (prompt, input recipe, normalisation, repair).
#: Bump it when anything not covered by those changes what an accepted scheme means.
FIN4_CACHE_VERSION = "fin4-cache-1"
#: The smallest time a call may be launched with, by kind: the 10th percentile of the measured
#: latencies (full-size 55 s, targeted fix 35 s, text-only verifier 10 s). A call that cannot
#: finish in that is not started: the run would pay for it and discard the reply.
_MIN_SECONDS = {"full": 55.0, "fix": 35.0, "verify": 10.0}
_CACHE_DIR = "fin4-scheme"
_VARIANT = "fin4"
_INFERENCE = (
    f"thinking=adaptive|effort={SCHEME_EFFORT}|max_tokens={SCHEME_MAX_OUTPUT_TOKENS}|images=on"
)
_REPEATED_ROW_NOTE = (
    "The corrected JSON repeated a row, flat and nested, with different marking "
    "content. Return every row exactly once."
)
_HIERARCHY_NOTE = (
    "The corrected JSON gave a row an id that does not extend its parent's id, left out a "
    "container, or numbered a piece the paper does not print. Put every part inside its own "
    "question, include each printed container, and use only the labels printed on the page."
)


def rejection_note(reason: str | None) -> str:
    """What to tell the model when the candidate reassembled from targeted fixes was rejected."""
    return _HIERARCHY_NOTE if reason == "broken_hierarchy" else _REPEATED_ROW_NOTE


class SchemeClient(Protocol):
    """The scheme surface of :class:`~lemely.io.gemini.GeminiClient` the parser uses."""

    @property
    def default_cache_mode(self) -> str: ...

    def complete_mark_scheme(
        self, request: MarkSchemeRequest, *, deadline: float
    ) -> ProviderReply: ...

    def mark_scheme_call_bound_usd(self, request: MarkSchemeRequest) -> float: ...

    def mark_scheme_reply_usd(self, reply: ProviderReply) -> float: ...


class PageLoader(Protocol):
    """``load_fin4_pages``'s call shape, so a fake render can stand in for it."""

    def __call__(self, pdf_path: Path, *, deadline: float) -> Fin4Input: ...


@dataclass(frozen=True)
class Fin4RunInfo:
    """What one parse did, for telemetry and evaluation: counts, codes and money, no content.

    ``outcome`` is ``accepted``, ``cache_hit`` or ``failed`` (with ``reason``). ``phases`` is every
    call that was sent. ``uncertain_usd`` is the bound kept for calls that may have been billed
    without a reply. ``report`` is the bounded total diagnostic of a known mismatch.
    """

    outcome: str
    reason: str | None
    phases: tuple[str, ...]
    spent_usd: float
    uncertain_usd: float
    elapsed_seconds: float
    total_unavailable: bool = False
    report: VerificationReport | None = None


class SchemeFallbackFailed(SchemeReadFailedError):
    """The fin4 parse ended without an accepted scheme; ``str()`` is the established read failure.

    ``reason`` is a code (``deadline``, ``budget``, ``call_limit``, ``refused``, ``token_cap``,
    ``provider_error``, ``unavailable``, ``invalid_reply``, ``normalization``,
    ``untrusted_repair``, ``total_mismatch``) for logs and evaluation, never for a user.
    """

    def __init__(
        self,
        reason: str,
        *,
        report: VerificationReport | None = None,
        info: Fin4RunInfo | None = None,
    ) -> None:
        super().__init__()
        self.reason = reason
        self.report = report
        self.info = info


class _Stop(Exception):  # control flow inside this module, never raised out
    """End the run for ``reason``; ``report`` is the diagnostic of a known mismatch."""

    def __init__(self, reason: str, report: VerificationReport | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.report = report


@dataclass(frozen=True)
class _Candidate:
    scheme: MarkScheme
    check: ReplyCheck


def _kind(phase: str) -> str:
    if phase.startswith("verify"):
        return "verify"
    if "fixq" in phase:
        return "fix"
    return "full"


def _counted_total(scheme: MarkScheme, printed: int | None) -> int:
    """The total to compare with the printed maximum: the leaf total, less the optional questions.

    A paper whose candidate may leave questions out (5070 Paper 2 until 2022: Section B,
    best three of four) prints a scheme that adds up to more than the paper is out of.
    When the paper's rubric fits the parse exactly, only the questions that count are
    totalled, so a correct parse is not failed as a mismatch. Any other shape, and any
    other paper, keeps the plain leaf total.
    """
    plain = scheme_total(scheme)
    meta = scheme.metadata
    per_question = [
        (q.id, scheme_total(scheme.model_copy(update={"questions": [q]}))) for q in scheme.questions
    ]
    selection = scheme.paper_selection or rubric_selection(
        meta.subject_code,
        meta.paper_number,
        printed if printed is not None else meta.maximum_mark,
        per_question,
    )
    if selection is None:
        return plain
    try:
        return available_marks(selection, dict(per_question))
    except ValueError:
        return plain


def _diagnose(
    scheme: MarkScheme, printed: int | None, verifier_reply: str | None = None
) -> VerificationReport:
    """:func:`diagnose_totals`, comparing :func:`_counted_total` with the printed maximum."""
    report = diagnose_totals(scheme, printed, verifier_reply)
    counted = _counted_total(scheme, printed)
    if counted == report.computed_total:
        return report
    if printed is None:
        outcome = VerificationOutcome.TOTAL_UNAVAILABLE
    elif counted == printed:
        outcome = VerificationOutcome.MATCH
    else:
        outcome = VerificationOutcome.MISMATCH
    return dataclasses.replace(report, outcome=outcome, computed_total=counted)


# ------------------------------------------------------------------ the automaton


class _Run:
    """One parse's state: the calls made, the money, and the recovery steps."""

    def __init__(
        self,
        client: SchemeClient,
        fin: Fin4Input,
        *,
        deadline: float,
        clock: Callable[[], float],
        limit_usd: float,
    ) -> None:
        self.client = client
        self.fin = fin
        self.deadline = deadline
        self.clock = clock
        self.limit = limit_usd
        self.texts = scheme_request_texts(_VARIANT)
        self.lock = threading.Lock()
        self.phases: list[str] = []
        self.calls = 0
        self.spent = 0.0
        self.uncertain = 0.0
        self.reserved = 0.0
        self.rejected: str | None = None

    # -- one metered call --------------------------------------------------

    def send(
        self, phase: str, user: str, *, system: str | None = None, images: bool = True
    ) -> ProviderReply:
        """Send one call after the deadline, call-limit and budget checks; raise :class:`_Stop`.

        The charge is reserved at the call's conservative bound while it is in flight, replaced
        by the observed charge when it returns, and kept at the bound when it ended without a
        reply that says what it cost (a timeout or a provider error may still have been billed).
        """
        if self.deadline - self.clock() < _MIN_SECONDS[_kind(phase)]:
            raise _Stop("deadline")
        request = MarkSchemeRequest(
            system=self.texts.system if system is None else system,
            user=user,
            pages=self.fin.pages,
            with_images=images,
            phase=phase,
        )
        try:
            bound = self.client.mark_scheme_call_bound_usd(request)
        except ExternalServiceError:
            raise _Stop("unavailable") from None
        with self.lock:
            if self.calls >= MAX_CALLS:
                raise _Stop("call_limit")
            if self.spent + self.uncertain + self.reserved + bound > self.limit:
                raise _Stop("budget")
            self.calls += 1
            self.reserved += bound
            self.phases.append(phase)
        try:
            reply = self.client.complete_mark_scheme(request, deadline=self.deadline)
        except SchemeDeadlineExceeded:
            self._never_sent(phase, bound)
            raise _Stop("deadline") from None
        except RunStopError:
            self._never_sent(phase, bound)
            raise
        except (ProviderError, ProviderTransientError):
            # May have been billed without a reply that says so: the bound stays reserved.
            with self.lock:
                self.reserved -= bound
                self.uncertain += bound
            raise _Stop("provider_error") from None
        except ExternalServiceError:
            self._never_sent(phase, bound)
            raise _Stop("unavailable") from None
        actual = self.client.mark_scheme_reply_usd(reply)
        with self.lock:
            self.reserved -= bound
            self.spent += actual
        if self.clock() > self.deadline:
            raise _Stop("deadline")  # a late reply is never accepted
        return reply

    def _never_sent(self, phase: str, bound: float) -> None:
        with self.lock:
            self.reserved -= bound
            self.calls -= 1
            self.phases.reverse()
            self.phases.remove(phase)
            self.phases.reverse()

    # -- reading a reply ---------------------------------------------------

    def _read(self, reply: ProviderReply, *, structural: bool) -> ReplyCheck | None:
        """The checked reply, or ``None`` when its stop reason makes the text unusable.

        A refusal is terminal. Any stop but ``end_turn`` (a token-cap stop above all) means the
        reply may be cut off: it is never read, however complete the JSON looks.
        """
        if reply.stop_reason == "refusal":
            raise _Stop("refused")
        if reply.stop_reason != "end_turn":
            return None
        return check_reply(reply.text, structural=structural)

    def _finish(self, check: ReplyCheck) -> _Candidate | None:
        """Normalise a typed candidate; ``None`` (with ``rejected`` set) when it is rejected."""
        if check.scheme is None:
            return None
        try:
            scheme = require_hierarchy(normalize_scheme(check.scheme))
        except SchemeNormalizationError as exc:
            self.rejected = exc.reason
            log.warning("fin4_scheme_rejected", reason=exc.reason, rows=len(exc.ids))
            return None
        self.rejected = None
        return _Candidate(scheme=scheme, check=dataclasses.replace(check, scheme=scheme))

    # -- one full acquisition: initial, resend, targeted fixes, correction --------

    def acquire(self, user: str, *, base: str, structural: bool) -> _Candidate | None:
        """A normalised candidate from the initial call and its recoveries, or ``None``.

        ``base`` is ``full`` for the first acquisition and ``redo`` for the strict one; the other
        phases are prefixed with ``redo_`` there. Terminal stops raise :class:`_Stop`.
        """
        prefix = "" if base == "full" else "redo_"
        self.rejected = None
        reply = self.send(base, user)
        check = self._read(reply, structural=structural)
        if check is None or (check.scheme is None and check.prose):
            # A non-JSON reply or a cut-off one: the same request once more. A correction prompt
            # would only quote the prose back.
            reply = self.send(f"{prefix}resend", user)
            check = self._read(reply, structural=structural)
            if check is None:
                raise _Stop("token_cap" if reply.stop_reason == "max_tokens" else "invalid_reply")
        if check.scheme is not None:
            return self._finish(check)
        error = check.error or "the reply was not valid JSON"
        merged = self._targeted(user, check, prefix)
        if merged is not None:
            candidate = self._finish(merged)
            if candidate is not None:
                return candidate
            # The reassembled candidate was rejected: a clean full reply may still follow.
            error = rejection_note(self.rejected)
        self.rejected = None  # the full correction replaces whatever was rejected before it
        retry = self.send(f"{prefix}retry", correction_user_text(user, error))
        again = self._read(retry, structural=structural)
        if again is None:
            raise _Stop("token_cap" if retry.stop_reason == "max_tokens" else "invalid_reply")
        return self._finish(again) if again.scheme is not None else None

    def _targeted(self, user: str, check: ReplyCheck, prefix: str) -> ReplyCheck | None:
        """The reply with its failing top-level questions re-emitted, or ``None`` when not eligible.

        At most :data:`MAX_TARGETED` questions with stable ids, two calls at a time. Each patch
        returns only its root; the merge and typed revalidation follow. ``None`` also when the
        merged object is still invalid, so the caller falls through to the full correction.
        """
        obj = check.obj
        questions = obj.get("questions") if isinstance(obj, dict) else None
        if not isinstance(obj, dict) or not isinstance(questions, list):
            return None
        indexes = failing_indexes(check.error)
        if not indexes or len(indexes) > MAX_TARGETED or any(i >= len(questions) for i in indexes):
            return None
        if any(
            not isinstance(questions[i], dict) or not isinstance(questions[i].get("id"), str)
            for i in indexes
        ):
            return None
        error = check.error or ""

        def one(index: int) -> tuple[int, ProviderReply | None, _Stop | None]:
            qid = str(questions[index]["id"])
            try:
                reply = self.send(
                    f"{prefix}fixq{index}", targeted_user_text(user, qid, error, index)
                )
            except _Stop as stop:
                return index, None, stop
            return index, reply, None

        if len(indexes) == 1:
            outcomes = [one(indexes[0])]
        else:
            with ThreadPoolExecutor(max_workers=TARGETED_PARALLEL) as pool:
                futures = [
                    pool.submit(contextvars.copy_context().run, one, index) for index in indexes
                ]
                outcomes = [future.result() for future in futures]
        stops = [stop for _, _, stop in outcomes if stop is not None]
        if stops:
            raise stops[0]
        merged = copy.deepcopy(obj)
        for index, reply, _ in outcomes:
            if reply is not None and reply.stop_reason == "refusal":
                raise _Stop("refused")
            if reply is not None and reply.stop_reason == "end_turn":
                apply_question_patch(merged, index, reply.text)
        scheme, merged_error = revalidate_object(merged)
        if scheme is None:
            return None
        return dataclasses.replace(check, scheme=scheme, error=merged_error, obj=merged)

    # -- the whole run -----------------------------------------------------

    def run(self) -> MarkScheme:
        """Acquire, redo if earned, check the total, and return the accepted scheme."""
        printed = self.fin.printed_maximum
        user = self.texts.user
        candidate = self.acquire(user, base="full", structural=True)
        redone = False
        if candidate is None and self.rejected is not None:
            # A rejected full candidate: one clean strict reply may still be had.
            redone = True
            candidate = self.acquire(user, base="redo", structural=False)
        if candidate is None:
            raise _Stop("normalization" if self.rejected is not None else "invalid_reply")
        total = _counted_total(candidate.scheme, printed)
        stopped: _Stop | None = None
        why = strict_redo_reason(candidate.check, printed_maximum=printed, total=total)
        if why is not None and not redone:
            try:
                redo = self.acquire(user, base="redo", structural=False)
            except _Stop as stop:
                redo, stopped = None, stop
            if redo is not None and printed is not None:
                after = _counted_total(redo.scheme, printed)
                if abs(after - printed) < abs(total - printed):
                    candidate, total = redo, after
        if not recovery_trusted(candidate.check, printed_maximum=printed, total=total):
            raise _Stop(stopped.reason if stopped is not None else "untrusted_repair")
        report = _diagnose(candidate.scheme, printed)
        if report.fails_closed and printed is not None:
            raise _Stop("total_mismatch", self._verify(candidate.scheme, printed, report))
        return candidate.scheme

    def _verify(
        self, scheme: MarkScheme, printed: int, report: VerificationReport
    ) -> VerificationReport:
        """The report with the verifier's flags, when one text-only call fits; else as it was."""
        try:
            reply = self.send(
                "verify",
                verifier_user_prompt(leaf_marks(scheme), printed),
                system=VERIFIER_SYSTEM_PROMPT,
                images=False,
            )
        except _Stop:
            return report
        return _diagnose(scheme, printed, reply.text)

    def info(
        self,
        outcome: str,
        *,
        started: float,
        reason: str | None = None,
        report: VerificationReport | None = None,
    ) -> Fin4RunInfo:
        return Fin4RunInfo(
            outcome=outcome,
            reason=reason,
            phases=tuple(self.phases),
            spent_usd=self.spent,
            uncertain_usd=self.uncertain,
            elapsed_seconds=self.clock() - started,
            total_unavailable=self.fin.printed_maximum is None and outcome == "accepted",
            report=report,
        )


# ------------------------------------------------------------------ the cache


@functools.cache
def _schema_fingerprint() -> str:
    schema = json.dumps(MarkScheme.model_json_schema(), sort_keys=True)
    return hashlib.sha256(schema.encode()).hexdigest()


def _read_cached(path: Path, key: str) -> MarkScheme | None:
    """The accepted scheme stored at ``path`` for ``key``; ``None`` for anything else."""
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(entry, dict)
            or entry.get("version") != FIN4_CACHE_VERSION
            or entry.get("key") != key
            or entry.get("accepted") is not True
            or entry.get("flags") != []
        ):
            return None
        scheme = MarkScheme.model_validate(entry["scheme"])
        # The stored scheme must still pass the post-processing, and a hit never carries a rule.
        scheme = without_untrusted_fields(scheme)
        require_hierarchy(normalize_scheme(scheme))
    except (OSError, ValueError, KeyError, ValidationError, SchemeNormalizationError):
        return None
    return scheme


def _write_cached(path: Path, key: str, scheme: MarkScheme) -> None:
    """Write ``scheme`` atomically; a failure leaves no partial file and does not fail the parse."""
    entry = {
        "version": FIN4_CACHE_VERSION,
        "key": key,
        "accepted": True,
        "flags": [],
        "scheme": scheme.model_dump(mode="json"),
    }
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w",
            dir=path.parent,
            prefix=f".{path.stem}.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as handle:
            tmp_name = handle.name
            json.dump(entry, handle)
        os.replace(tmp_name, path)
    except OSError as exc:
        log.warning("fin4_cache_write_failed", error=type(exc).__name__)
        if tmp_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


_FLIGHTS: dict[str, Future[MarkScheme]] = {}
_FLIGHTS_LOCK = threading.Lock()


# ------------------------------------------------------------------ the parser


class Fin4MarkSchemeParser:
    """``Path -> MarkScheme``: the fin4 parse of a mark-scheme PDF (see the module docstring).

    ``request_deadline`` is the absolute ``clock()`` time the caller's request must be over by
    (a student's SSE request: route entry plus the public service's limit); the parse ends before
    it by the marking reserve and the service margin. Without one the wall budget alone bounds
    the parse. ``clock`` and ``load_pages`` are injectable so a fake clock and a fake render run
    the same state machine.
    """

    def __init__(
        self,
        client: SchemeClient,
        settings: Settings,
        *,
        request_deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        load_pages: PageLoader = load_fin4_pages,
    ) -> None:
        self._client = client
        self._settings = settings
        self._request_deadline = request_deadline
        self._clock = clock
        self._load_pages = load_pages
        #: The last parse's counts and reason, for evaluation tooling and tests.
        self.last_run: Fin4RunInfo | None = None

    def __call__(self, pdf_path: Path) -> MarkScheme:
        started = self._clock()
        run_paid_call_guard()
        data = pdf_path.read_bytes()
        key = self._cache_key(hashlib.sha256(data).hexdigest())
        cache_file = self._settings.paths.cache_dir / _CACHE_DIR / f"{key}.json"
        mode = self._settings.gemini.cache_mode_for.get(SCHEME_TASK_TAG) or str(
            self._client.default_cache_mode
        )
        if mode == "read_write":
            hit = _read_cached(cache_file, key)
            if hit is not None:
                self.last_run = Fin4RunInfo(
                    outcome="cache_hit",
                    reason=None,
                    phases=(),
                    spent_usd=0.0,
                    uncertain_usd=0.0,
                    elapsed_seconds=self._clock() - started,
                )
                log.info("fin4_scheme_parse", outcome="cache_hit", calls=0)
                return hit
        deadline = self._deadline(started)
        return self._single_flight(
            key, lambda: self._parse(pdf_path, key, cache_file, mode, started, deadline), deadline
        )

    def _deadline(self, started: float) -> float:
        gemini = self._settings.gemini
        deadline = started + gemini.mark_scheme_wall_seconds
        if self._request_deadline is not None:
            deadline = min(
                deadline,
                self._request_deadline
                - gemini.mark_scheme_marking_reserve_seconds
                - gemini.mark_scheme_service_margin_seconds,
            )
        return deadline

    def _cache_key(self, pdf_sha256: str) -> str:
        selection = MARK_SCHEME_PROMPTS[_VARIANT]
        model = self._settings.gemini.model_for(SCHEME_TASK_TAG)
        parts = (
            FIN4_CACHE_VERSION,
            f"pdf={pdf_sha256}",
            f"model={model}",
            f"prompt={selection.version}:{selection.digest()}",
            f"schema={_schema_fingerprint()}",
            f"input={FIN4_INPUT_VERSION}:{FIN4_LONG_EDGE_PX}",
            f"normalize={NORMALIZATION_VERSION}",
            f"repair={REPAIR_VERSION}",
            f"inference={_INFERENCE}",
        )
        return hashlib.sha256("|".join(parts).encode()).hexdigest()

    def _fail(
        self,
        run: _Run | None,
        started: float,
        reason: str,
        report: VerificationReport | None = None,
    ) -> SchemeFallbackFailed:
        info = (
            run.info("failed", started=started, reason=reason, report=report)
            if run is not None
            else Fin4RunInfo(
                outcome="failed",
                reason=reason,
                phases=(),
                spent_usd=0.0,
                uncertain_usd=0.0,
                elapsed_seconds=self._clock() - started,
                report=report,
            )
        )
        self.last_run = info
        log.warning(
            "fin4_scheme_parse",
            outcome="failed",
            reason=reason,
            calls=len(info.phases),
            phases=list(info.phases),
            spent_usd=round(info.spent_usd, 5),
            uncertain_usd=round(info.uncertain_usd, 5),
            elapsed_seconds=round(info.elapsed_seconds, 2),
            printed_total=report.printed_total if report else None,
            computed_total=report.computed_total if report else None,
            suspect_leaves=len(report.suspect_ids or ()) if report else None,
        )
        return SchemeFallbackFailed(reason, report=report, info=info)

    def _parse(
        self,
        pdf_path: Path,
        key: str,
        cache_file: Path,
        mode: str,
        started: float,
        deadline: float,
    ) -> MarkScheme:
        if deadline <= self._clock():
            raise self._fail(None, started, "deadline")
        try:
            fin = self._load_pages(pdf_path, deadline=deadline)
        except SchemeReadFailedError:
            self._fail(None, started, "input")
            raise
        run = _Run(
            self._client,
            fin,
            deadline=deadline,
            clock=self._clock,
            limit_usd=self._settings.gemini.mark_scheme_budget_usd,
        )
        try:
            scheme = run.run()
            run_paid_call_guard()
            if self._clock() >= deadline:
                raise _Stop("deadline")
        except _Stop as stop:
            raise self._fail(run, started, stop.reason, stop.report) from None
        except RunStopError:
            self.last_run = run.info("stopped", started=started, reason="run_stopped")
            raise
        info = run.info("accepted", started=started)
        self.last_run = info
        if mode in ("read_write", "refresh"):
            _write_cached(cache_file, key, scheme)
        log.info(
            "fin4_scheme_parse",
            outcome="accepted",
            calls=len(info.phases),
            phases=list(info.phases),
            spent_usd=round(info.spent_usd, 5),
            uncertain_usd=round(info.uncertain_usd, 5),
            elapsed_seconds=round(info.elapsed_seconds, 2),
            pages=len(fin.pages),
            total_unavailable=info.total_unavailable,
        )
        return scheme

    def _single_flight(
        self, key: str, compute: Callable[[], MarkScheme], deadline: float
    ) -> MarkScheme:
        """Run ``compute`` once for identical concurrent misses; followers wait to the deadline."""
        while True:
            with _FLIGHTS_LOCK:
                flight = _FLIGHTS.get(key)
                leader = flight is None
                if flight is None:
                    flight = Future()
                    _FLIGHTS[key] = flight
            if leader:
                try:
                    scheme = compute()
                except BaseException as exc:
                    flight.set_exception(exc)
                    raise
                else:
                    flight.set_result(scheme)
                    return scheme
                finally:
                    with _FLIGHTS_LOCK:
                        _FLIGHTS.pop(key, None)
            try:
                shared = flight.result(timeout=max(deadline - self._clock(), 0.0))
            except TimeoutError:
                raise self._fail(None, deadline, "deadline") from None
            except RunStopError:
                continue  # the leader's own run stopped; this one has its own claim
            run_paid_call_guard()
            if self._clock() >= deadline:
                raise self._fail(None, deadline, "deadline")
            return shared.model_copy(deep=True)
