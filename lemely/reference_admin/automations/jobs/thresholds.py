"""The grade-thresholds automation (phase 4 plan, Task 5): ciegt rows checked against Cambridge.

A run lists each active CAIE IGCSE and O Level subject on ciegt (O Level under ciegt's
``olevel`` route), one subject a step, plus the subjects of :data:`PREPARED_SUBJECTS`, whose
boundaries are drafted before their switch-on while they stay inactive. A listing that is
newly empty, or under half the rows the subject's last listing had, stages nothing for that
subject this run: it is logged ``source_shrank`` for review (a high alert, raised by the runner)
once, and its count becomes the baseline the next run compares with. Unreadable listings are
logged ``listing_failed`` for review.

From each listing the run queues the sessions worth a document: within the last three calendar
years, those with a component missing from live, unverified live, or whose ciegt grades or
maximum mark differ from live; older sessions only when live holds an unverified row. A session
is skipped when its document was tried in the last week and either that try failed or every key
it is needed for already waits in a pending draft.

Each queued session takes one step: its threshold PDF is fetched and parsed in
:data:`~lemely.runtime.sandbox.EXTRACTION_WORKER`, never here, within what is left of the step
less staging's reserve (its lock wait included),
and :func:`~lemely.reference_admin.sources.thresholds.plan_session` turns ciegt's rows and the
document's reading into drafts. Every grade left out and every row left unverified is logged with
its reason. A row verified in live is never replaced by an unverified one: staging refuses it
against live under the reference lock, and the run logs each row so kept (``kept_verified``).
Drafts go through the fenced :func:`~lemely.reference_admin.automations.staging.stage_drafts`;
nothing is published.

:class:`~lemely.runtime.sandbox.SandboxBusy` leaves the step unsaved: it propagates, and the
runner asks the same step again without spending an attempt.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Final, cast

import sqlalchemy as sa

from lemely.db.models import ComponentThreshold, ReferenceDraft, Subject
from lemely.db.models.enums import ExamBoard, QualificationLevel, SessionMonth
from lemely.io.ciegt import ComponentRow, ciegt_qualification, fetch_rows, gt_pdf_url
from lemely.io.safe_fetch import FetchFailed, FetchRefused
from lemely.io.threshold_pdf import ParsedComponent, ParsedOption
from lemely.reference_admin import limits
from lemely.reference_admin.automations.staging import Fenced, stage_drafts
from lemely.reference_admin.automations.types import LogLine, StepResult
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.gate import reference_writable
from lemely.reference_admin.sources.thresholds import DATASET, component_key, plan_session
from lemely.runtime.config import load_settings
from lemely.runtime.errors import LemelyError
from lemely.runtime.sandbox import EXTRACTION_WORKER, SandboxBusy

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.automations.types import JobContext, JobId
    from lemely.reference_admin.sources.thresholds import SessionPlan

SOURCE_CODE: Final = "grade_thresholds"
PARSE_TARGET: Final = "lemely.io.threshold_pdf.parse_threshold_pdf"
#: Calendar years, the current one included, in which a missing row is worth a document.
WINDOW_YEARS: Final = 3
#: A document tried this recently is not tried again when the try failed or its drafts wait.
RETRY_AFTER: Final = timedelta(days=7)
#: How long staging may wait for a lock (``staging.py``'s ``SET LOCAL lock_timeout``).
STAGING_LOCK_SECONDS: Final = 5.0
#: Seconds kept back from the fetch and the parse for staging: its lock wait and its work.
STAGE_RESERVE_SECONDS: Final = STAGING_LOCK_SECONDS + 2.0
#: The document's fetch is not started with less than this for it.
MIN_FETCH_SECONDS: Final = 5.0
#: The parse is not started with less than this.
MIN_PARSE_SECONDS: Final = 2.0
PARSE_TIMEOUT_SECONDS: Final = 20.0
LOCK_TIMEOUT_SECONDS: Final = 5.0
#: Steps a session waits for a step with time for its parse before it is drafted unverified.
MAX_DEFERRALS: Final = 3
_LOG_LINES: Final = 40  # dropped/unverified lines per step; the rest are counted

_RUN: Final = "run"
_COUNTS: Final = "counts"
_TRIES: Final = "tries"

#: What a ciegt listing that cannot be read raises.
_LISTING_ERRORS = (LemelyError, KeyError, IndexError, TypeError, ValueError)


def _session_id(subject: str, month: SessionMonth, year: int) -> str:
    return f"{subject}:{month.value}:{year}"


def _label(key: dict[str, JsonValue]) -> str:
    return (
        f"{key['subjectCode']} {key['sessionMonth']} {key['sessionYear']} "
        f"P{key['paperNumber']} V{key['paperVariant']}"
    )


def _row_json(row: ComponentRow) -> list[JsonValue]:
    thresholds = cast("dict[str, JsonValue]", dict(row.thresholds))
    return [row.paper_number, row.paper_variant, row.max_mark, thresholds, row.source_url]


def _row(subject: str, month: SessionMonth, year: int, data: list[JsonValue]) -> ComponentRow:
    paper, variant, maximum, thresholds, source_url = data
    return ComponentRow(
        subject_code=subject,
        session_month=month,
        session_year=year,
        paper_number=cast("int", paper),
        paper_variant=cast("int", variant),
        max_mark=cast("int", maximum),
        thresholds=dict(cast("dict[str, int]", thresholds)),
        source_url=cast("str", source_url),
    )


def _live(
    session: Session, subject: str, *, month: SessionMonth | None = None, year: int | None = None
) -> dict[tuple[SessionMonth, int, int, int], ComponentThreshold]:
    query = sa.select(ComponentThreshold).where(
        ComponentThreshold.board == ExamBoard.caie, ComponentThreshold.subject_code == subject
    )
    if month is not None:
        query = query.where(
            ComponentThreshold.session_month == month, ComponentThreshold.session_year == year
        )
    return {
        (r.session_month, r.session_year, r.paper_number, r.paper_variant): r
        for r in session.scalars(query)
    }


#: Cambridge subjects listed even while inactive: Mathematics, Biology, Chemistry and Physics,
#: whose boundaries are being loaded back to 2016 ahead of their switch-on. Only drafts are
#: staged, so nothing reaches students until an admin publishes them and turns the subject on.
#: Pearson subjects are not here: ciegt lists Cambridge only, and their boundaries come from
#: Pearson's PDFs through the console import.
PREPARED_SUBJECTS: Final = frozenset({"0580", "0610", "0620", "0625"})


def _subjects(session: Session) -> list[str]:
    query = (
        sa.select(Subject.code)
        .where(
            Subject.board == ExamBoard.caie,
            # A prepared subject is listed whatever its row says: its ciegt route comes from its
            # profile (ciegt_qualification), and a row made by paper ingestion has no level yet.
            sa.or_(
                sa.and_(
                    Subject.active.is_(True),
                    Subject.qualification_level.in_(
                        [QualificationLevel.igcse, QualificationLevel.o_level]
                    ),
                ),
                Subject.code.in_(sorted(PREPARED_SUBJECTS)),
            ),
        )
        .order_by(Subject.code)
    )
    return list(session.scalars(query))


def _all_pending(session: Session, keys: Sequence[str]) -> bool:
    waiting = session.scalar(
        sa.select(sa.func.count())
        .select_from(ReferenceDraft)
        .where(
            ReferenceDraft.dataset == DATASET,
            ReferenceDraft.status == "pending",
            ReferenceDraft.key_id.in_(keys),
        )
    )
    return waiting == len(set(keys))


def _needed(row: ComponentRow, live: ComponentThreshold | None, *, recent: bool) -> bool:
    """Whether this ciegt row asks for its session's document."""
    if live is None:
        return recent
    if not live.verified:
        return True
    # A verified row keeps only the grades the document prints: compare those, and the
    # maximum mark, which a correction may change alone.
    return recent and (
        row.max_mark != live.max_mark
        or any(row.thresholds.get(g, v) != v for g, v in live.thresholds.items())
    )


