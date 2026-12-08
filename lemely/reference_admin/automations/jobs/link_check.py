"""The link check (phase 4 plan, Task 9, A16): a HEAD to every allowlisted source URL.

A run walks the distinct ``source_url``s of the tables with a source (the anomaly rules'
``_SOURCES``) in URL order, so one host's links come together, each without its fragment and
each once. A URL :func:`~lemely.io.safe_fetch.check_url` refuses, or whose host resolves to a
non-public address, is never requested and gets no row: it reads "not checked".

At most :data:`HEADS_PER_STEP` requests a step, ``HEAD`` only, through
:class:`~lemely.io.safe_fetch.SafeFetch`. 200 is ``ok``; 301, 302, 307 and 308 are ``moved``;
404 and 410 are ``broken`` only when the streak's first 404 or 410 is at least
:data:`BROKEN_AFTER` old, so a link must fail on two runs that far apart. Anything else
(a timeout, 403, 5xx) is unknown: the earlier result stands. :data:`HOST_FAILURES` unknowns in a
row on one host stop that host for the rest of the run.

The results land in one transaction at the end of the step, under the staging gate and the
run's live lease. A repeated step requests its URLs again and lands the same answers: a 404
streak's first time is kept, never moved forward. The run's needs_review is counted once, from
the stored rows, when it finishes: links found broken since the run row's ``started_at``, so a
step replayed after its results committed still counts them, even when the replay gets no answer
and leaves the first attempt's row. Logs carry counts and host names, never a URL.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from lemely.db.models.reference_automation import AutomationRun, SourceLinkCheck
from lemely.io.safe_fetch import FetchFailed, FetchRefused, check_url
from lemely.reference_admin.anomalies.rules import _SOURCES
from lemely.reference_admin.automations.staging import Fenced, _hold
from lemely.reference_admin.automations.types import LogLine, StepResult
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.gate import reference_writable
from lemely.runtime.config import load_settings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.automations.types import JobContext, JobId

#: Requests per step (plan Task 9).
HEADS_PER_STEP: Final = 15
#: Unknown answers in a row that stop a host for the run.
HOST_FAILURES: Final = 10
#: How old a 404/410 streak must be before the link counts as broken (A16).
BROKEN_AFTER: Final = timedelta(hours=20)
#: What one HEAD may take: SafeFetch's 20 s total plus its 2 s per-host spacing. A request
#: starts only while this much of the step is left.
HEAD_SECONDS: Final = 22.0
_READ: Final = 200  # URLs read per query; refused and stopped ones cost no request
_OK: Final = frozenset({200})
_MOVED: Final = frozenset({301, 302, 307, 308})
_GONE: Final = frozenset({404, 410})
_AFTER: Final = "after"  # the last URL this run has dealt with
_FAILS: Final = "fails"  # host -> unknown answers in a row
_STOPPED: Final = "stopped"  # hosts stopped for this run
#: The run's start comes from the database clock and a check's time from the app's, so a check
#: may read up to this much before the start it follows.
_CLOCK_SKEW: Final = timedelta(minutes=1)

_SOURCE_URLS: Final = " UNION ALL ".join(
    f"SELECT source_url FROM ({sql}) AS s{n}"  # noqa: S608
    for n, (_, sql) in enumerate(_SOURCES)
)
#: The next distinct fragment-less source URLs after ``:after`` (fixed SQL from the rules).
_URLS: Final = sa.text(
    f"SELECT url FROM (SELECT DISTINCT split_part(source_url, '#', 1) AS url FROM ({_SOURCE_URLS}) "  # noqa: S608
    "AS sources WHERE source_url IS NOT NULL) AS urls WHERE url > :after ORDER BY url LIMIT :n"
)


def _gate() -> None:
    if not reference_writable(load_settings(), os.environ.get("K_SERVICE")):
        raise Fenced("edit_in_staging")


@contextmanager
def _fenced(ctx: JobContext) -> Iterator[Session]:
    """A transaction that writes only while staging and the step's live lease hold."""
    with ctx.sm.begin() as session:
        _gate()
        session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
        _hold(session, ctx.lease)
        yield session


