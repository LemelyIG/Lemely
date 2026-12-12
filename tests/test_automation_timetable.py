# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
# mypy: disable-error-code="explicit-any"
# (fakes take any call shape; rows are the shared fixtures' dict[str, Any])
"""The timetable automation drafts exam dates from Cambridge's zone timetables (Task 7).

Every test runs on a throwaway database with a fake fetch and a fake extraction worker that
"parses" a PDF into the page-text fixtures of ``tests/fixtures/timetables/``: no network and no
PDF parsing.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa

from lemely.io.safe_fetch import FetchFailed
from lemely.io.timetable_pdf import (
    EXTRACT_AND_PARSE_TARGET,
    INDEX_URL,
    ParsedTimetable,
    TimetableLink,
    parse_timetable,
)
from lemely.reference_admin.automations import runner, staging
from lemely.reference_admin.automations.jobs import timetable as job_module
from lemely.reference_admin.automations.jobs.timetable import TimetableJob
from lemely.reference_admin.automations.staging import Fenced
from lemely.reference_admin.automations.types import JobContext
from lemely.reference_admin.sources.timetable import zone_differences
from lemely.runtime.sandbox import SandboxBusy, SandboxTimeout
from tests.reference_admin_db import make_admin, sm
from tests.test_automation_staging import PRODUCTION, STAGING, _drafts, _lease, auto
from tests.test_automation_thresholds import Clock, Fetch, engine
from tests.test_reference_changesets import _draft, _publish
from tests.test_timetable_pdf import KNOWN, REVIEWED, SOURCES, ZONES, edited, pages, text

if TYPE_CHECKING:
    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import StepResult

NOW = datetime(2026, 12, 5, 9, tzinfo=UTC)
PAST = "https://www.cambridgeinternational.org/Images/700001-june-2026-zone-1-timetable.pdf"


def path(url: str) -> str:
    return url.removeprefix("https://www.cambridgeinternational.org")


def index(*urls: str) -> bytes:
    anchors = "".join(f'<li><a href="{path(u)}">timetable</a></li>' for u in urls)
    return f"<html><body><ul>{anchors}</ul></body></html>".encode()


def pdf(zone: str, version: str = "") -> bytes:
    return f"%PDF zone {zone}{version}".encode()


def site(**changed: bytes | Exception) -> dict[str, bytes | Exception]:
    """The index listing every June 2027 zone, each zone's PDF, ``changed`` replacing any."""
    bodies: dict[str, bytes | Exception] = {INDEX_URL: index(*(SOURCES[z] for z in ZONES))}
    bodies.update({SOURCES[z]: pdf(z) for z in ZONES})
    bodies.update(changed)
    return bodies


@dataclass
class Worker:
    """Parses each fake PDF into its fixture's page text; ``bodies`` overrides a zone's text."""

    bodies: dict[bytes, str] = field(default_factory=dict)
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
            {"target": target, "args": args, "timeout": timeout, "lock_timeout": lock_timeout}
        )
        assert result_type is ParsedTimetable
        if self.error is not None:
            raise self.error
        (body,) = args
        assert isinstance(body, bytes)
        zone = body.decode().split()[2]
        return parse_timetable(pages(self.bodies.get(body, text(zone))))


@pytest.fixture(autouse=True)
def _staging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_module, "load_settings", lambda: STAGING)
    monkeypatch.setattr(staging, "load_settings", lambda: STAGING)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Worker:
    fake = Worker()
    monkeypatch.setattr(job_module, "EXTRACTION_WORKER", fake)
    return fake