def _parsed(value: object) -> tuple[list[ParsedComponent], list[ParsedOption]] | None:
    """The worker's answer when it has the parser's shape, else ``None``."""
    if not (isinstance(value, tuple) and len(value) == 2):
        return None
    components, options = value
    if not (isinstance(components, list) and isinstance(options, list)):
        return None
    if not all(isinstance(c, ParsedComponent) for c in components):
        return None
    if not all(isinstance(o, ParsedOption) for o in options):
        return None
    return components, options


class ThresholdsJob:
    id: JobId = "thresholds"

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        if not reference_writable(load_settings(), os.environ.get("K_SERVICE")):
            raise Fenced("edit_in_staging")
        prior: dict[str, JsonValue] = {k: v for k, v in cursor.items() if k != _RUN}
        run = cursor.get(_RUN)
        if not isinstance(run, dict):
            with ctx.sm() as session:
                subjects = _subjects(session)
            run = {"subjects": cast("list[JsonValue]", subjects), "queue": []}
        queue = cast("list[dict[str, JsonValue]]", run["queue"])
        subjects = cast("list[str]", run["subjects"])
        if queue:
            return self._document(ctx, prior, run)
        if subjects:
            return self._list(ctx, prior, run)
        return _done(prior, ctx.now, [LogLine("ok", "nothing_new", "Nothing new")])

    def _list(
        self, ctx: JobContext, prior: dict[str, JsonValue], run: dict[str, JsonValue]
    ) -> StepResult:
        """List one subject on ciegt and queue the sessions worth a document."""
        subjects = cast("list[str]", run["subjects"])
        subject, rest = subjects[0], subjects[1:]
        nxt: dict[str, JsonValue] = {**run, "subjects": cast("list[JsonValue]", rest)}

        def get(url: str) -> bytes:
            return ctx.fetch.get(
                url, max_bytes=limits.FETCH_JSON_MAX_BYTES, accept="application/json"
            )

        try:
            rows = fetch_rows(subject, qualification=ciegt_qualification(subject), fetch=get)
        except _LISTING_ERRORS as exc:
            code = exc.code if isinstance(exc, FetchFailed) else type(exc).__name__
            line = LogLine("warning", "listing_failed", f"{subject}: ciegt unreadable ({code})")
            return _next(prior, nxt, ctx.now, [line], needs_review=1)

        counts = dict(cast("dict[str, int]", prior.get(_COUNTS) or {}))
        before = counts.get(subject)
        # Alerted once per drop: the new count becomes the baseline, and the alert stays open
        # until a person resolves it.
        shrank = (not rows and before != 0) or (before is not None and len(rows) * 2 < before)
        counts[subject] = len(rows)
        prior = {**prior, _COUNTS: cast("dict[str, JsonValue]", counts)}
        if shrank:
            line = LogLine(
                "warning",
                "source_shrank",
                f"{subject}: ciegt lists {len(rows)} rows, last listed {before or 0}; "
                "nothing staged this run",
            )
            return _next(prior, nxt, ctx.now, [line], needs_review=1)

        by_session: dict[tuple[SessionMonth, int], list[ComponentRow]] = {}
        for row in rows:
            by_session.setdefault((row.session_month, row.session_year), []).append(row)
        tries = cast("dict[str, dict[str, JsonValue]]", prior.get(_TRIES) or {})
        queue = list(cast("list[dict[str, JsonValue]]", run["queue"]))
        queued = len(queue)
        oldest = ctx.now.year - WINDOW_YEARS + 1
        with ctx.sm() as session:
            live = _live(session, subject)
            for (month, year), session_rows in sorted(
                by_session.items(), key=lambda item: (-item[0][1], item[0][0].value)
            ):
                recent = year >= oldest
                needed = [
                    key_id(component_key(r))
                    for r in session_rows
                    if _needed(
                        r,
                        live.get((month, year, r.paper_number, r.paper_variant)),
                        recent=recent,
                    )
                ]
                if not needed:
                    continue
                last = tries.get(_session_id(subject, month, year))
                if (
                    last is not None
                    and ctx.now - datetime.fromisoformat(cast("str", last["at"])) < RETRY_AFTER
                    and (last.get("failed") or _all_pending(session, needed))
                ):
                    continue
                queue.append(
                    {
                        "subject": subject,
                        "month": month.value,
                        "year": year,
                        "rows": [_row_json(r) for r in session_rows],
                        "deferred": 0,
                    }
                )
        nxt["queue"] = cast("list[JsonValue]", queue)
        line = LogLine(
            "ok",
            "listed",
            f"{subject}: {len(rows)} ciegt rows, {len(queue) - queued} sessions to check",
        )
        return _next(prior, nxt, ctx.now, [line])

    def _document(
        self, ctx: JobContext, prior: dict[str, JsonValue], run: dict[str, JsonValue]
    ) -> StepResult:
        """Check one queued session against its document and stage its drafts."""
        queue = cast("list[dict[str, JsonValue]]", run["queue"])
        entry, rest = queue[0], queue[1:]
        subject = cast("str", entry["subject"])
        month = SessionMonth(entry["month"])
        year = cast("int", entry["year"])
        rows = [_row(subject, month, year, d) for d in cast("list[list[JsonValue]]", entry["rows"])]
        url = gt_pdf_url(subject, month, year)
        name = f"{subject} {month.value} {year}"
        nxt: dict[str, JsonValue] = {**run, "queue": cast("list[JsonValue]", rest)}
        deferred = cast("int", entry.get("deferred", 0))

        def defer() -> StepResult | None:
            if deferred >= MAX_DEFERRALS:
                return None
            later: dict[str, JsonValue] = {
                **run,
                "queue": [{**entry, "deferred": deferred + 1}, *rest],
            }
            line = LogLine("warning", "step_budget", f"{name}: too little step left to parse")
            return StepResult({**prior, _RUN: later}, [line], done=False)

        log: list[LogLine] = []
        parsed: tuple[list[ParsedComponent], list[ParsedOption]] | None = None
        failed = True
        left = ctx.deadline - time.monotonic()
        if left < STAGE_RESERVE_SECONDS + MIN_FETCH_SECONDS + MIN_PARSE_SECONDS:
            result = defer()
            if result is not None:
                return result
            parsed = ([], [])
            log.append(LogLine("warning", "pdf_unreadable", f"{name}: no step left to parse"))
        else:
            try:
                body = ctx.fetch.get(
                    url,
                    max_bytes=limits.FETCH_PDF_MAX_BYTES,
                    accept="application/pdf",
                    timeout=left - STAGE_RESERVE_SECONDS - MIN_PARSE_SECONDS,
                )
            except (FetchFailed, FetchRefused) as exc:
                code = exc.code if isinstance(exc, FetchFailed) else "refused"
                log.append(LogLine("warning", "pdf_failed", f"{name}: document {code}"))
            else:
                budget = ctx.deadline - time.monotonic() - STAGE_RESERVE_SECONDS
                lock = min(LOCK_TIMEOUT_SECONDS, budget / 4)
                timeout = min(PARSE_TIMEOUT_SECONDS, budget - lock)
                if timeout < MIN_PARSE_SECONDS:
                    result = defer()
                    if result is not None:
                        return result
                    parsed = ([], [])
                    log.append(
                        LogLine("warning", "pdf_unreadable", f"{name}: no step left to parse")
                    )
                else:
                    parsed, failed = self._parse(body, timeout, lock), False
                    if parsed is None:
                        parsed, failed = ([], []), True
                        log.append(LogLine("warning", "pdf_unreadable", f"{name}: unreadable"))

        plan = plan_session(subject, rows, parsed)
        log += _listing(plan)
        # Staging refuses an unverified row over a verified one against live under the
        # reference lock; the live rows read once it is done name the rows that were kept.
        staged = stage_drafts(
            ctx.sm, lease=ctx.lease, candidates=plan.drafts, source_code=SOURCE_CODE
        )
        with ctx.sm() as session:
            kept = _kept_verified(plan, _live(session, subject, month=month, year=year))
        log += [
            LogLine("ok", "kept_verified", f"{_label(key)}: live verified row kept") for key in kept
        ]
        found = len(plan.drafts) - len(kept)
        skipped = sum(staged.skipped.values())
        log.append(
            LogLine(
                "ok",
                "thresholds_staged",
                f"{name}: {staged.created} new, {staged.replaced} replaced, {skipped} skipped",
            )
        )
        review = len(staged.invalid)
        if staged.invalid:
            log.append(
                LogLine("warning", "draft_invalid", f"{name}: {review} drafts failed validation")
            )
        if staged.full:
            log.append(LogLine("warning", "draft_limit", "Draft limit reached; next run continues"))
            return StepResult(prior, log, done=True, needs_review=review + 1, found=found)
        tries = dict(cast("dict[str, JsonValue]", prior.get(_TRIES) or {}))
        tries[_session_id(subject, month, year)] = {"at": ctx.now.isoformat(), "failed": failed}
        prior = {**prior, _TRIES: tries}
        return _next(prior, nxt, ctx.now, log, needs_review=review, found=found)

    @staticmethod
    def _parse(
        body: bytes, timeout: float, lock: float
    ) -> tuple[list[ParsedComponent], list[ParsedOption]] | None:
        """The document's reading from the sandbox; ``None`` when it could not be read."""
        try:
            value = EXTRACTION_WORKER.call(
                PARSE_TARGET, body, timeout=timeout, result_type=tuple, lock_timeout=lock
            )
        except SandboxBusy:
            raise  # not a failure: the runner asks this step again
        except LemelyError:  # SandboxFailure, or the parser's own refusal
            return None
        return _parsed(value)


