"""The exam-timetable automation (phase 4 plan, Task 7): Cambridge's zone timetables as drafts.

A run reads Cambridge's exam-timetables index. Only links in the published layout count
(:func:`~lemely.io.timetable_pdf.find_timetables`); an index with none is logged
``index_changed`` for review (a high alert, raised by the runner), and an unreadable index
``index_failed``. Links to a session already over are skipped.

Each remaining link takes one step. Its PDF is fetched; one whose SHA-256 is the one the job
last accepted is not parsed again. Any other is parsed in
:data:`~lemely.runtime.sandbox.EXTRACTION_WORKER`, never here, within what is left of the step,
and drafted from only when every rule of
:func:`~lemely.reference_admin.sources.timetable.accept_timetable` holds (A15). A rejected or
unreadable document drafts nothing, keeps the digest last accepted and is logged for review with
its link and reason codes; the document's own text is never logged. A live row the document no
longer lists is logged and kept: nothing is deleted. Drafts leave start times, and durations the
document does not print, as they are live (the staging merge keeps what a source did not read).

The document prints AM or PM, never a clock time: a live start time outside the printed half-day,
or on a date the document moved, is not drafted over but logged ``session_changed`` for a person
to set; no time is kept on a changed row or made up. A component the zone's last accepted
document listed and this one does not, or a paper another zone of the session prints and this
zone does not, is logged ``component_missing`` once per document: its digest is kept with what
was reported (a withdrawn paper, or one a zone leaves out on purpose, raises nothing more), and a
changed file is checked, and reported, again. Only a start time to settle keeps the old digest,
since a person's fix changes the next read. Values a person moved away from are listed by key
(``draft_rejected``), once. Fetch, parse, staging (its lock wait included) and the look-up of what
staging refused share the step; that look-up stops at the step's deadline and counts the rest.

Accepted gaps: a paper the parser drops the same way from every zone on a first load has nothing
to be compared with and is not reported; zones are compared by paper, not version, so a zone
printing fewer versions of a paper (or two versions of one paper) than another is not reported.

The last step lists components whose date or AM/PM differs between the zones of one session,
from the rows each zone's document was last accepted with; zones legitimately differ, so nothing
is corrected.

:class:`~lemely.runtime.sandbox.SandboxBusy` leaves the step unsaved: it propagates, and the
runner asks the same step again without spending an attempt.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from collections import Counter
from datetime import date
from typing import TYPE_CHECKING, Final, cast

import sqlalchemy as sa

from lemely.db.models import ExamDate, Subject, SyllabusPaper
from lemely.db.models.enums import ExamBoard, SessionMonth
from lemely.io.safe_fetch import FetchFailed, FetchRefused
from lemely.io.timetable_pdf import (
    EXTRACT_AND_PARSE_TARGET,
    INDEX_URL,
    ParsedTimetable,
    TimetableLink,
    TimetableRow,
    find_timetables,
)
from lemely.reference_admin import limits
from lemely.reference_admin.automations.staging import Fenced, decide, stage_drafts
from lemely.reference_admin.automations.types import LogLine, StepResult
from lemely.reference_admin.gate import reference_writable
from lemely.reference_admin.sources.timetable import accept_timetable, is_past, zone_differences
from lemely.runtime.config import load_settings
from lemely.runtime.errors import LemelyError
from lemely.runtime.sandbox import EXTRACTION_WORKER, SandboxBusy

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.io.timetable_pdf import Session as HalfDay
    from lemely.reference_admin.automations.types import Candidate, JobContext, JobId

SOURCE_CODE: Final = "cambridge_timetable"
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
#: Steps a document waits for a step with time for its parse before it is given up for review.
MAX_DEFERRALS: Final = 3
_LOG_LINES: Final = 40  # disappeared-row lines per document; the rest are counted

_RUN: Final = "run"
_ACCEPTED: Final = "accepted"
_ABSENT: Final = "absent"  # [code, variant] reported missing against the zone's last document
_LACKING: Final = "lacking"  # papers reported missing against the session's other zones
_CLOCK = re.compile(r"(\d{1,2}):\d{2}(?::\d{2})?")


def _link_json(link: TimetableLink) -> dict[str, JsonValue]:
    return {
        "url": link.url,
        "month": link.session_month.value,
        "year": link.session_year,
        "zone": link.zone,
        "deferred": 0,
    }


def _link(data: Mapping[str, JsonValue]) -> TimetableLink:
    return TimetableLink(
        url=cast("str", data["url"]),
        session_month=SessionMonth(data["month"]),
        session_year=cast("int", data["year"]),
        zone=cast("str", data["zone"]),
    )


def _row_json(row: TimetableRow) -> list[JsonValue]:
    return [
        row.subject_code,
        row.paper_number,
        row.paper_variant,
        row.exam_date.isoformat(),
        row.session,
        row.duration_minutes,
    ]


def _row(data: Sequence[JsonValue]) -> TimetableRow:
    code, number, variant, day, session, duration = data
    return TimetableRow(
        subject_code=cast("str", code),
        paper_number=cast("int", number),
        paper_variant=cast("str", variant),
        exam_date=date.fromisoformat(cast("str", day)),
        session=cast("HalfDay", session),
        duration_minutes=cast("int | None", duration),
    )


def _known_papers(session: Session) -> dict[str, frozenset[int]]:
    """The catalogue's papers of every active CAIE syllabus."""
    query = (
        sa.select(SyllabusPaper.subject_code, SyllabusPaper.paper_number)
        .join(Subject, Subject.code == SyllabusPaper.subject_code)
        .where(
            SyllabusPaper.board == ExamBoard.caie,
            Subject.board == ExamBoard.caie,
            Subject.active.is_(True),
        )
    )
    papers: dict[str, set[int]] = {}
    for code, number in session.execute(query):
        papers.setdefault(code, set()).add(number)
    return {code: frozenset(numbers) for code, numbers in papers.items()}


