"""The link check requests only allowlisted URLs, once each, and calls a link broken slowly."""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import httpx
import pytest
import sqlalchemy as sa

from lemely.db.models.reference_admin import CorpusFile
from lemely.db.models.reference_automation import AutomationRun, SourceLinkCheck
from lemely.io.safe_fetch import SafeFetch
from lemely.reference_admin import deadline as deadline_clock
from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.jobs import link_check
from lemely.reference_admin.automations.staging import Fenced
from lemely.reference_admin.automations.types import JobContext
from tests.reference_admin_db import engine, sm
from tests.test_automation_staging import PRODUCTION, STAGING, _lease, auto

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import StepResult

__all__ = ["auto", "engine", "sm"]  # fixtures used by name

HOST = "pastpapers.papacambridge.com"
T0 = datetime(2026, 12, 1, 6, tzinfo=UTC)
_PRIVATE_HOST = "ciegt.pooruli.com"


class Site:
    """Answers by path: a status, or ``None`` for a connection that fails."""

    def __init__(self) -> None:
        self.answers: dict[str, int | None] = {}
        self.seen: list[tuple[str, str, str]] = []
        self.on_request: Callable[[], None] = lambda: None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.method, request.headers["host"], request.url.path))
        self.on_request()
        status = self.answers.get(request.url.path, 200)
        if status is None:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(status)

    def fetch(self) -> SafeFetch:
        def resolve(host: str) -> list[str]:
            return ["10.0.0.7"] if host == _PRIVATE_HOST else ["93.184.216.34"]

        return SafeFetch(
            transport=httpx.MockTransport(self.handler),
            sleep=lambda _s: None,
            spacing=0,
            total_timeout=2,
            resolve=resolve,
        )


