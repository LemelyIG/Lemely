"""The tick raises, escalates, resolves and mails automation alerts (phase 4 plan, Task 10).

A run's alerts are written in the transaction that closes or saves it, so a tick that lost
its lease raises nothing, and an alert that cannot be written never undoes the run's result.
Mail goes out through ``send_due`` at the end of every tick, with or without a due job; a
failed send changes nothing a tick reports. Every test uses a throwaway migrated database
and a fake email provider: no network.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

import pytest
import sqlalchemy as sa

from lemely.reference_admin import alerts, limits
from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.types import (
    Job,
    JobContext,
    JobId,
    Lease,
    LogLine,
    StepResult,
)
from lemely.runtime.sandbox import SandboxBusy
from tests.auth_fakes import FakeEmailProvider
from tests.test_automation_runner import FETCH, STORE, Clock, _enable, _expire, _job, _runs, _set

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    SM = sessionmaker[Session]

LINK = f"{alerts.ADMIN_CONSOLE_URL}/platform/automations"


class Boom(RuntimeError):
    """A step failure whose text must reach no alert."""


@dataclass
class Scripted:
    """A one-step job: raises, or finishes with the given log and review count."""

    id: JobId
    fail: bool = False
    log: Sequence[LogLine] = ()
    needs_review: int = 0
    before: Callable[[JobContext], None] | None = None
    calls: list[int] = field(default_factory=list)

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        self.calls.append(1)
        if self.before is not None:
            self.before(ctx)
        if self.fail:
            raise Boom("secret source text https://example.test/?token=abc")
        return StepResult(cursor=cursor, log=self.log, done=True, needs_review=self.needs_review)


def _tick(sm: SM, job: Job | None = None, **kw: object) -> runner.TickResult:
    jobs = {job.id: job} if job is not None else {}
    return runner.tick(sm, jobs, clock=Clock(), fetch=FETCH, store=STORE, **kw)  # type: ignore[arg-type]


def _alerts(sm: SM) -> list[dict[str, object]]:
    with sm() as s:
        rows = s.execute(sa.text("SELECT * FROM admin_alerts ORDER BY created_at, id"))
        return [dict(r) for r in rows.mappings()]


def _open(sm: SM, key: str) -> dict[str, object] | None:
    found = [a for a in _alerts(sm) if a["dedupe_key"] == key and a["resolved_at"] is None]
    assert len(found) <= 1
    return found[0] if found else None


def _due_again(sm: SM, job: str) -> None:
    _set(
        sm,
        "UPDATE automation_jobs SET next_due_at = now() - interval '1 minute' WHERE id = :j",
        j=job,
    )


def _fail_one_run(sm: SM, job: Scripted) -> None:
    """Three claims of a failing step: the run fails on its last attempt."""
    _due_again(sm, job.id)
    for _ in range(3):
        _tick(sm, job)
    assert _runs(sm)[-1]["status"] == "failed"


@pytest.fixture
def sm(migrated_sessionmaker: SM) -> SM:
    return migrated_sessionmaker


# --- failure, escalation, resolution ------------------------------------------


def test_a_run_failing_its_last_attempt_raises_one_normal_alert(sm: SM) -> None:
    job = Scripted("thresholds", fail=True)
    _enable(sm, "thresholds")
    _tick(sm, job)
    _tick(sm, job)
    assert _alerts(sm) == [], "a step with attempts left raises nothing"
    _tick(sm, job)
    alert = _open(sm, "automation:thresholds:failed")
    assert alert is not None
    assert alert["kind"] == "automation_failed"
    assert alert["severity"] == "normal"
    assert alert["link"] == LINK
    assert alert["times"] == 1
    text = f"{alert['title']} {alert['body']}"
    assert "secret" not in text
    assert "token" not in text
    assert "Boom" not in text


def test_three_failed_runs_in_a_row_raise_the_alert_to_high(sm: SM) -> None:
    job = Scripted("thresholds", fail=True)
    _enable(sm, "thresholds")
    _fail_one_run(sm, job)
    _fail_one_run(sm, job)
    alert = _open(sm, "automation:thresholds:failed")
    assert alert is not None
    assert (alert["severity"], alert["times"]) == ("normal", 2)
    _fail_one_run(sm, job)
    alert = _open(sm, "automation:thresholds:failed")
    assert alert is not None
    assert (alert["severity"], alert["times"]) == ("high", 3)
    assert _job(sm, "thresholds")["failures"] == 3
    assert len(_alerts(sm)) == 1


def test_a_third_failure_in_a_row_opens_a_high_alert_when_none_is_open(sm: SM) -> None:
    job = Scripted("thresholds", fail=True)
    _enable(sm, "thresholds")
    _set(sm, "UPDATE automation_jobs SET failures = 2 WHERE id = 'thresholds'")
    _fail_one_run(sm, job)
    alert = _open(sm, "automation:thresholds:failed")
    assert alert is not None
    assert alert["severity"] == "high"


def test_a_run_that_runs_out_of_attempts_at_claim_raises_the_alert(sm: SM) -> None:
    """A step that kills the process never reaches fail_step; claim fails the run."""
    _enable(sm, "thresholds")
    lease = runner.claim(sm)
    assert lease is not None
    _set(sm, "UPDATE automation_runs SET attempts = 3, lease_until = now() - interval '1 second'")
    assert _tick(sm, Scripted("thresholds")).ran is None
    assert _open(sm, "automation:thresholds:failed") is not None


@pytest.mark.parametrize("needs_review", [0, 1])
def test_a_finished_run_resolves_its_failure_alert(sm: SM, needs_review: int) -> None:
    _enable(sm, "thresholds")
    _fail_one_run(sm, Scripted("thresholds", fail=True))
    _due_again(sm, "thresholds")
    _tick(sm, Scripted("thresholds", needs_review=needs_review))
    assert _open(sm, "automation:thresholds:failed") is None
    resolved = [a for a in _alerts(sm) if a["dedupe_key"] == "automation:thresholds:failed"]
    assert resolved[0]["resolved_at"] is not None
    assert resolved[0]["resolved_by"] is None


def test_a_run_of_another_job_resolves_nothing(sm: SM) -> None:
    _enable(sm, "thresholds")
    _fail_one_run(sm, Scripted("thresholds", fail=True))
    _enable(sm, "timetable")
    _tick(sm, Scripted("timetable"))
    assert [r["status"] for r in _runs(sm) if r["job_id"] == "timetable"] == ["ok"]
    assert _open(sm, "automation:thresholds:failed") is not None


# --- needs review and source events -------------------------------------------


def test_needs_review_raises_one_normal_alert_per_job(sm: SM) -> None:
    _enable(sm, "thresholds")
    job = Scripted("thresholds", needs_review=2)
    _tick(sm, job)
    _due_again(sm, "thresholds")
    _tick(sm, job)
    alert = _open(sm, "automation:thresholds:needs_review")
    assert alert is not None
    assert (alert["kind"], alert["severity"], alert["times"]) == (
        "automation_needs_review",
        "normal",
        2,
    )
    assert len(_alerts(sm)) == 1


def test_an_ok_run_raises_nothing(sm: SM) -> None:
    _enable(sm, "thresholds")
    _tick(sm, Scripted("thresholds", log=[LogLine("ok", "nothing_new", "Nothing new")]))
    assert _runs(sm)[-1]["status"] == "ok"
    assert _alerts(sm) == []


@pytest.mark.parametrize(
    ("job_id", "code"),
    [
        ("thresholds", "source_shrank"),
        ("timetable", "index_changed"),
        ("mark_schemes", "corpus_missing"),
    ],
)
def test_a_source_event_in_the_log_raises_a_high_alert(sm: SM, job_id: JobId, code: str) -> None:
    _enable(sm, job_id)
    line = LogLine("warning", code, "row text https://example.test/secret")
    _tick(sm, Scripted(job_id, log=[line], needs_review=1))
    alert = _open(sm, f"automation:{job_id}:{code}")
    assert alert is not None
    assert (alert["kind"], alert["severity"]) == (code, "high")
    assert "secret" not in f"{alert['title']} {alert['body']}"


def test_an_ok_line_or_an_unknown_code_raises_no_source_alert(sm: SM) -> None:
    _enable(sm, "thresholds")
    lines = [LogLine("ok", "source_shrank", "fine"), LogLine("warning", "other_code", "x")]
    _tick(sm, Scripted("thresholds", log=lines))
    assert _alerts(sm) == []


# --- fencing and failure isolation --------------------------------------------


def test_a_tick_that_lost_its_lease_raises_nothing(sm: SM) -> None:
    _enable(sm, "mark_schemes")

    def lose(ctx: JobContext) -> None:
        _expire(sm, ctx.lease.run_id)

    line = LogLine("warning", "corpus_missing", "missing")
    _tick(sm, Scripted("mark_schemes", log=[line], needs_review=1, before=lose))
    assert _runs(sm)[-1]["status"] == "running"
    assert _alerts(sm) == []


def test_a_failed_step_whose_lease_was_taken_raises_nothing(sm: SM) -> None:
    _enable(sm, "thresholds")
    _set(sm, "UPDATE automation_jobs SET failures = 5 WHERE id = 'thresholds'")

    def lose(ctx: JobContext) -> None:
        _set(sm, "UPDATE automation_runs SET attempts = 3 WHERE id = :r", r=ctx.lease.run_id)
        _expire(sm, ctx.lease.run_id)

    _tick(sm, Scripted("thresholds", fail=True, before=lose))
    assert _alerts(sm) == []


def _broken_raise(session: Session, **_: object) -> None:
    session.execute(sa.text("SELECT 1 / 0"))  # aborts the transaction it runs in


def test_an_alert_that_cannot_be_written_keeps_a_finished_run(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "raise_alert", _broken_raise)
    _enable(sm, "thresholds")
    line = LogLine("warning", "source_shrank", "shrank")
    result = _tick(sm, Scripted("thresholds", log=[line], needs_review=1))
    assert result == runner.TickResult(ran="thresholds", steps=1)
    run = _runs(sm)[-1]
    assert run["status"] == "needs_review"
    assert _job(sm, "thresholds")["failures"] == 0
    assert _alerts(sm) == []


def test_an_alert_that_cannot_be_written_keeps_a_failed_run(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "raise_alert", _broken_raise)
    _enable(sm, "thresholds")
    _fail_one_run(sm, Scripted("thresholds", fail=True))
    assert _job(sm, "thresholds")["failures"] == 1
    assert _alerts(sm) == []


def test_a_resolution_that_cannot_be_written_keeps_a_finished_run(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable(sm, "thresholds")
    _fail_one_run(sm, Scripted("thresholds", fail=True))

    def broken(session: Session, dedupe_key: str) -> None:
        session.execute(sa.text("SELECT 1 / 0"))

    monkeypatch.setattr(runner, "resolve_alert_by_key", broken)
    _due_again(sm, "thresholds")
    _tick(sm, Scripted("thresholds"))
    assert _runs(sm)[-1]["status"] == "ok"
    assert _job(sm, "thresholds")["failures"] == 0
    assert _open(sm, "automation:thresholds:failed") is not None


# --- mail ---------------------------------------------------------------------


def test_a_tick_with_no_due_job_still_sends_due_alerts(sm: SM) -> None:
    with sm.begin() as s:
        alerts.raise_alert(
            s, dedupe_key="k", kind="k", severity="high", title="T", body="B", link=None
        )
    provider = FakeEmailProvider(delivers_out_of_band=True)
    assert _tick(sm, provider=provider) == runner.TickResult(ran=None, steps=0)
    assert len(provider.sent_admin_alerts) == 1


def test_a_tick_mails_the_alert_its_own_run_raised(sm: SM) -> None:
    _enable(sm, "mark_schemes")
    provider = FakeEmailProvider(delivers_out_of_band=True)
    line = LogLine("warning", "corpus_missing", "row text secret")
    _tick(sm, Scripted("mark_schemes", log=[line], needs_review=1), provider=provider)
    assert len(provider.sent_admin_alerts) == 1, "high at once; needs review waits an hour"
    subject, body, _key = provider.sent_admin_alerts[0]
    assert alerts.ADMIN_CONSOLE_URL in body
    assert "secret" not in f"{subject} {body}"


def test_a_failed_send_changes_nothing_the_tick_reports(sm: SM) -> None:
    _enable(sm, "mark_schemes")
    provider = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    line = LogLine("warning", "corpus_missing", "missing")
    result = _tick(sm, Scripted("mark_schemes", log=[line], needs_review=1), provider=provider)
    assert result == runner.TickResult(ran="mark_schemes", steps=1)
    assert _runs(sm)[-1]["status"] == "needs_review"
    assert provider.sent_admin_alerts == []


def test_a_sender_that_raises_changes_nothing_the_tick_reports(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_: object, **__: object) -> int:
        raise RuntimeError("sender bug")

    monkeypatch.setattr(runner, "send_due", explode)
    _enable(sm, "thresholds")
    result = _tick(sm, Scripted("thresholds"), provider=FakeEmailProvider())
    assert result == runner.TickResult(ran="thresholds", steps=1)
    assert _tick(sm, provider=FakeEmailProvider()) == runner.TickResult(ran=None, steps=0)


def test_send_due_gets_an_aware_now(sm: SM, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def record(_sm: object, provider: object, *, now: object) -> int:
        seen.append(now)
        return 0

    monkeypatch.setattr(runner, "send_due", record)
    _tick(sm, provider=FakeEmailProvider())
    assert len(seen) == 1
    assert cast("object", getattr(seen[0], "tzinfo", None)) is not None


def test_without_a_provider_nothing_is_sent(sm: SM, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def record(*a: object, **_: object) -> int:
        seen.append(a)
        return 0

    monkeypatch.setattr(runner, "send_due", record)
    _tick(sm)
    assert seen == []


# --- a busy sandbox -----------------------------------------------------------


@dataclass
class Busy:
    """Two steps; raises ``SandboxBusy`` while ``busy`` is true. The cursor counts saved steps."""

    id: JobId = "timetable"
    busy: bool = True
    seen: list[dict[str, JsonValue]] = field(default_factory=list)

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        self.seen.append(dict(cursor))
        if self.busy:
            raise SandboxBusy
        i = cast("int", cursor.get("i", 0))
        return StepResult(cursor={"i": i + 1}, log=(), done=i + 1 >= 2)


@pytest.fixture
def quick_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A busy run may be claimed again at once (in service it waits a minute)."""
    monkeypatch.setattr(limits, "SANDBOX_BUSY_RETRY_SECONDS", 0)