def _live_dates(
    session: Session, link: TimetableLink, codes: Sequence[str]
) -> dict[tuple[str, str], tuple[date, str | None]]:
    """Live date and start time of each component of the link's session and zone."""
    query = sa.select(
        ExamDate.subject_code, ExamDate.paper_variant, ExamDate.exam_date, ExamDate.starts_at_local
    ).where(
        ExamDate.session_month == link.session_month,
        ExamDate.session_year == link.session_year,
        ExamDate.zone == link.zone,
        ExamDate.subject_code.in_(codes),
    )
    return {(c, v): (day, starts) for c, v, day, starts in session.execute(query)}


def _half_day(starts: str) -> str | None:
    """``AM`` before noon, else ``PM``; ``None`` for a start time that cannot be read."""
    match = _CLOCK.fullmatch(starts.strip())
    if match is None or int(match.group(1)) > 23:
        return None
    return "AM" if int(match.group(1)) < 12 else "PM"


def _session_changes(
    rows: Sequence[TimetableRow], live: Mapping[tuple[str, str], tuple[date, str | None]]
) -> dict[tuple[str, str], str]:
    """Components whose live start time the document no longer bears out, with why.

    The document prints AM or PM, never a clock time, so a live start time outside the printed
    half-day, or on a date the document moved, can be neither kept nor replaced: a person sets
    it. A start time is official or absent, never made up.
    """
    changes: dict[tuple[str, str], str] = {}
    for row in rows:
        slot = (row.subject_code, row.paper_variant)
        if slot not in live:
            continue
        day, starts = live[slot]
        if starts is None:
            continue
        printed = f"{row.exam_date.isoformat()} {row.session}"
        if day != row.exam_date:
            changes[slot] = f"printed {printed}, live {day.isoformat()} at {starts}; date moved"
        elif _half_day(starts) != row.session:
            changes[slot] = f"printed {printed}, live start {starts}; half-day differs"
    return changes


def _missing_since(
    rows: Sequence[TimetableRow], record: Mapping[str, JsonValue] | None
) -> list[str]:
    """Components the zone's last accepted document listed, or lacked, and this one does not."""
    if record is None:
        return []
    before = {(r[0], r[2]) for r in cast("list[list[JsonValue]]", record["rows"])}
    before |= {(r[0], r[1]) for r in cast("list[list[JsonValue]]", record.get(_ABSENT) or [])}
    now = {(r.subject_code, r.paper_variant) for r in rows}
    return sorted(f"{code}/{variant}" for code, variant in before - now)