class LinkCheckJob:
    id: JobId = "link_check"

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        _gate()
        deadline = Deadline(ctx.deadline)
        after = cursor.get(_AFTER)
        after = after if isinstance(after, str) else ""
        raw_fails = cursor.get(_FAILS)
        fails = (
            {h: n for h, n in (raw_fails or {}).items() if isinstance(n, int)}
            if isinstance(raw_fails, dict)
            else {}
        )
        raw_stopped = cursor.get(_STOPPED)
        stopped = (
            [h for h in raw_stopped if isinstance(h, str)] if isinstance(raw_stopped, list) else []
        )

        with ctx.sm() as session:
            deadline.bound(session)
            urls = list(session.execute(_URLS, {"after": after, "n": _READ}).scalars())

        answers: dict[str, int | None] = {}  # URL -> status, None when no answer came
        refused = skipped = 0
        newly_stopped: list[str] = []
        finished = len(urls) < _READ
        for url in urls:
            try:
                host = check_url(url).host
            except FetchRefused:
                refused += 1
                after = url
                continue
            if host in stopped:
                skipped += 1
                after = url
                continue
            if len(answers) >= HEADS_PER_STEP or deadline.left() < HEAD_SECONDS:
                finished = False
                break
            try:
                status: int | None = ctx.fetch.head(url).status
            except FetchRefused:  # resolved to a non-public address: nothing was sent
                refused += 1
                after = url
                continue
            except FetchFailed:
                status = None
            answers[url] = status
            after = url
            if status in _OK | _MOVED | _GONE:
                fails.pop(host, None)
            else:
                fails[host] = fails.get(host, 0) + 1
                if fails[host] >= HOST_FAILURES:
                    stopped.append(host)
                    newly_stopped.append(host)
                    del fails[host]

        if answers:
            _record(ctx, answers)
        log = [_summary(answers, refused, skipped)]
        log += [
            LogLine(
                "warning",
                "host_stopped",
                f"{h}: {HOST_FAILURES} failures in a row; skipped for this run",
            )
            for h in newly_stopped
        ]
        if finished:
            broken = _broken_this_run(ctx)
            if broken:
                log.append(
                    LogLine(
                        "warning",
                        "links_broken",
                        f"{broken} links broken: not found on two checks "
                        f"{int(BROKEN_AFTER.total_seconds() // 3600)} hours apart",
                    )
                )
            return StepResult({}, log, done=True, needs_review=broken, found=len(answers))
        cursor_out: dict[str, JsonValue] = {
            _AFTER: after,
            _FAILS: dict(fails),
            _STOPPED: list(stopped),
        }
        return StepResult(cursor_out, log, done=False, found=len(answers))


def _broken_this_run(ctx: JobContext) -> int:
    """Links this run found broken, read back from the stored rows."""
    started = (
        sa.select(AutomationRun.started_at)
        .where(AutomationRun.id == ctx.lease.run_id)
        .scalar_subquery()
    )
    with ctx.sm() as session:
        Deadline(ctx.deadline).bound(session)
        return session.execute(
            sa.select(sa.func.count())
            .select_from(SourceLinkCheck)
            .where(
                SourceLinkCheck.result == "broken",
                SourceLinkCheck.checked_at >= started - _CLOCK_SKEW,
            )
        ).scalar_one()


def _record(ctx: JobContext, answers: dict[str, int | None]) -> None:
    """Store the step's answers."""
    with _fenced(ctx) as session:
        prior = {
            row.url: row
            for row in session.scalars(
                sa.select(SourceLinkCheck)
                .where(SourceLinkCheck.url.in_(answers))
                .order_by(SourceLinkCheck.url)
                .with_for_update()
            )
        }
        rows = [
            row
            for url, status in answers.items()
            if (row := _judge(prior.get(url), url, status, ctx.now)) is not None
        ]
        if rows:
            stmt = insert(SourceLinkCheck).values(rows)
            stmt = stmt.on_conflict_do_update(
                index_elements=[SourceLinkCheck.url],
                set_={
                    "result": stmt.excluded.result,
                    "status": stmt.excluded.status,
                    "checked_at": stmt.excluded.checked_at,
                    "first_broken_at": stmt.excluded.first_broken_at,
                },
            )
            session.execute(stmt)


def _judge(
    prior: SourceLinkCheck | None, url: str, status: int | None, now: datetime
) -> dict[str, object] | None:
    """The row ``status`` leaves, or ``None`` to leave the stored one as it is."""
    row: dict[str, object] = {
        "url": url,
        "status": status,
        "checked_at": now,
        "first_broken_at": None,
    }
    if status in _OK:
        return {**row, "result": "ok"}
    if status in _MOVED:
        return {**row, "result": "moved"}
    if status in _GONE:
        first = prior.first_broken_at if prior is not None and prior.first_broken_at else now
        if now - first >= BROKEN_AFTER:
            return {**row, "result": "broken", "first_broken_at": first}
        earlier = prior.result if prior is not None else "unknown"
        return {**row, "result": earlier, "first_broken_at": first}
    if prior is not None:
        return None  # unknown: the earlier result (and any 404 streak) stands
    return {**row, "result": "unknown"}


def _summary(answers: dict[str, int | None], refused: int, skipped: int) -> LogLine:
    statuses = list(answers.values())
    ok = sum(s in _OK for s in statuses)
    moved = sum(s in _MOVED for s in statuses)
    gone = sum(s in _GONE for s in statuses)
    unknown = len(statuses) - ok - moved - gone
    return LogLine(
        "ok",
        "links_checked",
        f"Checked {len(statuses)} links: {ok} ok, {moved} moved, {gone} not found, "
        f"{unknown} unknown; {refused} not checked, "
        f"{skipped} skipped on stopped hosts",
    )