@pytest.fixture
def db(auto: sessionmaker[Session]) -> sessionmaker[Session]:
    """``auto`` plus the catalogue's papers of 0580, 0606 and 0625 (as in ``KNOWN``)."""
    with auto.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name, active) VALUES "
                "('0580', 'Maths', true), ('0625', 'Physics', true), ('0610', 'Biology', false)"
            )
        )
        for code, numbers in KNOWN.items():
            for number in sorted(numbers):
                s.execute(
                    sa.text(
                        "INSERT INTO syllabus_papers (subject_code, paper_number, name, "
                        "duration_minutes, total_marks, practical, source_document, source_url, "
                        "syllabus_version) VALUES (:c, :n, 'Paper', 90, 80, false, 'syllabus', "
                        "'https://www.cambridgeinternational.org/syllabus.pdf', '2025-2027')"
                    ),
                    {"c": code, "n": number},
                )
        # 0610 is in every document but not a syllabus Lemely supports.
        s.execute(
            sa.text(
                "INSERT INTO syllabus_papers (subject_code, paper_number, name, "
                "duration_minutes, total_marks, practical, source_document, source_url, "
                "syllabus_version) VALUES ('0610', 1, 'Paper', 45, 40, false, 'syllabus', "
                "'https://www.cambridgeinternational.org/syllabus.pdf', '2025-2027')"
            )
        )
    return auto


