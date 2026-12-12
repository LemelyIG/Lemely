# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
# mypy: disable-error-code="explicit-any"
# (fakes take any call shape; rows are the shared fixtures' dict[str, Any])
"""The thresholds automation drafts ciegt rows checked against the session's PDF (Task 5).

Every test runs on a throwaway database with a fake fetch and a fake extraction worker:
no network and no PDF parsing.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa

from lemely.db.models.enums import SessionMonth
from lemely.io.ciegt import ciegt_page_url, gt_pdf_url
from lemely.io.safe_fetch import FetchFailed
from lemely.io.threshold_pdf import ParsedComponent, ParsedOption
from lemely.reference_admin.automations import runner, staging
from lemely.reference_admin.automations.jobs import thresholds as job_module
from lemely.reference_admin.automations.jobs.thresholds import ThresholdsJob
from lemely.reference_admin.automations.staging import Fenced
from lemely.reference_admin.automations.types import JobContext
from lemely.reference_admin.changesets import DraftRef, publish
from lemely.reference_admin.errors import AdminError
from lemely.runtime.config import DatabaseSettings, load_settings
from lemely.runtime.sandbox import SandboxBusy, SandboxError, SandboxTimeout
from tests import reference_admin_db
from tests.reference_admin_db import admin, sm
from tests.test_automation_staging import PRODUCTION, STAGING, _drafts, _lease, auto
from tests.test_reference_changesets import _draft, _publish

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import StepResult

NOW = datetime(2026, 12, 5, 9, tzinfo=UTC)
LISTING = f"{ciegt_page_url('0580')}/__data.json"
PDF = gt_pdf_url("0580", SessionMonth.may_june, 2026)
OLD_PDF = gt_pdf_url("0580", SessionMonth.may_june, 2022)
PDF_BYTES = b"%PDF-1.7 fake"
P22 = {"A": 50, "B": 40, "C": 30}
P42 = {"A": 90, "B": 70, "C": 50}


@pytest.fixture(scope="module")
def engine() -> Iterator[sa.Engine]:
    """``reference_admin_db``'s throwaway database, on the server ``LEMELY_DATABASE__URL`` names.

    ``DatabaseSettings()`` alone ignores the environment; ``load_settings()`` honours it.
    """
    url = load_settings().database.url
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reference_admin_db, "DatabaseSettings", lambda: DatabaseSettings(url=url))
        build = cast("Callable[[], Iterator[sa.Engine]]", reference_admin_db.engine.__wrapped__)  # type: ignore[attr-defined]
        yield from build()


@pytest.fixture(autouse=True)
def _staging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_module, "load_settings", lambda: STAGING)
    monkeypatch.setattr(staging, "load_settings", lambda: STAGING)


@pytest.fixture
def db(auto: sessionmaker[Session]) -> sessionmaker[Session]:
    """``auto`` plus 0580 as the only active IGCSE subject (0606 has no level)."""
    with auto.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name, active, qualification_level) "
                "VALUES ('0580', 'Maths', true, 'igcse'), ('0500', 'English', false, 'igcse')"
            )
        )
    return auto


def ciegt(*rows: tuple[str, str, int, dict[str, int]]) -> bytes:
    """A ciegt ``__data.json`` body in the devalue layout the site serves."""
    pool: list[Any] = [{"table": 1}, []]
    for session, component, maximum, grades in rows:
        row: dict[str, int] = {}
        for name, value in {
            "session": session,
            "component": component,
            "max": maximum,
            **grades,
        }.items():
            pool.append(value)
            row[name] = len(pool) - 1
        pool.append(row)
        pool[1].append(len(pool) - 1)
    return json.dumps({"nodes": [{"type": "data", "data": pool}]}).encode()


def listing(p22: dict[str, int] = P22, *, extra: tuple[Any, ...] = ()) -> bytes:
    return ciegt(("M/J 26", "22", 70, p22), ("M/J 26", "42", 130, P42), *extra)


def parsed(
    p22: dict[str, int] = P22, *, with_42: bool = True
) -> tuple[list[ParsedComponent], list[ParsedOption]]:
    components = [ParsedComponent(2, 2, 70, dict(p22))]
    if with_42:
        components.append(ParsedComponent(4, 2, 130, dict(P42)))
    return components, [ParsedOption("AX", [22, 42], 200, {"A*": 160, "A": 140})]


@dataclass
class Clock:
    """A ``time`` stand-in for the job: ``monotonic()`` moves only when told."""

    now: float = 1000.0

    def monotonic(self) -> float:
        return self.now


@dataclass
class Fetch:
    """``takes`` seconds of ``clock`` pass while a URL is fetched."""

    bodies: dict[str, bytes | Exception]
    calls: list[str] = field(default_factory=list)
    timeouts: dict[str, float | None] = field(default_factory=dict)
    clock: Clock | None = None
    takes: dict[str, float] = field(default_factory=dict)

    def get(self, url: str, *, max_bytes: int, accept: str, timeout: float | None = None) -> bytes:
        self.calls.append(url)
        self.timeouts[url] = timeout
        if self.clock is not None:
            self.clock.now += self.takes.get(url, 0.0)
        body = self.bodies[url]
        if isinstance(body, Exception):
            raise body
        assert len(body) <= max_bytes
        return body


@dataclass
class Worker:
    result: object = None
    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def call(
        self,
        target: str,
        *args: object,
        timeout: float,
        result_type: type,
        lock_timeout: float | None = None,
    ) -> object:
        self.calls.append(
            {
                "target": target,
                "args": args,
                "timeout": timeout,
                "lock_timeout": lock_timeout,
                "type": result_type,
            }
        )
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker(result=parsed())
    monkeypatch.setattr(job_module, "EXTRACTION_WORKER", fake)
    return fake


def context(sm: sessionmaker[Session], fetch: Fetch, now: datetime = NOW) -> JobContext:
    return JobContext(
        sm=sm,
        lease=_lease(sm, "thresholds"),
        fetch=cast("SafeFetch", fetch),
        store=cast("CorpusStore", object()),
        now=now,
        deadline=time.monotonic() + 30,
    )


def run(
    sm: sessionmaker[Session],
    fetch: Fetch,
    cursor: dict[str, JsonValue] | None = None,
    now: datetime = NOW,
) -> tuple[StepResult, list[StepResult]]:
    """One whole run, every step saved as the runner would; returns the last and all."""
    ctx = context(sm, fetch, now)
    cursor = cursor or {}
    results = []
    for _ in range(30):
        ctx = replace(ctx, deadline=time.monotonic() + 30)
        result = ThresholdsJob().step(ctx, cursor)
        results.append(result)
        assert runner.save_step(sm, ctx.lease, result)
        if result.done:
            return result, results
        ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
        cursor = result.cursor
    pytest.fail("thresholds job did not finish")


def codes(results: list[StepResult]) -> list[str]:
    return [line.code for result in results for line in result.log]


def messages(results: list[StepResult]) -> list[str]:
    return [line.message for result in results for line in result.log]


def pending(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    return [d["payload"] for d in _drafts(sm) if d["status"] == "pending"]


def by_paper(drafts: list[dict[str, Any]]) -> dict[object, dict[str, Any]]:
    return {d.get("paperNumber", d.get("optionCode")): d for d in drafts}


def live_row(
    sm: sessionmaker[Session],
    paper: int,
    thresholds: dict[str, int],
    *,
    verified: bool = True,
    year: int = 2026,
    maximum: int | None = None,
) -> None:
    maximum = maximum or (70 if paper == 2 else 130)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO component_thresholds (subject_code, session_month, session_year, "
                "paper_number, paper_variant, max_mark, thresholds, verified, source_url) "
                "VALUES ('0580', 'may_june', :y, :p, 2, :m, CAST(:t AS jsonb), :v, :u)"
            ),
            {
                "y": year,
                "p": paper,
                "m": maximum,
                "t": json.dumps(thresholds),
                "v": verified,
                "u": PDF if verified else ciegt_page_url("0580"),
            },
        )


def discard_drafts(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        s.execute(sa.text("UPDATE reference_drafts SET status = 'discarded'"))


def test_new_verified_session_is_drafted_and_not_published(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    last, results = run(db, fetch)
    drafts = by_paper(pending(db))
    assert set(drafts) == {2, 4, "AX"}
    assert drafts[2]["verified"] is True and drafts[2]["sourceUrl"] == PDF
    assert drafts[2]["thresholds"] == P22 and drafts[2]["maxMark"] == 70
    assert drafts["AX"]["sourceUrl"] == PDF and drafts["AX"]["parseIncomplete"] is False
    assert fetch.calls == [LISTING, PDF]  # the inactive subject is never listed
    with db() as s:
        assert s.scalar(sa.text("SELECT count(*) FROM component_thresholds")) == 0
        assert s.scalar(sa.text("SELECT count(*) FROM option_thresholds")) == 0
    assert last.done and "run" not in last.cursor
    assert sum(r.found for r in results) == 3
    assert sum(r.needs_review for r in results) == 0


def test_o_level_subject_is_listed_on_the_o_level_route(
    db: sessionmaker[Session], worker: Worker
) -> None:
    """5070 is an O Level syllabus: ciegt serves it under ``olevel``, not ``igcse``."""
    with db.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name, active, qualification_level) "
                "VALUES ('5070', 'Chemistry', true, 'o_level')"
            )
        )
    o_level = "https://ciegt.pooruli.com/olevel/5070/__data.json"
    pdf_5070 = gt_pdf_url("5070", SessionMonth.may_june, 2026)
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES, o_level: listing(), pdf_5070: PDF_BYTES})
    run(db, fetch)
    assert o_level in fetch.calls and pdf_5070 in fetch.calls
    assert "https://ciegt.pooruli.com/igcse/5070/__data.json" not in fetch.calls
    with db() as s:
        sources = set(
            s.scalars(
                sa.text(
                    "SELECT payload->>'sourceUrl' FROM reference_drafts "
                    "WHERE status = 'pending' AND payload->>'subjectCode' = '5070'"
                )
            )
        )
    assert sources == {pdf_5070}


def test_a_prepared_subject_is_listed_while_inactive(
    db: sessionmaker[Session], worker: Worker
) -> None:
    """0620 ships inactive; its boundaries are drafted ahead of its switch-on, not published.

    Its row has no level (as paper ingestion makes it): the ciegt route comes from its profile.
    """
    with db.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name, active, qualification_level) "
                "VALUES ('0620', 'Chemistry', false, NULL)"
            )
        )
    chem = "https://ciegt.pooruli.com/igcse/0620/__data.json"
    pdf_0620 = gt_pdf_url("0620", SessionMonth.may_june, 2026)
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES, chem: listing(), pdf_0620: PDF_BYTES})
    run(db, fetch)
    assert chem in fetch.calls and pdf_0620 in fetch.calls
    assert "https://ciegt.pooruli.com/igcse/0500/__data.json" not in fetch.calls
    with db() as s:
        assert s.scalar(sa.text("SELECT count(*) FROM component_thresholds")) == 0
        drafted = s.scalar(
            sa.text(
                "SELECT count(*) FROM reference_drafts "
                "WHERE status = 'pending' AND payload->>'subjectCode' = '0620'"
            )
        )
    assert drafted


def test_unverified_row_is_a_draft(db: sessionmaker[Session], worker: Worker) -> None:
    worker.result = parsed(with_42=False)
    _, results = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    draft = by_paper(pending(db))[4]
    assert draft["verified"] is False
    assert draft["sourceUrl"] == ciegt_page_url("0580")
    assert draft["thresholds"] == P42
    line = next(m for m in messages(results) if "not_in_document" in m)
    assert "P4" in line and "V2" in line


def test_changed_value_is_a_draft(db: sessionmaker[Session], worker: Worker) -> None:
    old = {**P22, "A": 49}
    worker.result = parsed(old)
    last, _ = run(db, Fetch({LISTING: listing(old), PDF: PDF_BYTES}))
    discard_drafts(db)  # as if published: live now holds the session, verified
    live_row(db, 2, old)
    live_row(db, 4, P42)
    worker.result = parsed()
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    run(db, fetch, last.cursor, NOW + timedelta(hours=1))
    assert fetch.calls == [LISTING, PDF]  # ciegt changed: the PDF is read again
    drafts = by_paper(pending(db))
    assert set(drafts) == {2, "AX"}  # paper 4 is unchanged; the option is not live
    assert drafts[2]["thresholds"] == P22


def test_outlier_is_a_draft(db: sessionmaker[Session], worker: Worker) -> None:
    odd = {"A": 69, "B": 3, "C": 1}
    worker.result = parsed(odd)
    run(db, Fetch({LISTING: listing(odd), PDF: PDF_BYTES}))
    assert by_paper(pending(db))[2]["thresholds"] == odd


def test_session_waiting_in_drafts_fetches_no_pdf_for_a_week(
    db: sessionmaker[Session], worker: Worker
) -> None:
    last, _ = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    last, _ = run(db, fetch, last.cursor, NOW + timedelta(days=6))
    assert fetch.calls == [LISTING]
    assert len(worker.calls) == 1
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    run(db, fetch, last.cursor, NOW + timedelta(days=8))
    assert fetch.calls == [LISTING, PDF]


def test_discarded_drafts_are_drafted_again_on_the_next_run(
    db: sessionmaker[Session], worker: Worker
) -> None:
    last, _ = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    discard_drafts(db)
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    run(db, fetch, last.cursor, NOW + timedelta(hours=1))
    assert fetch.calls == [LISTING, PDF]
    assert len(pending(db)) == 3


def test_known_sessions_fetch_no_pdf(db: sessionmaker[Session], worker: Worker) -> None:
    live_row(db, 2, P22)
    live_row(db, 4, P42)
    fetch = Fetch({LISTING: listing()})
    last, _ = run(db, fetch)
    assert fetch.calls == [LISTING]
    assert worker.calls == []
    assert pending(db) == []
    assert last.done


def test_404_pdf_is_not_retried_for_a_week(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch({LISTING: listing(), PDF: FetchFailed("http_404", PDF)})
    last, results = run(db, fetch)
    drafts = by_paper(pending(db))
    assert {d["verified"] for d in drafts.values()} == {False}
    assert set(drafts) == {2, 4}  # options come from the document only
    assert "pdf_failed" in codes(results)
    assert worker.calls == []
    discard_drafts(db)  # nothing waits for a person now; the failure alone holds it back
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    last, _ = run(db, fetch, last.cursor, NOW + timedelta(days=6))
    assert fetch.calls == [LISTING]
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    run(db, fetch, last.cursor, NOW + timedelta(days=8))
    assert fetch.calls == [LISTING, PDF]


@pytest.mark.parametrize(
    ("body", "counts"),
    [(b"", {"0580": 5}), ("half", {"0580": 5}), (b"", {})],
    ids=["empty", "half", "empty-first-run"],
)
def test_shrunken_source_stages_nothing(
    db: sessionmaker[Session], worker: Worker, body: object, counts: dict[str, int]
) -> None:
    rows = listing() if body == "half" else ciegt()
    fetch = Fetch({LISTING: rows})
    last, results = run(db, fetch, {"counts": dict(counts)})
    assert pending(db) == []
    assert fetch.calls == [LISTING]
    shrank = [line for r in results for line in r.log if line.code == "source_shrank"]
    assert len(shrank) == 1 and shrank[0].level == "warning"
    assert sum(r.needs_review for r in results) == 1
    # Alerted once; the new count is the baseline, so the next run does not alert again.
    assert last.cursor["counts"] == {"0580": 2 if body == "half" else 0}


def test_a_drop_alerts_once_against_the_count_last_listed(
    db: sessionmaker[Session], worker: Worker
) -> None:
    old = tuple(("M/J 20", c, 70, P22) for c in ("12", "22", "32"))  # outside the window
    last, _ = run(db, Fetch({LISTING: listing(extra=old), PDF: PDF_BYTES}))
    assert last.cursor["counts"] == {"0580": 5}
    fetch = Fetch({LISTING: listing()})
    last, results = run(db, fetch, last.cursor, NOW + timedelta(hours=1))
    assert codes(results).count("source_shrank") == 1
    assert sum(r.needs_review for r in results) == 1
    assert last.cursor["counts"] == {"0580": 2}
    last, results = run(db, Fetch({LISTING: listing()}), last.cursor, NOW + timedelta(hours=2))
    assert "source_shrank" not in codes(results)
    assert sum(r.needs_review for r in results) == 0


@pytest.mark.parametrize("counts", [{"0580": 4}, {"0580": 0}], ids=["half-exactly", "was-empty"])
def test_a_listing_of_half_the_last_count_or_more_is_drafted(
    db: sessionmaker[Session], worker: Worker, counts: dict[str, int]
) -> None:
    last, results = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}), {"counts": dict(counts)})
    assert "source_shrank" not in codes(results)
    assert len(pending(db)) == 3
    assert last.cursor["counts"] == {"0580": 2}


def test_an_empty_listing_after_an_empty_one_does_not_alert_again(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch({LISTING: ciegt()})
    last, results = run(db, fetch, {"counts": {"0580": 0}})
    assert "source_shrank" not in codes(results)
    assert sum(r.needs_review for r in results) == 0
    assert pending(db) == []
    assert last.cursor["counts"] == {"0580": 0}


def test_unreadable_pdf_is_not_retried_for_a_week(
    db: sessionmaker[Session], worker: Worker
) -> None:
    worker.result = "not the parser's shape"
    last, results = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    assert "pdf_unreadable" in codes(results)
    discard_drafts(db)  # nothing waits for a person now; the failure alone holds it back
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    run(db, fetch, last.cursor, NOW + timedelta(days=6))
    assert fetch.calls == [LISTING]


def test_tries_older_than_a_week_are_forgotten(db: sessionmaker[Session], worker: Worker) -> None:
    stale = (NOW - timedelta(days=8)).isoformat()
    cursor: dict[str, JsonValue] = {"tries": {"0580:oct_nov:2025": {"at": stale, "failed": True}}}
    last, _ = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}), cursor)
    tries = cast("dict[str, JsonValue]", last.cursor["tries"])
    assert set(tries) == {"0580:may_june:2026"}


def test_a_verified_row_with_another_max_mark_reads_the_document(
    db: sessionmaker[Session], worker: Worker
) -> None:
    live_row(db, 2, P22, maximum=90)
    live_row(db, 4, P42)
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    run(db, fetch)
    assert fetch.calls == [LISTING, PDF]
    assert by_paper(pending(db))[2]["maxMark"] == 70


def test_fetch_time_counts_and_staging_keeps_its_lock_wait(
    db: sessionmaker[Session], worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(job_module, "time", clock)  # the job reads only time.monotonic()
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES}, clock=clock, takes={PDF: 9.0})
    ctx = replace(context(db, fetch), deadline=clock.now + 30)
    listed = ThresholdsJob().step(ctx, {})
    assert runner.save_step(db, ctx.lease, listed)
    ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
    ThresholdsJob().step(replace(ctx, deadline=clock.now + 30), listed.cursor)
    staging_lock = 5.0  # staging.py: SET LOCAL lock_timeout = '5s'
    fetch_timeout = fetch.timeouts[PDF]
    assert fetch_timeout is not None
    assert fetch_timeout + job_module.MIN_PARSE_SECONDS + staging_lock < 30
    (call,) = worker.calls
    assert call["timeout"] + call["lock_timeout"] + staging_lock < 30 - 9.0


def test_unreadable_listing_is_needs_review(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch({LISTING: FetchFailed("http_503", LISTING)})
    last, results = run(db, fetch)
    assert "listing_failed" in codes(results)
    assert sum(r.needs_review for r in results) == 1
    assert pending(db) == []
    assert last.done


@pytest.mark.parametrize(
    "error", [SandboxTimeout("slow", "timeout"), SandboxError("ValueError()", "error")]
)
def test_unparseable_pdf_drafts_nothing_verified(
    db: sessionmaker[Session], worker: Worker, error: Exception
) -> None:
    worker.error = error
    _, results = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    drafts = by_paper(pending(db))
    assert set(drafts) == {2, 4}
    assert {d["verified"] for d in drafts.values()} == {False}
    assert "pdf_unreadable" in codes(results)
    assert any("document_unreadable" in m for m in messages(results))


def test_parser_runs_in_the_sandbox(db: sessionmaker[Session], worker: Worker) -> None:
    run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    (call,) = worker.calls
    assert call["target"] == "lemely.io.threshold_pdf.parse_threshold_pdf"
    assert call["args"] == (PDF_BYTES,)
    assert call["type"] is tuple
    assert 0 < call["timeout"] <= 20
    assert call["lock_timeout"] is not None and 0 < call["lock_timeout"] <= 5


def test_parse_is_cut_to_the_step_left(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    ctx = context(db, fetch)
    listed = ThresholdsJob().step(ctx, {})
    assert runner.save_step(db, ctx.lease, listed)
    ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
    ThresholdsJob().step(replace(ctx, deadline=time.monotonic() + 18), listed.cursor)
    (call,) = worker.calls
    budget = 18 - job_module.STAGE_RESERVE_SECONDS
    assert call["timeout"] + call["lock_timeout"] <= budget
    assert call["lock_timeout"] <= budget / 4  # waiting for the lock never eats the parse


def test_too_little_step_left_defers_then_gives_up(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    ctx = context(db, fetch)
    cursor = ThresholdsJob().step(ctx, {}).cursor
    for _ in range(job_module.MAX_DEFERRALS):
        result = ThresholdsJob().step(replace(ctx, deadline=time.monotonic() + 1), cursor)
        assert [line.code for line in result.log] == ["step_budget"]
        assert not result.done and pending(db) == []
        cursor = result.cursor
    result = ThresholdsJob().step(replace(ctx, deadline=time.monotonic() + 1), cursor)
    assert worker.calls == []
    assert {d["verified"] for d in pending(db)} == {False}
    assert "pdf_unreadable" in [line.code for line in result.log]


def test_busy_sandbox_is_retried_and_spends_no_attempt(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    ctx = context(db, fetch)
    cursor = ThresholdsJob().step(ctx, {}).cursor
    worker.error = SandboxBusy()
    # The runner's contract: SandboxBusy releases the lease and refunds the attempt.
    with pytest.raises(SandboxBusy):
        ThresholdsJob().step(ctx, cursor)
    assert pending(db) == []
    worker.error = None
    result = ThresholdsJob().step(ctx, cursor)  # the same step, asked again
    assert len(pending(db)) == 3
    assert result.done


def test_resume_mid_subject_repeats_no_draft(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    ctx = context(db, fetch)
    cursor = ThresholdsJob().step(ctx, {}).cursor
    first = ThresholdsJob().step(ctx, cursor)  # staged, then the save was lost
    again = ThresholdsJob().step(ctx, cursor)
    assert len(_drafts(db)) == 3
    assert first.cursor == again.cursor
    assert "3 new" in first.log[-1].message or any("3 new" in line.message for line in first.log)
    assert any("0 new" in line.message for line in again.log)


def test_live_verified_row_is_not_downgraded(db: sessionmaker[Session], worker: Worker) -> None:
    live_row(db, 2, P22)
    live_row(db, 4, P42)
    fetch = Fetch({LISTING: listing(), PDF: PDF_BYTES})
    last, _ = run(db, fetch)
    assert fetch.calls == [LISTING]
    changed = {**P22, "C": 31}
    fetch = Fetch({LISTING: listing(changed), PDF: FetchFailed("http_404", PDF)})
    _, results = run(db, fetch, last.cursor, NOW + timedelta(hours=1))
    assert fetch.calls == [LISTING, PDF]
    assert pending(db) == []  # ciegt alone never replaces a verified row
    assert "kept_verified" in codes(results)


def _p4(**over: Any) -> dict[str, Any]:
    """Paper 4's verified row as a person would publish it."""
    return {
        "kind": "component",
        "board": "caie",
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2026,
        "paperNumber": 4,
        "paperVariant": 2,
        "maxMark": 130,
        "thresholds": dict(P42),
        "verified": True,
        "sourceUrl": PDF,
    } | over