def _kept_verified(
    plan: SessionPlan, live: dict[tuple[SessionMonth, int, int, int], ComponentThreshold]
) -> list[dict[str, JsonValue]]:
    """The keys of the plan's unverified rows that live holds verified."""
    kept: list[dict[str, JsonValue]] = []
    for candidate in plan.drafts:
        key = candidate.change.key
        payload = candidate.change.payload or {}
        if key["kind"] == "component" and payload.get("verified") is False:
            row = live.get(
                (
                    SessionMonth(key["sessionMonth"]),
                    cast("int", key["sessionYear"]),
                    cast("int", key["paperNumber"]),
                    cast("int", key["paperVariant"]),
                )
            )
            if row is not None and row.verified:
                kept.append(key)
    return kept


def _listing(plan: SessionPlan) -> list[LogLine]:
    """Every grade left out and every row left unverified, with its reason."""
    lines = [
        LogLine("ok", "grade_dropped", f"{_label(d.key)}: grade {d.grade} left out, {d.reason}")
        for d in plan.dropped
    ] + [
        LogLine("warning", "unverified", f"{_label(u.key)}: unverified, {u.reason}")
        for u in plan.unverified
    ]
    if len(lines) > _LOG_LINES:
        more = len(lines) - _LOG_LINES
        lines = [*lines[:_LOG_LINES], LogLine("ok", "listing_more", f"{more} more listed")]
    return lines


def _next(
    prior: dict[str, JsonValue],
    run: dict[str, JsonValue],
    now: datetime,
    log: list[LogLine],
    *,
    needs_review: int = 0,
    found: int = 0,
) -> StepResult:
    if run["queue"] or run["subjects"]:
        return StepResult(
            {**prior, _RUN: run}, log, done=False, needs_review=needs_review, found=found
        )
    return _done(prior, now, log, needs_review=needs_review, found=found)


def _done(
    prior: dict[str, JsonValue],
    now: datetime,
    log: list[LogLine],
    *,
    needs_review: int = 0,
    found: int = 0,
) -> StepResult:
    """The run's last step: tries older than a week mean nothing and are dropped."""
    tries = cast("dict[str, dict[str, JsonValue]]", prior.get(_TRIES) or {})
    fresh = {
        k: cast("JsonValue", v)
        for k, v in tries.items()
        if now - datetime.fromisoformat(cast("str", v["at"])) < RETRY_AFTER
    }
    final = {**prior, _TRIES: fresh} if _TRIES in prior else prior
    return StepResult(final, log, done=True, needs_review=needs_review, found=found)