def context(sm: sessionmaker[Session], fetch: Fetch, now: datetime = NOW) -> JobContext:
    return JobContext(
        sm=sm,
        lease=_lease(sm, "timetable"),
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
    for _ in range(40):
        ctx = replace(ctx, deadline=time.monotonic() + 30)
        result = TimetableJob().step(ctx, cursor)
        results.append(result)
        assert runner.save_step(sm, ctx.lease, result)
        if result.done:
            return result, results
        ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
        cursor = result.cursor
    pytest.fail("timetable job did not finish")


def lines(results: list[StepResult], code: str) -> list[str]:
    return [line.message for r in results for line in r.log if line.code == code]


def codes(results: list[StepResult]) -> list[str]:
    return [line.code for r in results for line in r.log]


def pending(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    return [d["payload"] for d in _drafts(sm) if d["status"] == "pending"]


def zones_drafted(sm: sessionmaker[Session]) -> set[str]:
    return {d["zone"] for d in pending(sm)}


def reviewed(zone: str) -> list[dict[str, Any]]:
    return cast("list[dict[str, Any]]", json.loads((REVIEWED / f"zone-{zone}.json").read_text()))


def live_date(
    sm: sessionmaker[Session],
    variant: str,
    exam_date: str,
    *,
    zone: str = "1",
    starts: str | None = None,
    duration: int = 90,
) -> None:
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO exam_dates (subject_code, session_month, session_year, paper_number, "
                "paper_variant, zone, exam_date, starts_at_local, duration_minutes, source) "
                "VALUES ('0580', 'may_june', 2027, :n, :v, :z, :d, :s, :m, :u)"
            ),
            {
                "n": int(variant[0]),
                "v": variant,
                "z": zone,
                "d": exam_date,
                "s": starts,
                "m": duration,
                "u": SOURCES[zone],
            },
        )


def discard_drafts(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        s.execute(sa.text("UPDATE reference_drafts SET status = 'discarded'"))


def test_june_2027_is_drafted_and_not_published(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch(site())
    last, results = run(db, fetch)
    assert fetch.calls == [INDEX_URL, *(SOURCES[z] for z in ZONES)]
    assert [c["target"] for c in worker.calls] == [EXTRACT_AND_PARSE_TARGET] * len(ZONES)
    drafts = pending(db)
    assert len(drafts) == 84
    fields = ("subjectCode", "paperNumber", "paperVariant", "examDate", "durationMinutes", "zone")
    # The fixtures model the subjects in KNOWN; the reviewed files also hold 0610 and
    # 0620 (#517), which tests/test_timetable_pdf.py checks the same way.
    want = sorted(
        tuple(r[f] for f in fields) for z in ZONES for r in reviewed(z) if r["subjectCode"] in KNOWN
    )
    assert sorted(tuple(d[f] for f in fields) for d in drafts) == want
    assert all(d["startsAtLocal"] is None for d in drafts)
    assert all(d["source"] == SOURCES[d["zone"]] for d in drafts)
    with db() as s:
        assert s.scalar(sa.text("SELECT count(*) FROM exam_dates")) == 0
    assert last.done and "run" not in last.cursor
    assert sum(r.found for r in results) == 84
    assert sum(r.needs_review for r in results) == 0


def test_zone_differences_are_listed_not_corrected(
    db: sessionmaker[Session], worker: Worker
) -> None:
    _, results = run(db, Fetch(site()))
    rows = {
        z: [r for r in parse_timetable(pages(text(z))).rows if r.subject_code in KNOWN]
        for z in ZONES
    }
    expected = zone_differences(rows)
    assert expected  # the reviewed June 2027 zones do differ
    assert lines(results, "zone_differs") == expected
    assert len(pending(db)) == 84


def test_unchanged_pdf_is_not_parsed_again(db: sessionmaker[Session], worker: Worker) -> None:
    last, _ = run(db, Fetch(site()))
    discard_drafts(db)
    worker.calls.clear()
    fetch = Fetch(site())
    again, results = run(db, fetch, last.cursor, NOW + timedelta(days=1))
    assert worker.calls == []
    assert pending(db) == []
    assert codes(results).count("unchanged") == len(ZONES)
    # Zones are still compared from the accepted rows the cursor keeps.
    assert lines(results, "zone_differs")
    assert again.cursor == last.cursor


def test_changed_pdf_is_parsed_again(db: sessionmaker[Session], worker: Worker) -> None:
    last, _ = run(db, Fetch(site()))
    discard_drafts(db)
    worker.calls.clear()
    new = pdf("1", " v2")  # new bytes, the same timetable
    fetch = Fetch(site(**{SOURCES["1"]: new}))
    last2, _ = run(db, fetch, last.cursor, NOW + timedelta(days=1))
    assert len(worker.calls) == 1
    accepted = cast("dict[str, dict[str, JsonValue]]", last2.cursor["accepted"])
    assert accepted[SOURCES["1"]]["sha256"] == hashlib.sha256(new).hexdigest()


def test_rejected_document_drafts_nothing_of_its_zone(
    db: sessionmaker[Session], worker: Worker
) -> None:
    bad = edited("Non-calculator 1h 30m Wed 28 Apr", "Non-calculator 1h 30m Fri 28 Apr")
    worker.bodies[pdf("1")] = bad
    last, results = run(db, Fetch(site()))
    assert zones_drafted(db) == set(ZONES) - {"1"}
    (line,) = lines(results, "timetable_rejected")
    # The link and reason codes only: a problem's detail quotes the document.
    assert line == f"{SOURCES['1']}: rejected, weekday_mismatch (0580)"
    assert sum(r.needs_review for r in results) == 1
    accepted = cast("dict[str, JsonValue]", last.cursor["accepted"])
    assert SOURCES["1"] not in accepted
    worker.calls.clear()
    run(db, Fetch(site()), last.cursor, NOW + timedelta(days=1))
    assert len(worker.calls) == 1  # the rejected document is read again; the rest are not


def test_index_redesign_is_needs_review(db: sessionmaker[Session], worker: Worker) -> None:
    body = b'<html><a href="/Images/timetables-2027.pdf">timetable</a></html>'
    fetch = Fetch({INDEX_URL: body})
    last, results = run(db, fetch, {"accepted": {}})
    assert fetch.calls == [INDEX_URL]
    (line,) = [ln for r in results for ln in r.log if ln.code == "index_changed"]
    assert line.level == "warning"
    assert sum(r.needs_review for r in results) == 1
    assert last.done and last.cursor == {"accepted": {}}


def test_unreadable_index_is_needs_review(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch({INDEX_URL: FetchFailed("http_503", INDEX_URL)})
    last, results = run(db, fetch)
    assert "index_failed" in codes(results)
    assert "index_changed" not in codes(results)
    assert sum(r.needs_review for r in results) == 1
    assert last.done


def test_past_sessions_are_skipped(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch({INDEX_URL: index(PAST, SOURCES["2"]), SOURCES["2"]: pdf("2")})
    run(db, fetch)
    assert fetch.calls == [INDEX_URL, SOURCES["2"]]
    assert zones_drafted(db) == {"2"}


def test_failed_pdf_drafts_nothing_and_is_tried_again(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch(site(**{SOURCES["1"]: FetchFailed("http_404", SOURCES["1"])}))
    last, results = run(db, fetch)
    assert "pdf_failed" in codes(results)
    assert zones_drafted(db) == set(ZONES) - {"1"}
    assert sum(r.needs_review for r in results) == 1
    assert SOURCES["1"] not in cast("dict[str, JsonValue]", last.cursor["accepted"])


@pytest.mark.parametrize("error", [SandboxTimeout("slow", "timeout"), ValueError("bad")])
def test_unparseable_pdf_drafts_nothing_and_keeps_the_digest(
    db: sessionmaker[Session], worker: Worker, error: Exception
) -> None:
    last, _ = run(db, Fetch(site()))
    discard_drafts(db)
    new = pdf("1", " v2")
    worker.error = error if isinstance(error, SandboxTimeout) else None
    if not isinstance(error, SandboxTimeout):
        worker.bodies[new] = "not a timetable at all"
    after, results = run(
        db, Fetch(site(**{SOURCES["1"]: new})), last.cursor, NOW + timedelta(days=1)
    )
    assert pending(db) == []
    assert sum(r.needs_review for r in results) >= 1
    assert set(codes(results)) & {"pdf_unreadable", "timetable_rejected"}
    accepted = cast("dict[str, dict[str, JsonValue]]", after.cursor["accepted"])
    assert accepted[SOURCES["1"]] == cast("dict[str, Any]", last.cursor["accepted"])[SOURCES["1"]]


def test_refused_draft_keeps_the_old_digest(
    db: sessionmaker[Session], worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    last, _ = run(db, Fetch(site()))
    discard_drafts(db)
    real = staging.stage_drafts

    def refusing(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        return replace(result, invalid=({"subjectCode": "0580"},))

    monkeypatch.setattr(job_module, "stage_drafts", refusing)
    new = pdf("1", " v2")
    after, results = run(
        db, Fetch(site(**{SOURCES["1"]: new})), last.cursor, NOW + timedelta(days=1)
    )
    assert "draft_invalid" in codes(results)
    accepted = cast("dict[str, dict[str, JsonValue]]", after.cursor["accepted"])
    assert accepted[SOURCES["1"]] == cast("dict[str, Any]", last.cursor["accepted"])[SOURCES["1"]]


def test_parser_runs_in_the_sandbox_within_the_step(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: pdf("1")})
    ctx = context(db, fetch)
    listed = TimetableJob().step(ctx, {})
    assert runner.save_step(db, ctx.lease, listed)
    ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
    TimetableJob().step(replace(ctx, deadline=time.monotonic() + 18), listed.cursor)
    (call,) = worker.calls
    assert call["args"] == (pdf("1"),)
    assert 0 < call["timeout"] <= 20
    assert call["lock_timeout"] is not None and 0 < call["lock_timeout"] <= 5
    budget = 18 - job_module.STAGE_RESERVE_SECONDS
    assert call["timeout"] + call["lock_timeout"] <= budget
    assert call["lock_timeout"] <= budget / 4  # waiting for the lock never eats the parse


def test_too_little_step_left_defers_then_gives_up(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: pdf("1")})
    ctx = context(db, fetch)
    cursor = TimetableJob().step(ctx, {}).cursor
    for _ in range(job_module.MAX_DEFERRALS):
        result = TimetableJob().step(replace(ctx, deadline=time.monotonic() + 1), cursor)
        assert [line.code for line in result.log] == ["step_budget"]
        assert not result.done
        cursor = result.cursor
    result = TimetableJob().step(replace(ctx, deadline=time.monotonic() + 1), cursor)
    assert worker.calls == [] and pending(db) == []
    assert "pdf_unreadable" in [line.code for line in result.log]
    assert result.needs_review == 1
    assert SOURCES["1"] not in cast("dict[str, JsonValue]", result.cursor.get("accepted", {}))


def test_busy_sandbox_is_retried_and_spends_no_attempt(
    db: sessionmaker[Session], worker: Worker
) -> None:
    fetch = Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: pdf("1")})
    ctx = context(db, fetch)
    cursor = TimetableJob().step(ctx, {}).cursor
    worker.error = SandboxBusy()
    with pytest.raises(SandboxBusy):
        TimetableJob().step(ctx, cursor)
    assert pending(db) == []
    worker.error = None
    result = TimetableJob().step(ctx, cursor)
    assert len(pending(db)) == 12
    assert result.done


def test_repeated_step_drafts_nothing_twice(db: sessionmaker[Session], worker: Worker) -> None:
    fetch = Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: pdf("1")})
    ctx = context(db, fetch)
    cursor = TimetableJob().step(ctx, {}).cursor
    first = TimetableJob().step(ctx, cursor)  # staged, then the save was lost
    again = TimetableJob().step(ctx, cursor)
    assert len(_drafts(db)) == 12
    assert first.cursor == again.cursor
    assert lines([first], "dates_staged") != lines([again], "dates_staged")
    assert any("0 new" in m for m in lines([again], "dates_staged"))


def test_disappeared_row_is_listed_and_not_deleted(
    db: sessionmaker[Session], worker: Worker
) -> None:
    live_date(db, "12", "2027-04-28")
    fetch = Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: pdf("1")})
    _, results = run(db, fetch)
    (line,) = lines(results, "row_disappeared")
    assert "0580" in line and "12" in line
    assert sum(r.needs_review for r in results) == 1
    with db() as s:
        assert s.scalar(sa.text("SELECT count(*) FROM exam_dates")) == 1
    assert all(d.get("paperVariant") != "12" for d in pending(db))
    assert {d["op"] for d in _drafts_ops(db)} == {"upsert"}