@pytest.fixture
def site(auto: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> Site:
    monkeypatch.setattr(link_check, "load_settings", lambda: STAGING)
    with auto.begin() as session:
        session.execute(
            sa.text(
                "TRUNCATE component_thresholds, option_thresholds, exam_dates, syllabus_papers, "
                "corpus_files, source_link_checks CASCADE"
            )
        )
    return Site()


def _sources(sm: sessionmaker[Session], *urls: str) -> None:
    with sm.begin() as session:
        session.add_all(
            CorpusFile(
                sha256=hashlib.sha256(f"{n}{url}".encode()).hexdigest(),
                kind="other",
                filename="paper.pdf",
                content_type="application/pdf",
                bytes=50,
                origin="test",
                source_url=url,
            )
            for n, url in enumerate(urls)
        )


def _context(sm: sessionmaker[Session], site: Site, now: datetime) -> JobContext:
    """A claimed run that started at ``now`` (the runner claims and steps on one clock)."""
    lease = _lease(sm, "link_check")
    with sm.begin() as session:
        session.execute(
            sa.update(AutomationRun).where(AutomationRun.id == lease.run_id).values(started_at=now)
        )
    return JobContext(
        sm=sm,
        lease=lease,
        fetch=site.fetch(),
        store=cast("CorpusStore", object()),
        now=now,
        deadline=time.monotonic() + 600,  # roomy: a loaded runner must not use up the step budget
    )


def _run(sm: sessionmaker[Session], site: Site, now: datetime = T0) -> list[StepResult]:
    """One whole run at ``now``, saved step by step like the runner does."""
    ctx = _context(sm, site, now)
    job, cursor, results = link_check.LinkCheckJob(), {}, []
    for _ in range(20):
        result = job.step(ctx, cursor)
        results.append(result)
        assert runner.save_step(sm, ctx.lease, result)
        if result.done:
            return results
        ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
        cursor = result.cursor
    pytest.fail("link check did not finish")


def _checks(sm: sessionmaker[Session]) -> dict[str, SourceLinkCheck]:
    with sm() as session:
        return {row.url: row for row in session.scalars(sa.select(SourceLinkCheck))}


def _url(path: str) -> str:
    return f"https://{HOST}{path}"


def test_private_or_unlisted_host_is_never_requested(
    auto: sessionmaker[Session], site: Site
) -> None:
    _sources(
        auto,
        "https://example.com/a.pdf",
        f"http://{HOST}/plain.pdf",
        f"https://{HOST}:8443/port.pdf",
        f"https://user@{HOST}/creds.pdf",
        f"https://{_PRIVATE_HOST}/private.pdf",
        "https://169.254.169.254/latest/meta-data",
    )
    (result,) = _run(auto, site)
    assert site.seen == []
    assert _checks(auto) == {}
    assert "0 links" in result.log[0].message and "6 not checked" in result.log[0].message


def test_one_404_is_not_broken_and_a_second_20h_later_is(
    auto: sessionmaker[Session], site: Site
) -> None:
    _sources(auto, _url("/gone.pdf"))
    site.answers["/gone.pdf"] = 404
    _run(auto, site, T0)
    first = _checks(auto)[_url("/gone.pdf")]
    assert (first.result, first.status, first.first_broken_at) == ("unknown", 404, T0)

    _run(auto, site, T0 + timedelta(hours=19, minutes=59))
    assert _checks(auto)[_url("/gone.pdf")].result == "unknown"

    site.answers["/gone.pdf"] = 410
    results = _run(auto, site, T0 + timedelta(hours=20))
    row = _checks(auto)[_url("/gone.pdf")]
    assert (row.result, row.first_broken_at) == ("broken", T0)
    assert sum(r.needs_review for r in results) == 1
    assert site.seen == [("HEAD", HOST, "/gone.pdf")] * 3


def test_outage_marks_nothing_broken(auto: sessionmaker[Session], site: Site) -> None:
    paths = [f"/p{n:02}.pdf" for n in range(12)]
    _sources(auto, *[_url(p) for p in paths])
    _run(auto, site, T0)  # all ok
    site.seen.clear()
    site.answers.update(dict.fromkeys(paths[:5], None))
    site.answers.update(dict.fromkeys(paths[5:], 503))

    results = _run(auto, site, T0 + timedelta(days=1))

    assert len(site.seen) == link_check.HOST_FAILURES  # the host stops after ten in a row
    assert {row.result for row in _checks(auto).values()} == {"ok"}
    codes = [line.code for r in results for line in r.log]
    assert codes.count("host_stopped") == 1
    assert sum(r.needs_review for r in results) == 0


def test_unknown_answer_keeps_the_earlier_result(auto: sessionmaker[Session], site: Site) -> None:
    _sources(auto, _url("/old.pdf"), _url("/new.pdf"))
    site.answers["/old.pdf"] = 301
    _run(auto, site, T0)
    site.answers.update({"/old.pdf": 403, "/new.pdf": 500})
    _run(auto, site, T0 + timedelta(days=1))
    checks = _checks(auto)
    assert (checks[_url("/old.pdf")].result, checks[_url("/old.pdf")].checked_at) == ("moved", T0)
    assert checks[_url("/new.pdf")].result == "ok"


def test_recovered_link_clears(auto: sessionmaker[Session], site: Site) -> None:
    _sources(auto, _url("/flaky.pdf"))
    site.answers["/flaky.pdf"] = 404
    _run(auto, site, T0)
    _run(auto, site, T0 + timedelta(days=1))
    assert _checks(auto)[_url("/flaky.pdf")].result == "broken"

    site.answers["/flaky.pdf"] = 200
    _run(auto, site, T0 + timedelta(days=2))
    row = _checks(auto)[_url("/flaky.pdf")]
    assert (row.result, row.first_broken_at) == ("ok", None)

    site.answers["/flaky.pdf"] = 404  # a new streak starts from scratch
    _run(auto, site, T0 + timedelta(days=3))
    assert _checks(auto)[_url("/flaky.pdf")].result == "ok"


def test_fragment_and_duplicates_request_once(auto: sessionmaker[Session], site: Site) -> None:
    _sources(auto, _url("/doc.pdf#page=2"), _url("/doc.pdf#page=9"), _url("/doc.pdf"))
    _run(auto, site)
    assert site.seen == [("HEAD", HOST, "/doc.pdf")]
    assert list(_checks(auto)) == [_url("/doc.pdf")]


def test_fifteen_requests_a_step_and_a_fresh_cursor_after(
    auto: sessionmaker[Session], site: Site
) -> None:
    _sources(auto, *[_url(f"/f{n:02}.pdf") for n in range(20)])
    results = _run(auto, site)
    assert [r.found for r in results] == [link_check.HEADS_PER_STEP, 5]
    assert results[-1].cursor == {}
    assert len(site.seen) == 20


def test_staging_gate_runs_before_any_request(
    auto: sessionmaker[Session], site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sources(auto, _url("/a.pdf"))
    ctx = _context(auto, site, T0)
    monkeypatch.setattr(link_check, "load_settings", lambda: PRODUCTION)
    with pytest.raises(Fenced, match="edit_in_staging"):
        link_check.LinkCheckJob().step(ctx, {})
    assert site.seen == []


def test_lost_lease_writes_nothing(auto: sessionmaker[Session], site: Site) -> None:
    _sources(auto, _url("/a.pdf"))
    ctx = _context(auto, site, T0)
    stale = replace(ctx, lease=replace(ctx.lease, token=uuid.uuid4()))
    with pytest.raises(Fenced, match="lease_lost"):
        link_check.LinkCheckJob().step(stale, {})
    assert _checks(auto) == {}
    with auto() as session:
        assert session.get(AutomationRun, ctx.lease.run_id) is not None


def test_replayed_step_still_counts_the_newly_broken_link(
    auto: sessionmaker[Session], site: Site
) -> None:
    """A step whose results committed but whose save was lost reports the same on replay."""
    _sources(auto, _url("/gone.pdf"))
    site.answers["/gone.pdf"] = 404
    _run(auto, site, T0)
    ctx = _context(auto, site, T0 + timedelta(days=1))
    job = link_check.LinkCheckJob()
    job.step(ctx, {})  # results committed, then the lease was lost before save_step
    replayed = job.step(ctx, {})
    assert replayed.done and replayed.needs_review == 1
    assert _checks(auto)[_url("/gone.pdf")].result == "broken"


def test_newly_broken_link_is_counted_once_across_steps(
    auto: sessionmaker[Session], site: Site
) -> None:
    paths = [f"/g{n:02}.pdf" for n in range(20)]
    _sources(auto, *[_url(p) for p in paths])
    site.answers["/g00.pdf"] = 404
    _run(auto, site, T0)
    ctx = _context(auto, site, T0 + timedelta(days=1))
    job = link_check.LinkCheckJob()
    first = job.step(ctx, {})
    assert runner.save_step(auto, ctx.lease, first)
    later = replace(  # each step has its own clock
        ctx,
        now=ctx.now + timedelta(minutes=1),
        lease=replace(ctx.lease, step=ctx.lease.step + 1),
    )
    last = job.step(later, first.cursor)
    assert last.done
    assert [first.needs_review, last.needs_review] == [0, 1]


def test_a_link_broken_before_this_run_and_unanswered_now_is_not_counted(
    auto: sessionmaker[Session], site: Site
) -> None:
    _sources(auto, _url("/gone.pdf"))
    site.answers["/gone.pdf"] = 404
    _run(auto, site, T0)
    _run(auto, site, T0 + timedelta(days=1))
    site.answers["/gone.pdf"] = 503
    (result,) = _run(auto, site, T0 + timedelta(days=2))
    assert _checks(auto)[_url("/gone.pdf")].result == "broken"
    assert result.needs_review == 0


def test_a_success_resets_the_host_failure_streak(auto: sessionmaker[Session], site: Site) -> None:
    paths = [f"/s{n:02}.pdf" for n in range(19)]
    _sources(auto, *[_url(p) for p in paths])
    site.answers.update(dict.fromkeys(paths, 503))
    site.answers[paths[9]] = 200  # nine failures, one success, nine failures
    results = _run(auto, site)
    assert len(site.seen) == 19
    assert "host_stopped" not in [line.code for r in results for line in r.log]


def test_failure_counts_carry_across_steps(auto: sessionmaker[Session], site: Site) -> None:
    paths = [f"/c{n:02}.pdf" for n in range(25)]
    _sources(auto, *[_url(p) for p in paths])
    site.answers.update(dict.fromkeys(paths[10:], 503))  # 5 failures in step 1, 5 in step 2
    results = _run(auto, site)
    assert len(site.seen) == 20  # the host stops at its tenth failure, in step 2
    assert [line.code for line in results[1].log].count("host_stopped") == 1


def test_gate_is_checked_again_inside_the_write(
    auto: sessionmaker[Session], site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sources(auto, _url("/a.pdf"))
    ctx = _context(auto, site, T0)
    site.on_request = lambda: monkeypatch.setattr(link_check, "load_settings", lambda: PRODUCTION)
    with pytest.raises(Fenced, match="edit_in_staging"):
        link_check.LinkCheckJob().step(ctx, {})
    assert len(site.seen) == 1
    assert _checks(auto) == {}


def test_each_request_needs_22_seconds_left(
    auto: sessionmaker[Session], site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sources(auto, _url("/a.pdf"), _url("/b.pdf"))
    clock = [1000.0]
    monkeypatch.setattr(deadline_clock, "now", lambda: clock[0])

    def tick() -> None:
        clock[0] += 9

    site.on_request = tick
    ctx = replace(_context(auto, site, T0), deadline=1030.0)
    result = link_check.LinkCheckJob().step(ctx, {})
    assert (result.found, result.done) == (1, False)  # 21 s left after the first: no second
    assert result.cursor[link_check._AFTER] == _url("/a.pdf")

    site.seen.clear()
    late = replace(ctx, deadline=clock[0] + link_check.HEAD_SECONDS - 0.5)
    result = link_check.LinkCheckJob().step(late, result.cursor)
    assert (site.seen, result.found, result.done) == ([], 0, False)


def test_reads_page_past_200_refused_urls(auto: sessionmaker[Session], site: Site) -> None:
    refused = [f"https://example.com/r{n:03}.pdf" for n in range(link_check._READ + 1)]
    _sources(auto, *refused, _url("/a.pdf"), _url("/b.pdf"))
    results = _run(auto, site)
    assert site.seen == [("HEAD", HOST, "/a.pdf"), ("HEAD", HOST, "/b.pdf")]
    assert [r.done for r in results] == [False, True]
    assert results[0].cursor[link_check._AFTER] == refused[-2]


def test_retry_that_gets_no_answer_still_counts_the_first_attempts_break(
    auto: sessionmaker[Session], site: Site
) -> None:
    """The first attempt committed a break, lost its lease, and the retry timed out."""
    _sources(auto, _url("/gone.pdf"))
    site.answers["/gone.pdf"] = 404
    _run(auto, site, T0)
    ctx = _context(auto, site, T0 + timedelta(days=1))
    job = link_check.LinkCheckJob()
    job.step(ctx, {})  # committed "broken", then the lease was lost before save_step
    site.answers["/gone.pdf"] = 503
    retry = job.step(replace(ctx, now=ctx.now + timedelta(minutes=2)), {})
    assert _checks(auto)[_url("/gone.pdf")].checked_at == ctx.now
    assert retry.done and retry.needs_review == 1