def test_a_verified_row_published_while_the_step_runs_is_kept(
    db: sessionmaker[Session], worker: Worker, admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's publish commits after the session was read, before staging's lock."""
    worker.result = parsed(with_42=False)  # paper 4 comes out unverified
    real = staging.stage_drafts

    def publish_first(*args: Any, **kwargs: Any) -> Any:
        _publish(db, admin, _draft(db, admin, "grade_boundaries", _p4()))
        return real(*args, **kwargs)

    monkeypatch.setattr(job_module, "stage_drafts", publish_first)
    _, results = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    assert 4 not in by_paper(pending(db))  # no unverified draft over the verified row
    assert set(by_paper(pending(db))) == {2, "AX"}
    kept = [line.message for r in results for line in r.log if line.code == "kept_verified"]
    assert kept == ["0580 may_june 2026 P4 V2: live verified row kept"]
    assert sum(r.found for r in results) == 2
    with db() as s:
        assert s.scalar(sa.text("SELECT verified FROM component_thresholds")) is True


def test_a_verified_row_written_after_staging_leaves_a_draft_that_cannot_publish(
    db: sessionmaker[Session], worker: Worker, admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other order: staging committed first, so its draft's base is the row before."""
    worker.result = parsed(with_42=False)
    real = staging.stage_drafts

    def stage_first(*args: Any, **kwargs: Any) -> Any:
        staged = real(*args, **kwargs)
        live_row(db, 4, P42)  # verified, written once staging let go of the lock
        return staged

    monkeypatch.setattr(job_module, "stage_drafts", stage_first)
    _, results = run(db, Fetch({LISTING: listing(), PDF: PDF_BYTES}))
    [draft] = [d for d in _drafts(db) if d["payload"].get("paperNumber") == 4]
    assert draft["payload"]["verified"] is False and draft["base_sha256"] is None
    assert "kept_verified" in codes(results)
    with pytest.raises(AdminError):
        publish(
            db,
            request_id=uuid.uuid4(),
            drafts=[DraftRef(id=draft["id"], revision=draft["revision"])],
            reason="stale",
            admin_id=admin,
        )
    with db() as s:
        assert s.scalar(sa.text("SELECT verified FROM component_thresholds")) is True


def test_old_sessions_are_read_only_when_unverified(
    db: sessionmaker[Session], worker: Worker
) -> None:
    old = (("M/J 22", "22", 70, P22),)
    fetch = Fetch({LISTING: listing(extra=old), PDF: PDF_BYTES, OLD_PDF: PDF_BYTES})
    run(db, fetch)
    assert OLD_PDF not in fetch.calls  # missing but outside the three-year window
    discard_drafts(db)
    live_row(db, 2, P22, verified=False, year=2022)
    fetch = Fetch({LISTING: listing(extra=old), PDF: PDF_BYTES, OLD_PDF: PDF_BYTES})
    worker.result = ([ParsedComponent(2, 2, 70, dict(P22))], [])
    run(db, fetch, None, NOW + timedelta(hours=1))
    assert OLD_PDF in fetch.calls


def test_production_is_fenced(
    db: sessionmaker[Session], worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_module, "load_settings", lambda: PRODUCTION)
    fetch = Fetch({LISTING: listing()})
    with pytest.raises(Fenced):
        ThresholdsJob().step(context(db, fetch), {})
    assert fetch.calls == []