def _drafts_ops(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    with sm() as s:
        return [dict(r) for r in s.execute(sa.text("SELECT op FROM reference_drafts")).mappings()]


def one_zone() -> Fetch:
    return Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: pdf("1")})


def test_start_time_a_person_set_is_kept(db: sessionmaker[Session], worker: Worker) -> None:
    # The document prints AM or PM only; a start time in the printed half-day stands.
    live_date(db, "11", "2027-04-28", starts="09:00", duration=60)  # printed AM, 1h 30m
    live_date(db, "21", "2027-04-28", starts="13:30", duration=60)  # printed PM, 2h
    last, results = run(db, one_zone())
    drafts = {d["paperVariant"]: d for d in pending(db)}
    assert (drafts["11"]["startsAtLocal"], drafts["11"]["durationMinutes"]) == ("09:00", 90)
    assert (drafts["21"]["startsAtLocal"], drafts["21"]["durationMinutes"]) == ("13:30", 120)
    assert "session_changed" not in codes(results)
    assert SOURCES["1"] in cast("dict[str, JsonValue]", last.cursor["accepted"])


def test_paper_moved_from_am_to_pm_is_needs_review(
    db: sessionmaker[Session], worker: Worker
) -> None:
    live_date(db, "21", "2027-04-28", starts="09:00", duration=120)  # the document says PM
    last, results = run(db, one_zone())
    (line,) = lines(results, "session_changed")
    assert line.startswith("0580/21 zone 1:") and "PM" in line
    assert sum(r.needs_review for r in results) == 1
    assert all(d["paperVariant"] != "21" for d in pending(db))
    assert len(pending(db)) == 11
    assert SOURCES["1"] not in cast("dict[str, JsonValue]", last.cursor["accepted"])