def _busy_ticks(sm: SM, job: Busy, n: int) -> None:
    for _ in range(n):
        assert _tick(sm, job) == runner.TickResult(ran="timetable", steps=1)


def _log_codes(sm: SM) -> list[str]:
    with sm() as s:
        return list(
            s.execute(sa.text("SELECT code FROM automation_run_steps ORDER BY seq")).scalars()
        )


@pytest.mark.usefixtures("quick_retry")
def test_a_busy_sandbox_gives_back_the_attempt_and_retries_the_same_cursor(sm: SM) -> None:
    _enable(sm, "timetable")
    job = Busy()
    _busy_ticks(sm, job, limits.STEP_ATTEMPTS + 2)
    run = _runs(sm)[-1]
    assert (run["status"], run["attempts"]) == ("running", 0)
    assert _job(sm, "timetable")["failures"] == 0
    assert _alerts(sm) == []
    assert _log_codes(sm) == []
    job.busy = False
    assert _tick(sm, job) == runner.TickResult(ran="timetable", steps=2)
    assert job.seen == [{}] * (limits.STEP_ATTEMPTS + 3) + [{"i": 1}]
    assert _runs(sm)[-1]["status"] == "ok"


@pytest.mark.usefixtures("quick_retry")
def test_a_busy_later_step_retries_that_step(sm: SM) -> None:
    _enable(sm, "timetable")
    job = Busy(busy=False)
    calls: list[int] = []

    def step(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        calls.append(1)
        if cursor:
            raise SandboxBusy
        return StepResult(cursor={"i": 1}, log=(), done=False)

    job.step = step  # type: ignore[method-assign]
    for _ in range(limits.STEP_ATTEMPTS + 1):
        _tick(sm, job)
    run = _runs(sm)[-1]
    assert (run["status"], run["step"], run["cursor"]) == ("running", 1, {"i": 1})
    assert _job(sm, "timetable")["failures"] == 0


@pytest.mark.usefixtures("quick_retry")
def test_a_sandbox_busy_too_long_is_shown_once_and_the_run_waits(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "SANDBOX_BUSY_TICKS", 3)
    _enable(sm, "timetable")
    job = Busy()
    _busy_ticks(sm, job, 2)
    assert _alerts(sm) == []
    _busy_ticks(sm, job, 3)
    assert _log_codes(sm) == ["sandbox_busy"]
    alert = _open(sm, "automation:timetable:sandbox_busy")
    assert alert is not None
    assert (alert["kind"], alert["severity"], alert["times"]) == ("sandbox_busy", "normal", 1)
    assert len(_alerts(sm)) == 1
    run = _runs(sm)[-1]
    assert (run["status"], run["attempts"]) == ("running", 0)
    job.busy = False
    _tick(sm, job)
    assert _runs(sm)[-1]["status"] == "needs_review", "a person sees the wait in the run"


@pytest.mark.usefixtures("quick_retry")
def test_a_busy_run_that_then_fails_closes_its_busy_alert(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "SANDBOX_BUSY_TICKS", 3)
    _enable(sm, "timetable")
    job = Busy()
    _busy_ticks(sm, job, 3)
    assert _open(sm, "automation:timetable:sandbox_busy") is not None

    def broken(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        raise RuntimeError("source down")

    job.step = broken  # type: ignore[method-assign]
    for _ in range(limits.STEP_ATTEMPTS):
        _tick(sm, job)
    assert _runs(sm)[-1]["status"] == "failed"
    assert _open(sm, "automation:timetable:sandbox_busy") is None, "the failed alert replaces it"
    assert _open(sm, "automation:timetable:failed") is not None


@pytest.mark.usefixtures("quick_retry")
def test_the_busy_count_starts_over_after_a_saved_step(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "SANDBOX_BUSY_TICKS", 3)
    _enable(sm, "timetable")
    state = {"busy": 2}

    def step(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        if state["busy"]:
            state["busy"] -= 1
            raise SandboxBusy
        state["busy"] = 2
        i = cast("int", cursor.get("i", 0))
        return StepResult(cursor={"i": i + 1}, log=(), done=i + 1 >= 3)

    job = Busy()
    job.step = step  # type: ignore[method-assign]
    for _ in range(8):
        _tick(sm, job)
    assert _alerts(sm) == []
    assert "sandbox_busy" not in _log_codes(sm)


def test_a_busy_tick_that_lost_its_lease_writes_nothing(sm: SM) -> None:
    _enable(sm, "timetable")
    _set(sm, "UPDATE automation_jobs SET failures = 0")

    def lose(ctx: JobContext) -> None:
        _set(sm, "UPDATE automation_runs SET attempts = 2 WHERE id = :r", r=ctx.lease.run_id)
        _expire(sm, ctx.lease.run_id)

    job = Busy()
    inner = job.step

    def step(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        lose(ctx)
        return inner(ctx, cursor)

    job.step = step  # type: ignore[method-assign]
    _tick(sm, job)
    assert _runs(sm)[-1]["attempts"] == 2, "the attempt is given back only by the lease holder"


def test_a_busy_tick_whose_run_was_taken_over_writes_nothing(sm: SM) -> None:
    """The new holder's live lease is not the old holder's to cut or count."""
    _enable(sm, "timetable")
    held: list[Lease] = []

    def step(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        _expire(sm, ctx.lease.run_id)
        taken = runner.claim(sm)
        assert taken is not None
        held.append(taken)
        raise SandboxBusy

    job = Busy()
    job.step = step  # type: ignore[method-assign]
    _tick(sm, job)
    run = _runs(sm)[-1]
    assert run["lease_token"] == held[0].token
    assert run["attempts"] == 2, "the new holder's attempt stands"
    assert "sandbox_busy" not in cast("dict[str, object]", run["summary"])


def test_a_busy_run_lets_another_due_job_run_meanwhile(sm: SM) -> None:
    """The busy run is the oldest open run; it must not take every tick from other jobs."""
    _enable(sm, "timetable")
    busy = Busy()
    assert _tick(sm, busy).ran == "timetable"
    _enable(sm, "thresholds")
    other = Scripted("thresholds")
    result = runner.tick(
        sm, {"timetable": busy, "thresholds": other}, clock=Clock(), fetch=FETCH, store=STORE
    )
    assert result == runner.TickResult(ran="thresholds", steps=1)
    assert len(busy.seen) == 1
    _set(sm, "UPDATE automation_runs SET lease_until = now() WHERE job_id = 'timetable'")
    assert _tick(sm, busy).ran == "timetable", "the busy run comes back after its wait"


@pytest.mark.usefixtures("quick_retry")
def test_two_busy_runs_never_hold_off_a_due_job(sm: SM) -> None:
    """Busy-waiting runs come after due jobs, on every tick."""
    jobs: dict[str, Job] = {
        "timetable": Busy("timetable"),
        "thresholds": Busy("thresholds"),
        "link_check": Scripted("link_check"),
    }

    def tick() -> JobId | None:
        return runner.tick(sm, jobs, clock=Clock(), fetch=FETCH, store=STORE).ran  # type: ignore[arg-type]

    _enable(sm, "timetable")
    assert tick() == "timetable"
    _enable(sm, "thresholds")
    assert tick() == "thresholds", "a due job wins over a busy-waiting run"
    _enable(sm, "link_check")
    assert tick() == "link_check", "a due job wins over two busy-waiting runs"
    assert tick() in {"timetable", "thresholds"}, "a busy run comes back once nothing is due"


@pytest.mark.usefixtures("quick_retry")
def test_a_claimable_run_wins_over_an_older_busy_run(sm: SM) -> None:
    _enable(sm, "timetable")
    busy = Busy("timetable")
    assert _tick(sm, busy).ran == "timetable"
    with sm.begin() as session:
        runner.queue_run(session, "link_check", trigger="manual", admin_id=None)
    jobs = {"timetable": busy, "link_check": Scripted("link_check")}
    result = runner.tick(sm, jobs, clock=Clock(), fetch=FETCH, store=STORE)  # type: ignore[arg-type]
    assert result.ran == "link_check"


@pytest.mark.usefixtures("quick_retry")
def test_the_busy_alert_closes_when_a_step_saves(sm: SM, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "SANDBOX_BUSY_TICKS", 2)
    _enable(sm, "timetable")
    job = Busy()
    _busy_ticks(sm, job, 2)
    assert _open(sm, "automation:timetable:sandbox_busy") is not None
    state = {"saved": False}

    def step(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        if state["saved"]:
            raise SandboxBusy  # busy again, once: the count starts over below the limit
        state["saved"] = True
        return StepResult(cursor={"i": 1}, log=(), done=False)

    job.step = step  # type: ignore[method-assign]
    _tick(sm, job)
    assert _runs(sm)[-1]["status"] == "running"
    assert _open(sm, "automation:timetable:sandbox_busy") is None, "the saved step ended the wait"


@pytest.mark.usefixtures("quick_retry")
def test_a_wait_the_busy_alert_covered_raises_no_second_review_alert(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "SANDBOX_BUSY_TICKS", 2)
    _enable(sm, "timetable")
    job = Busy()
    _busy_ticks(sm, job, 2)
    job.busy = False
    _tick(sm, job)
    assert _runs(sm)[-1]["status"] == "needs_review"
    assert _open(sm, "automation:timetable:sandbox_busy") is None
    assert _open(sm, "automation:timetable:needs_review") is None


@pytest.mark.usefixtures("quick_retry")
def test_a_review_item_besides_the_wait_still_raises_the_review_alert(
    sm: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "SANDBOX_BUSY_TICKS", 2)
    _enable(sm, "timetable")
    job = Busy()
    _busy_ticks(sm, job, 2)

    def step(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        return StepResult(cursor={"i": 1}, log=(), done=True, needs_review=1)

    job.step = step  # type: ignore[method-assign]
    _tick(sm, job)
    alert = _open(sm, "automation:timetable:needs_review")
    assert alert is not None
    assert "1 item(s)" in cast("str", alert["body"])


def test_a_failed_manual_run_of_a_disabled_job_adds_no_failure(sm: SM) -> None:
    """Failures count runs the schedule started; Run now while the job is off does not."""
    _set(sm, "UPDATE automation_jobs SET failures = 0, enabled = false")
    due = _job(sm, "link_check")["next_due_at"]
    with sm.begin() as session:
        runner.queue_run(session, "link_check", trigger="manual", admin_id=None)
    job = Scripted("link_check", fail=True)
    for _ in range(limits.STEP_ATTEMPTS):
        _tick(sm, job)
    assert _runs(sm)[-1]["status"] == "failed"
    assert (_job(sm, "link_check")["failures"], _job(sm, "link_check")["next_due_at"]) == (0, due)
    alert = _open(sm, "automation:link_check:failed")
    assert alert is not None, "a person still hears the manual run failed"
    assert alert["severity"] == "normal"