def _missing_by_zone(zones: Mapping[str, Sequence[TimetableRow]]) -> dict[str, list[str]]:
    """Per zone, the papers of the session another zone lists and this zone does not."""
    papers = {
        zone: {(r.subject_code, r.paper_number) for r in rows} for zone, rows in zones.items()
    }
    every = set().union(*papers.values()) if papers else set()
    missing = {
        zone: sorted(f"{code} paper {number}" for code, number in every - held)
        for zone, held in papers.items()
    }
    return {zone: lines for zone, lines in missing.items() if lines}


def _refused(
    ctx: JobContext, candidates: Sequence[Candidate], count: int
) -> tuple[list[Candidate], int]:
    """The ``count`` candidates staging refused as values a person moved away from (D19).

    Looked up one by one until all are found or the step's deadline passes; returns those
    found and how many were not.
    """
    found: list[Candidate] = []
    with ctx.sm() as session:
        for candidate in candidates:
            if len(found) == count:
                break
            if time.monotonic() >= ctx.deadline:
                break
            if decide(session, candidate, lease=ctx.lease) == "skip_rejected":
                found.append(candidate)
    return found, count - len(found)


def _slot(candidate: Candidate) -> tuple[str, str]:
    key = candidate.change.key
    return cast("str", key["subjectCode"]), cast("str", key["paperVariant"])