def test_a_moved_date_never_carries_the_old_start_time(
    db: sessionmaker[Session], worker: Worker
) -> None:
    live_date(db, "11", "2027-04-27", starts="09:00")  # same half-day, another date
    live_date(db, "31", "2027-05-04")  # no start time: the date alone moves
    _, results = run(db, one_zone())
    (line,) = lines(results, "session_changed")
    assert line.startswith("0580/11 zone 1:")
    drafts = {d["paperVariant"]: d for d in pending(db)}
    assert "11" not in drafts  # never 09:00 on the new date, never a time made up
    assert (drafts["31"]["examDate"], drafts["31"]["startsAtLocal"]) == ("2027-05-05", None)


def without(zone: str, component: str) -> str:
    """``zone``'s page text with ``component`` gone from both sections."""
    kept = [ln for ln in text(zone).split("\n") if not ln.startswith(f"{component} ")]
    return "\n".join(kept)


@pytest.mark.parametrize(
    ("zone", "component"),
    [("1", "0580/11"), (ZONES[-1], "0580/12")],
    ids=["read-first", "read-last"],  # checked at the run's end / against the zones before it
)
def test_component_missing_on_a_first_load_is_needs_review(
    db: sessionmaker[Session], worker: Worker, zone: str, component: str
) -> None:
    assert component in text(zone)
    worker.bodies[pdf(zone)] = without(zone, component)
    last, results = run(db, Fetch(site()))
    (line,) = lines(results, "component_missing")
    assert line == f"{SOURCES[zone]}: 0580 paper 1 is not in zone {zone}"
    assert sum(r.needs_review for r in results) == 1
    assert len([d for d in pending(db) if d["zone"] == zone]) == 11
    # Reported once per document: the digest is kept with what was reported, so the
    # unchanged file is neither parsed nor reported again.
    cursor = last.cursor
    assert len(cast("dict[str, JsonValue]", cursor["accepted"])) == len(ZONES)
    for day in (1, 2):
        worker.calls.clear()
        last, results = run(db, Fetch(site()), cursor, NOW + timedelta(days=day))
        assert worker.calls == []
        assert "component_missing" not in codes(results)
        assert sum(r.needs_review for r in results) == 0
        cursor = last.cursor
    # A changed file is checked, and reported, again.
    new = pdf(zone, " v2")
    worker.bodies[new] = without(zone, component)
    _, results = run(db, Fetch({**site(), SOURCES[zone]: new}), cursor, NOW + timedelta(days=3))
    assert len(worker.calls) == 1
    assert lines(results, "component_missing") == [line]