class TimetableJob:
    id: JobId = "timetable"

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        if not reference_writable(load_settings(), os.environ.get("K_SERVICE")):
            raise Fenced("edit_in_staging")
        prior: dict[str, JsonValue] = {k: v for k, v in cursor.items() if k != _RUN}
        run = cursor.get(_RUN)
        if not isinstance(run, dict):
            return self._index(ctx, prior)
        return self._document(ctx, prior, run)

    def _index(self, ctx: JobContext, prior: dict[str, JsonValue]) -> StepResult:
        """Read the index and queue the timetables of sessions not yet over."""
        try:
            html = ctx.fetch.get(
                INDEX_URL, max_bytes=limits.FETCH_HTML_MAX_BYTES, accept="text/html"
            )
        except (FetchFailed, FetchRefused) as exc:
            code = exc.code if isinstance(exc, FetchFailed) else "refused"
            line = LogLine("warning", "index_failed", f"The timetable index is unreadable ({code})")
            return StepResult(prior, [line], done=True, needs_review=1)
        links = find_timetables(html)
        if not links:
            line = LogLine(
                "warning", "index_changed", "The timetable index lists no timetable link it knows"
            )
            return StepResult(prior, [line], done=True, needs_review=1)
        today = ctx.now.date()
        current = [link for link in links if not is_past(link, today)]
        line = LogLine(
            "ok",
            "listed",
            f"{len(links)} timetables listed, {len(links) - len(current)} of past sessions",
        )
        run: dict[str, JsonValue] = {
            "queue": [_link_json(link) for link in current],
            "listed": [link.url for link in current],
        }
        return _next(prior, run, ctx.now.date(), [line])

    def _document(
        self, ctx: JobContext, prior: dict[str, JsonValue], run: dict[str, JsonValue]
    ) -> StepResult:
        """Check one timetable and stage its drafts when every rule holds."""
        queue = cast("list[dict[str, JsonValue]]", run["queue"])
        entry, rest = queue[0], queue[1:]
        link = _link(entry)
        nxt: dict[str, JsonValue] = {**run, "queue": cast("list[JsonValue]", rest)}
        today = ctx.now.date()
        deferred = cast("int", entry.get("deferred", 0))

        def defer_or_give_up() -> StepResult:
            if deferred < MAX_DEFERRALS:
                later: dict[str, JsonValue] = {
                    **run,
                    "queue": [{**entry, "deferred": deferred + 1}, *rest],
                }
                line = LogLine("warning", "step_budget", f"{link.url}: too little step left")
                return StepResult({**prior, _RUN: later}, [line], done=False)
            line = LogLine("warning", "pdf_unreadable", f"{link.url}: no step left to parse")
            return _next(prior, nxt, today, [line], needs_review=1)

        left = ctx.deadline - time.monotonic()
        if left < STAGE_RESERVE_SECONDS + MIN_FETCH_SECONDS + MIN_PARSE_SECONDS:
            return defer_or_give_up()
        try:
            body = ctx.fetch.get(
                link.url,
                max_bytes=limits.FETCH_PDF_MAX_BYTES,
                accept="application/pdf",
                timeout=left - STAGE_RESERVE_SECONDS - MIN_PARSE_SECONDS,
            )
        except (FetchFailed, FetchRefused) as exc:
            code = exc.code if isinstance(exc, FetchFailed) else "refused"
            line = LogLine("warning", "pdf_failed", f"{link.url}: document {code}")
            return _next(prior, nxt, today, [line], needs_review=1)
        digest = hashlib.sha256(body).hexdigest()
        accepted = dict(cast("dict[str, dict[str, JsonValue]]", prior.get(_ACCEPTED) or {}))
        if accepted.get(link.url, {}).get("sha256") == digest:
            line = LogLine("ok", "unchanged", f"{link.url}: unchanged")
            return _next(prior, nxt, today, [line])

        budget = ctx.deadline - time.monotonic() - STAGE_RESERVE_SECONDS
        lock = min(LOCK_TIMEOUT_SECONDS, budget / 4)
        timeout = min(PARSE_TIMEOUT_SECONDS, budget - lock)
        if timeout < MIN_PARSE_SECONDS:
            return defer_or_give_up()
        try:
            parsed = EXTRACTION_WORKER.call(
                EXTRACT_AND_PARSE_TARGET,
                body,
                timeout=timeout,
                result_type=ParsedTimetable,
                lock_timeout=lock,
            )
        except SandboxBusy:
            raise  # not a failure: the runner asks this step again
        except LemelyError as exc:  # SandboxFailure, or the parser's own refusal
            line = LogLine(
                "warning", "pdf_unreadable", f"{link.url}: unreadable ({type(exc).__name__})"
            )
            return _next(prior, nxt, today, [line], needs_review=1)

        with ctx.sm() as session:
            known = _known_papers(session)
        verdict = accept_timetable(link, parsed, known)
        if verdict.reasons:
            # Codes and syllabus codes only: a problem's detail can quote the document's lines.
            counted = Counter(
                f"{p.code} ({p.subject_code})" if p.subject_code else p.code
                for p in verdict.reasons
            )
            reasons = ", ".join(
                f"{what} x{n}" if n > 1 else what for what, n in sorted(counted.items())
            )
            line = LogLine("warning", "timetable_rejected", f"{link.url}: rejected, {reasons}")
            return _next(prior, nxt, today, [line], needs_review=1)

        rows = [r for r in parsed.rows if r.subject_code in known]
        with ctx.sm() as session:
            live = _live_dates(session, link, sorted(known))
        drafted = {_slot(c) for c in verdict.candidates}
        gone = sorted(f"{c}/{v}" for c, v in live if (c, v) not in drafted)
        missing = _missing_since(rows, accepted.get(link.url))
        changes = _session_changes(rows, live)
        candidates = [c for c in verdict.candidates if _slot(c) not in changes]
        log = _capped(
            "row_disappeared",
            [f"{label} zone {link.zone}: live, not in {link.url}; kept" for label in gone],
        )
        log += _capped(
            "component_missing",
            [f"{link.url}: {label} is not in zone {link.zone}, as before" for label in missing],
        )
        log += _capped(
            "session_changed",
            [
                f"{c}/{v} zone {link.zone}: {why}; not drafted, a person sets the start time"
                for (c, v), why in sorted(changes.items())
            ],
        )
        staged = stage_drafts(
            ctx.sm, lease=ctx.lease, candidates=candidates, source_code=SOURCE_CODE
        )
        refused, unlisted = _refused(ctx, candidates, staged.skipped.get("skip_rejected", 0))
        rejected = [
            f"{c}/{v} zone {link.zone}: rejected, {link.url} gives a value a person moved"
            " away from; not drafted"
            for c, v in sorted(_slot(r) for r in refused)
        ]
        if unlisted:
            value = "value" if unlisted == 1 else "values"
            rejected.append(
                f"{link.url}: {unlisted} more {value} a person moved away from; not listed"
            )
        log += _capped("draft_rejected", rejected)
        skipped = sum(staged.skipped.values())
        log.append(
            LogLine(
                "ok",
                "dates_staged",
                f"{link.url}: {staged.created} new, {staged.replaced} replaced, {skipped} skipped",
            )
        )
        held = bool(changes)  # the document is read again
        review = sum(map(bool, (gone, missing, changes, rejected)))
        review += len(staged.invalid)
        if staged.invalid:
            log.append(
                LogLine(
                    "warning",
                    "draft_invalid",
                    f"{link.url}: {len(staged.invalid)} drafts failed validation",
                )
            )
        found = len(candidates)
        if staged.full:
            log.append(LogLine("warning", "draft_limit", "Draft limit reached; next run continues"))
            return StepResult(prior, log, done=True, needs_review=review + 1, found=found)
        # An invalid draft or a start time to settle keeps the old digest: the next change,
        # or the next run, reads the document again. A missing component is kept with the
        # digest, so it is reported again only by a changed file.
        if not staged.invalid and not held:
            accepted[link.url] = {
                **{k: v for k, v in _link_json(link).items() if k != "deferred"},
                "sha256": digest,
                "rows": [_row_json(r) for r in rows],
                _ABSENT: cast("list[JsonValue]", [label.split("/") for label in missing]),
            }
            prior = {**prior, _ACCEPTED: cast("dict[str, JsonValue]", accepted)}
        return _next(prior, nxt, today, log, needs_review=review, found=found)


def _next(
    prior: dict[str, JsonValue],
    run: dict[str, JsonValue],
    today: date,
    log: list[LogLine],
    *,
    needs_review: int = 0,
    found: int = 0,
) -> StepResult:
    if run["queue"]:
        return StepResult(
            {**prior, _RUN: run}, log, done=False, needs_review=needs_review, found=found
        )
    return _done(prior, run, today, log, needs_review=needs_review, found=found)


def _done(
    prior: dict[str, JsonValue],
    run: dict[str, JsonValue],
    today: date,
    log: list[LogLine],
    *,
    needs_review: int,
    found: int,
) -> StepResult:
    """The run's last step: compare the zones of each listed session; forget past sessions."""
    accepted = cast("dict[str, dict[str, JsonValue]]", prior.get(_ACCEPTED) or {})
    kept = {url: rec for url, rec in accepted.items() if not is_past(_link(rec), today)}
    listed = set(cast("list[str]", run["listed"]))
    sessions: dict[tuple[str, int], dict[str, list[TimetableRow]]] = {}
    for url, rec in sorted(kept.items()):
        if url in listed:
            zones = sessions.setdefault((cast("str", rec["month"]), cast("int", rec["year"])), {})
            zones[cast("str", rec["zone"])] = [
                _row(r) for r in cast("list[list[JsonValue]]", rec["rows"])
            ]
    log = list(log)
    lacking: list[str] = []
    for (month, year), zones in sorted(sessions.items()):
        log += [LogLine("ok", "zone_differs", line) for line in zone_differences(zones)]
        # A zone lacking a paper another zone of the session prints is reported once per
        # document: what was reported is kept with the digest, which a changed file replaces.
        lacks = _missing_by_zone(zones)
        for zone in sorted(zones):
            url = next(
                u
                for u, rec in kept.items()
                if u in listed and (rec["month"], rec["year"], rec["zone"]) == (month, year, zone)
            )
            papers = lacks.get(zone, [])
            told = set(cast("list[str]", kept[url].get(_LACKING) or []))
            lacking += [f"{url}: {p} is not in zone {zone}" for p in papers if p not in told]
            rec = {k: v for k, v in kept[url].items() if k != _LACKING}
            kept[url] = {**rec, _LACKING: cast("list[JsonValue]", papers)} if papers else rec
    log += _capped("component_missing", lacking)
    needs_review += 1 if lacking else 0
    final = {**prior, _ACCEPTED: cast("dict[str, JsonValue]", kept)}
    return StepResult(final, log, done=True, needs_review=needs_review, found=found)


def _capped(code: str, lines: Sequence[str]) -> list[LogLine]:
    """Warning lines, at most :data:`_LOG_LINES` of them and a count of the rest."""
    log = [LogLine("warning", code, line) for line in lines[:_LOG_LINES]]
    if len(lines) > _LOG_LINES:
        log.append(LogLine("warning", f"{code}_more", f"{len(lines) - _LOG_LINES} more"))
    return log