def test_component_missing_against_the_zone_last_accepted_is_needs_review(
    db: sessionmaker[Session], worker: Worker
) -> None:
    last, _ = run(db, one_zone())
    discard_drafts(db)
    new = pdf("1", " v2")
    worker.bodies[new] = without("1", "0580/11")
    cursor = last.cursor
    for day in (1, 2, 3):  # reported on the first run only: the file does not change
        worker.calls.clear()
        fetch = Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: new})
        again, results = run(db, fetch, cursor, NOW + timedelta(days=day))
        reported = lines(results, "component_missing")
        expected = 1 if day == 1 else 0
        assert len(reported) == expected and len(worker.calls) == expected
        assert all("0580/11" in line and "zone 1" in line for line in reported)
        assert sum(r.needs_review for r in results) == expected
        cursor = again.cursor
    record = cast("dict[str, dict[str, JsonValue]]", cursor["accepted"])[SOURCES["1"]]
    assert record["sha256"] == hashlib.sha256(new).hexdigest()
    # A changed file still without it is checked against what was reported and says so again.
    newer = pdf("1", " v3")
    worker.bodies[newer] = without("1", "0580/11")
    fetch = Fetch({INDEX_URL: index(SOURCES["1"]), SOURCES["1"]: newer})
    _, results = run(db, fetch, cursor, NOW + timedelta(days=4))
    (line,) = lines(results, "component_missing")
    assert "0580/11" in line


def test_a_value_a_person_removed_is_listed_by_key(
    db: sessionmaker[Session], worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_date(db, "11", "2027-04-28")
    row = {
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2027,
        "paperNumber": 1,
        "paperVariant": "11",
        "zone": "1",
        "examDate": "2027-04-28",
        "startsAtLocal": None,
        "durationMinutes": 90,
        "source": SOURCES["1"],
    }
    admin = make_admin(db, "admin@example.com")
    _publish(db, admin, _draft(db, admin, "exam_dates", row, op="delete"))
    checked = spy_decide(monkeypatch)
    last, results = run(db, one_zone())
    assert job_module._slot(checked[-1]) == ("0580", "11")  # stops at the one staging refused
    assert lines(results, "draft_rejected") == [
        f"0580/11 zone 1: rejected, {SOURCES['1']} gives a value a person moved away from;"
        " not drafted"
    ]
    assert sum(r.needs_review for r in results) == 1
    assert len(pending(db)) == 11
    # A person's decision is reported once: the digest is kept, so an unchanged document
    # does not raise it again.
    assert SOURCES["1"] in cast("dict[str, JsonValue]", last.cursor["accepted"])
    _, results = run(db, one_zone(), last.cursor, NOW + timedelta(days=1))
    assert "draft_rejected" not in codes(results)


def spy_decide(
    monkeypatch: pytest.MonkeyPatch, clock: Clock | None = None, takes: float = 0.0
) -> list[Any]:
    """Candidates the job asks ``decide`` about, each taking ``takes`` seconds of ``clock``."""
    checked: list[Any] = []
    real = staging.decide

    def spy(session: Session, candidate: Any, *, lease: Any) -> Any:
        checked.append(candidate)
        if clock is not None:
            clock.now += takes
        return real(session, candidate, lease=lease)

    monkeypatch.setattr(job_module, "decide", spy)
    return checked


def remove_by_admin(sm: sessionmaker[Session], variant: str) -> None:
    """A person deletes the live zone-1 row of 0580 ``variant`` the document lists."""
    (row,) = [
        r for r in reviewed("1") if r["subjectCode"] == "0580" and r["paperVariant"] == variant
    ]
    live_date(sm, variant, row["examDate"], duration=row["durationMinutes"])
    payload = {
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2027,
        "paperNumber": int(variant[0]),
        "paperVariant": variant,
        "zone": "1",
        "examDate": row["examDate"],
        "startsAtLocal": None,
        "durationMinutes": row["durationMinutes"],
        "source": SOURCES["1"],
    }
    admin = make_admin(sm, f"admin{variant}@example.com")
    _publish(sm, admin, _draft(sm, admin, "exam_dates", payload, op="delete"))


def test_listing_refused_values_stops_at_the_step_deadline(
    db: sessionmaker[Session], worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    remove_by_admin(db, "11")
    remove_by_admin(db, "21")
    clock = Clock()
    monkeypatch.setattr(job_module, "time", clock)
    fetch = one_zone()
    fetch.clock = clock
    checked = spy_decide(monkeypatch, clock, takes=30.0)
    ctx = replace(context(db, fetch), deadline=clock.now + 30)
    listed = TimetableJob().step(ctx, {})
    assert runner.save_step(db, ctx.lease, listed)
    ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1), deadline=clock.now + 30)
    result = TimetableJob().step(ctx, listed.cursor)
    assert len(checked) == 1  # the step's time was spent: the second is not looked up
    rejected = lines([result], "draft_rejected")
    assert len(rejected) == 2
    assert rejected[-1] == f"{SOURCES['1']}: 1 more value a person moved away from; not listed"
    assert result.needs_review >= 1


def test_fetch_time_counts_and_staging_keeps_its_lock_wait(
    db: sessionmaker[Session], worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(job_module, "time", clock)  # the job reads only time.monotonic()
    fetch = one_zone()
    fetch.clock, fetch.takes = clock, {SOURCES["1"]: 9.0}
    ctx = replace(context(db, fetch), deadline=clock.now + 30)
    listed = TimetableJob().step(ctx, {})
    assert runner.save_step(db, ctx.lease, listed)
    ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
    TimetableJob().step(replace(ctx, deadline=clock.now + 30), listed.cursor)
    staging_lock = 5.0  # staging.py: SET LOCAL lock_timeout = '5s'
    fetch_timeout = fetch.timeouts[SOURCES["1"]]
    assert fetch_timeout is not None
    assert fetch_timeout + job_module.MIN_PARSE_SECONDS + staging_lock < 30
    (call,) = worker.calls
    assert call["timeout"] + call["lock_timeout"] + staging_lock < 30 - 9.0


def test_production_is_fenced(
    db: sessionmaker[Session], worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_module, "load_settings", lambda: PRODUCTION)
    fetch = Fetch(site())
    with pytest.raises(Fenced):
        TimetableJob().step(context(db, fetch), {})
    assert fetch.calls == []
