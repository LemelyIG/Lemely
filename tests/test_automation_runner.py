"""Automation runs under a lease: claims, cursors, the tick (phase 4 plan, Task 2).

Every test runs against a throwaway database migrated to head. The lease races
use separate real connections; the clock is faked where the database clock is
not the subject.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, cast

import pytest
import sqlalchemy as sa

from lemely.reference_admin import limits
from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.types import (
    JobContext,
    JobId,
    Lease,
    LogLine,
    StepResult,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore

    SM = sessionmaker[Session]

ALL_JOBS: tuple[JobId, ...] = (
    "thresholds",
    "mark_schemes",
    "timetable",
    "anomaly_scan",
    "link_check",
    "corpus_gc",
)
FETCH = cast("SafeFetch", object())
STORE = cast("CorpusStore", object())


class Clock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


@dataclass
class Counter:
    """A job of ``n`` steps; the cursor counts the saved steps."""

    id: JobId
    n: int = 3
    calls: list[dict[str, object]] = field(default_factory=list)
    contexts: list[JobContext] = field(default_factory=list)
    before: Callable[[int], None] | None = None
    needs_review: int = 0

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        self.calls.append(dict(cursor))
        self.contexts.append(ctx)
        i = cast("int", cursor.get("i", 0))
        if self.before is not None:
            self.before(i)
        return StepResult(
            cursor={**cursor, "i": i + 1},
            log=[LogLine("ok", "counted", f"step {i}")],
            done=i + 1 >= self.n,
            needs_review=self.needs_review,
        )


def _tick(sm: SM, *jobs: Counter, clock: Callable[[], float] | None = None) -> runner.TickResult:
    return runner.tick(
        sm, {j.id: j for j in jobs}, clock=clock or Clock(), fetch=FETCH, store=STORE
    )


def _enable(sm: SM, *jobs: str, due: bool = True) -> None:
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE automation_jobs SET enabled = true, next_due_at = now() "
                "+ CASE WHEN :due THEN interval '-1 minute' ELSE interval '1 day' END "
                "WHERE id = ANY(:jobs)"
            ),
            {"jobs": list(jobs), "due": due},
        )


def _set(sm: SM, sql: str, **params: object) -> None:
    with sm.begin() as s:
        s.execute(sa.text(sql), params)


def _runs(sm: SM) -> list[dict[str, object]]:
    with sm() as s:
        rows = s.execute(sa.text("SELECT * FROM automation_runs ORDER BY created_at, id"))
        return [dict(r) for r in rows.mappings()]


def _job(sm: SM, job: str) -> dict[str, object]:
    with sm() as s:
        row = s.execute(sa.text("SELECT * FROM automation_jobs WHERE id = :j"), {"j": job})
        return dict(row.mappings().one())


def _steps(sm: SM, run: object) -> list[tuple[str, str, str]]:
    with sm() as s:
        rows = s.execute(
            sa.text(
                "SELECT level, code, message FROM automation_run_steps WHERE run_id = :r "
                "ORDER BY seq"
            ),
            {"r": run},
        )
        return [(r.level, r.code, r.message) for r in rows]


def _db_now(sm: SM) -> datetime:
    with sm() as s:
        return cast("datetime", s.execute(sa.text("SELECT now()")).scalar_one())


def _expire(sm: SM, run: uuid.UUID) -> None:
    _set(
        sm,
        "UPDATE automation_runs SET lease_until = now() - interval '1 second' "
        "WHERE id = :r AND lease_token IS NOT NULL",
        r=run,
    )


def _minutes_until_due(sm: SM, job: str) -> float:
    with sm() as s:
        gap = s.execute(
            sa.text("SELECT next_due_at - now() FROM automation_jobs WHERE id = :j"), {"j": job}
        ).scalar_one()
    return cast("timedelta", gap).total_seconds() / 60


def _result(i: int, *, done: bool = False, log: Iterable[LogLine] = ()) -> StepResult:
    return StepResult(cursor={"i": i}, log=list(log), done=done)


# --- claims ------------------------------------------------------------------


def test_two_ticks_claim_different_jobs(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds", "timetable")
    with sm() as s1, sm() as s2:
        a = runner.claim_in(s1)  # holds its job row until it commits
        b = runner.claim_in(s2)
        assert a is not None
        assert b is not None
        assert a.job_id != b.job_id
        assert {a.job_id, b.job_id} == {"thresholds", "timetable"}
        assert a.token != b.token
        s1.commit()
        s2.commit()
    assert runner.claim(sm) is None
    assert sorted(str(r["status"]) for r in _runs(sm)) == ["running", "running"]


def test_one_job_is_never_run_twice_at_once(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    with sm() as s1, sm() as s2:
        s2.execute(sa.text("SET lock_timeout = '1s'"))  # a waiting claim would fail here
        assert runner.claim_in(s1) is not None
        assert runner.claim_in(s2) is None
        s1.commit()
        s2.rollback()
    assert runner.claim(sm) is None  # the lease is live
    assert len(_runs(sm)) == 1


def test_concurrent_ticks_run_each_step_once(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    job = Counter("thresholds", n=3, before=lambda _i: time.sleep(0.2))
    barrier = threading.Barrier(6)
    results: list[runner.TickResult] = []
    errors: list[BaseException] = []

    def go() -> None:
        try:
            barrier.wait()
            results.append(_tick(sm, job, clock=time.monotonic))
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors
    assert sorted((r.ran or "", r.steps) for r in results) == [("", 0)] * 5 + [("thresholds", 3)]
    assert job.calls == [{}, {"i": 1}, {"i": 2}]
    [run] = _runs(sm)
    assert run["status"] == "ok"


def test_expired_lease_resumes_at_the_saved_cursor(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    lease = runner.claim(sm)
    assert lease is not None
    assert lease.step == 0
    assert runner.save_step(sm, lease, _result(1))
    _expire(sm, lease.run_id)
    again = runner.claim(sm)
    assert again is not None
    assert (again.run_id, again.step) == (lease.run_id, 1)
    assert again.token != lease.token
    _expire(sm, lease.run_id)
    job = Counter("thresholds", n=3)
    assert _tick(sm, job) == runner.TickResult(ran="thresholds", steps=2)
    assert job.calls == [{"i": 1}, {"i": 2}]
    [run] = _runs(sm)
    assert (run["status"], run["step"], run["cursor"]) == ("ok", 3, {"i": 3})


def test_old_holder_cannot_save_after_takeover(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    old = runner.claim(sm)
    assert old is not None
    new = runner.claim(sm, now=_db_now(sm) + timedelta(seconds=121))
    assert new is not None
    assert new.run_id == old.run_id
    assert new.token != old.token

    assert runner.save_step(sm, old, _result(9, done=True, log=[LogLine("ok", "x", "y")])) is False
    runner.fail_step(sm, old, RuntimeError("late"))
    [run] = _runs(sm)
    assert (run["status"], run["step"], run["cursor"], run["attempts"]) == ("running", 0, {}, 2)
    assert run["lease_token"] == new.token
    assert _steps(sm, old.run_id) == []

    assert runner.save_step(sm, new, _result(1)) is True
    # a save must name the step it ran: the same lease cannot save step 0 twice
    assert runner.save_step(sm, new, _result(2)) is False


def test_lost_lease_after_expiry_cannot_save(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    lease = runner.claim(sm)
    assert lease is not None
    _expire(sm, lease.run_id)
    assert runner.save_step(sm, lease, _result(1)) is False
    assert _runs(sm)[0]["cursor"] == {}


def test_process_killing_step_fails_after_three_claims(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    first = runner.claim(sm)
    assert first is not None
    for attempt in (2, 3):
        _expire(sm, first.run_id)  # the step killed the process; nothing saved
        lease = runner.claim(sm)
        assert lease is not None
        assert lease.run_id == first.run_id
        assert _runs(sm)[0]["attempts"] == attempt
    _expire(sm, first.run_id)
    assert runner.claim(sm) is None
    [run] = _runs(sm)
    assert run["status"] == "failed"
    assert run["finished_at"] is not None
    assert run["lease_token"] is None
    assert _steps(sm, first.run_id) == [("error", "attempts_exhausted", "Step 0 failed 3 times")]
    job = _job(sm, "thresholds")
    assert job["failures"] == 1
    assert 14 < _minutes_until_due(sm, "thresholds") <= 15


def test_step_is_repeated_not_skipped_after_a_crash_before_save(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    job = Counter("thresholds", n=3)
    lease = runner.claim(sm)
    assert lease is not None
    assert runner.save_step(sm, lease, _result(1))
    # the next step does its work, then the process dies before the save
    job.step(cast("JobContext", None), {"i": 1})
    _expire(sm, lease.run_id)
    assert _tick(sm, job).steps == 2
    assert job.calls == [{"i": 1}, {"i": 1}, {"i": 2}]
    assert _runs(sm)[0]["status"] == "ok"


# --- the tick ----------------------------------------------------------------


def test_no_step_starts_after_45s(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    clock = Clock()

    def slow(_i: int) -> None:
        clock.t += 20

    job = Counter("thresholds", n=10, before=slow)
    assert _tick(sm, job, clock=clock) == runner.TickResult(ran="thresholds", steps=3)
    assert [c.deadline for c in job.contexts] == [30, 50, 70]
    [run] = _runs(sm)
    assert (run["status"], run["cursor"]) == ("running", {"i": 3})
    assert run["lease_token"] is None  # released: the next tick goes on at once
    again = runner.claim(sm)
    assert again is not None
    assert (again.run_id, again.step) == (run["id"], 3)


def test_disable_stops_before_the_next_step(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")

    def disable_after_first(i: int) -> None:
        if i == 0:
            _set(sm, "UPDATE automation_jobs SET enabled = false WHERE id = 'thresholds'")

    job = Counter("thresholds", n=3, before=disable_after_first)
    assert _tick(sm, job).steps == 1
    [run] = _runs(sm)
    assert (run["status"], run["cursor"], run["lease_token"]) == ("running", {"i": 1}, None)
    assert runner.claim(sm) is None  # waits for the job to be enabled again

    # Run now continues it while the job stays disabled
    with sm.begin() as s:
        assert runner.queue_run(
            s, "thresholds", trigger="manual", admin_id=None
        ) == runner.QueuedRun(cast("uuid.UUID", run["id"]), changed=True)
    assert _tick(sm, job).steps == 2
    assert _runs(sm)[0]["status"] == "ok"


def test_manual_run_of_a_disabled_job_runs_every_step(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        runner.queue_run(s, "timetable", trigger="manual", admin_id=None)
    job = Counter("timetable", n=3)
    assert _tick(sm, job) == runner.TickResult(ran="timetable", steps=3)
    assert _runs(sm)[0]["status"] == "ok"
    assert _job(sm, "timetable")["enabled"] is False


def test_fresh_install_runs_nothing(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _set(sm, "UPDATE automation_jobs SET next_due_at = now() - interval '1 day'")
    jobs = [Counter(j) for j in ALL_JOBS]
    assert _tick(sm, *jobs) == runner.TickResult(ran=None, steps=0)
    assert runner.claim(sm) is None
    assert _runs(sm) == []
    assert all(j.calls == [] for j in jobs)


def test_done_finishes_the_run_and_schedules_the_next(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "timetable")
    _set(sm, "UPDATE automation_jobs SET failures = 2 WHERE id = 'timetable'")
    assert _tick(sm, Counter("timetable", n=2)).steps == 2
    [run] = _runs(sm)
    assert run["status"] == "ok"
    assert run["finished_at"] is not None
    assert run["lease_token"] is None
    assert run["summary"] == {"found": 0, "needs_review": 0}
    job = _job(sm, "timetable")
    assert job["failures"] == 0
    assert job["cursor"] == {"i": 2}  # the next run starts from the finished cursor
    assert 1439 < _minutes_until_due(sm, "timetable") <= 1440
    assert _steps(sm, run["id"]) == [("ok", "counted", "step 0"), ("ok", "counted", "step 1")]

    _set(sm, "UPDATE automation_jobs SET next_due_at = now() WHERE id = 'timetable'")
    job2 = Counter("timetable", n=3, needs_review=1)
    assert _tick(sm, job2).steps == 1
    assert job2.calls == [{"i": 2}]
    assert _runs(sm)[1]["status"] == "needs_review"
    assert _runs(sm)[1]["summary"] == {"found": 0, "needs_review": 1}


def _draft_for(run: object, sm: SM) -> None:
    _set(
        sm,
        "INSERT INTO reference_drafts (dataset, key_id, natural_key, op, payload, origin, "
        "automation_run_id, staged_payload) VALUES ('grade_thresholds', :k, '{}', 'upsert', "
        "'{}', 'automation:thresholds', :r, '{}')",
        k=uuid.uuid4().hex,
        r=run,
    )


def test_follow_up_is_not_queued_while_anomaly_scan_is_disabled(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")

    def stage(_i: int) -> None:
        [open_run] = [r for r in _runs(sm) if r["status"] == "running"]
        _draft_for(open_run["id"], sm)

    assert _tick(sm, Counter("thresholds", n=1, before=stage)).steps == 1
    assert [r["job_id"] for r in _runs(sm)] == ["thresholds"]

    _enable(sm, "anomaly_scan", due=False)
    _enable(sm, "thresholds")
    assert _tick(sm, Counter("thresholds", n=1)).steps == 1  # no draft → no follow-up
    assert [r["job_id"] for r in _runs(sm)] == ["thresholds", "thresholds"]

    _enable(sm, "thresholds")
    assert _tick(sm, Counter("thresholds", n=1, before=stage)).steps == 1
    runs = _runs(sm)
    assert [(r["job_id"], r["trigger"], r["status"]) for r in runs[2:]] == [
        ("thresholds", "cron", "ok"),
        ("anomaly_scan", "follow_up", "queued"),
    ]


def test_backoff_is_bounded(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "timetable")
    expected = {0: 15, 1: 30, 2: 60, 5: 480, 6: 960, 7: 1440, 40: 1440}  # interval 1440
    for failures, minutes in expected.items():
        _set(
            sm,
            "UPDATE automation_jobs SET failures = :f, next_due_at = now() WHERE id = 'timetable'",
            f=failures,
        )
        lease = runner.claim(sm)
        assert lease is not None
        _set(sm, "UPDATE automation_runs SET attempts = 3 WHERE id = :r", r=lease.run_id)
        runner.fail_step(sm, lease, RuntimeError("boom"))
        assert _job(sm, "timetable")["failures"] == failures + 1
        assert minutes - 1 < _minutes_until_due(sm, "timetable") <= minutes, failures
    assert all(r["status"] == "failed" for r in _runs(sm))


def test_failed_step_releases_the_lease_for_a_retry(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    lease = runner.claim(sm)
    assert lease is not None
    runner.fail_step(sm, lease, ValueError("x"))
    [run] = _runs(sm)
    assert (run["status"], run["lease_token"], run["attempts"]) == ("running", None, 1)
    retry = runner.claim(sm)
    assert retry is not None
    assert (retry.run_id, retry.step) == (lease.run_id, 0)


class Crash(BaseException):
    """A step that takes the process down: nothing records it."""


def test_a_failing_later_step_runs_three_times_never_four(migrated_sessionmaker: SM) -> None:
    """A7: the step a tick reaches after a save counts an attempt like a claimed one."""
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    tries: list[int] = []

    def fail_step_1(i: int) -> None:
        if i == 1:
            tries.append(i)
            raise ValueError(i)

    job = Counter("thresholds", n=3, before=fail_step_1)
    for _ in range(3):
        assert _tick(sm, job).ran == "thresholds"
    [run] = _runs(sm)
    assert run["status"] == "failed"
    assert len(tries) == 3
    assert _tick(sm, job).ran is None
    assert len(tries) == 3


def test_a_later_step_killing_the_process_fails_after_three_attempts(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    tries: list[int] = []

    def crash_step_1(i: int) -> None:
        if i == 1:
            tries.append(i)
            raise Crash

    job = Counter("thresholds", n=3, before=crash_step_1)
    for _ in range(3):
        with pytest.raises(Crash):
            _tick(sm, job)
        _expire(sm, _runs(sm)[0]["id"])  # type: ignore[arg-type]
    assert _tick(sm, job).ran is None
    [run] = _runs(sm)
    assert run["status"] == "failed"
    assert len(tries) == 3


def test_an_old_step_cannot_fail_or_release_the_run(migrated_sessionmaker: SM) -> None:
    """Same token, later step: a stale step-0 holder touches nothing."""
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    lease = runner.claim(sm)
    assert lease is not None
    assert runner.save_step(sm, lease, _result(1))
    before = _runs(sm)
    runner.fail_step(sm, lease, ValueError("x"))
    runner._release(sm, lease)
    assert _runs(sm) == before
    assert _steps(sm, lease.run_id) == []


def test_a_lease_that_ran_out_between_steps_starts_no_further_step(
    migrated_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    job = Counter("thresholds", n=3)
    may_step = runner._may_step
    checks: list[int] = []

    def expire_after_the_first_save(sm_: SM, lease: Lease) -> bool:
        checks.append(lease.step)
        if lease.step == 1:
            _expire(sm_, lease.run_id)
        return may_step(sm_, lease)

    monkeypatch.setattr(runner, "_may_step", expire_after_the_first_save)
    assert _tick(sm, job).steps == 1
    assert job.calls == [{}]
    [run] = _runs(sm)
    assert (run["step"], run["attempts"]) == (1, 0)


def test_an_expired_lease_cannot_fail_the_run(migrated_sessionmaker: SM) -> None:
    """Nobody took the run over yet, but the holder's time is up: it records nothing."""
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    lease = runner.claim(sm)
    assert lease is not None
    _expire(sm, lease.run_id)
    before = _runs(sm)
    runner.fail_step(sm, lease, ValueError("x"))
    assert _runs(sm) == before
    assert _steps(sm, lease.run_id) == []
    _set(sm, "UPDATE automation_runs SET attempts = 3")
    runner.fail_step(sm, lease, ValueError("x"))
    assert _runs(sm)[0]["status"] == "running"


def test_run_now_on_an_open_run_returns_it(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        first = runner.queue_run(s, "thresholds", trigger="manual", admin_id=None)
    assert first.changed
    with sm.begin() as s:
        assert runner.queue_run(s, "thresholds", trigger="manual", admin_id=None) == replace(
            first, changed=False
        )
    assert len(_runs(sm)) == 1

    # an open cron run of a job that was then disabled: Run now makes it a manual run
    _enable(sm, "timetable")
    cron = runner.claim(sm)
    assert cron is not None
    assert cron.job_id == "thresholds"  # the queued run is older
    _set(sm, "UPDATE automation_runs SET lease_token = NULL, lease_until = NULL")
    _set(sm, "UPDATE automation_runs SET status = 'ok', finished_at = now()")
    timetable = runner.claim(sm)
    assert timetable is not None
    assert timetable.job_id == "timetable"
    _set(sm, "UPDATE automation_jobs SET enabled = false WHERE id = 'timetable'")
    with sm.begin() as s:
        same = runner.queue_run(s, "timetable", trigger="manual", admin_id=None)
    assert same == runner.QueuedRun(timetable.run_id, changed=True)
    assert [r["trigger"] for r in _runs(sm) if r["id"] == same.id] == ["manual"]


def test_queue_run_of_an_unknown_job_is_refused(migrated_sessionmaker: SM) -> None:
    from lemely.reference_admin.errors import AdminError

    with migrated_sessionmaker.begin() as s, pytest.raises(AdminError) as err:
        runner.queue_run(s, cast("JobId", "nope"), trigger="manual", admin_id=None)
    assert err.value.code == "not_found"


def test_exception_text_is_not_stored(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")

    def explode(_i: int) -> None:
        raise RuntimeError("token=hunter2 body <html>secret</html> at /srv/x.py line 9")

    assert _tick(sm, Counter("thresholds", before=explode)).steps == 1
    [run] = _runs(sm)
    assert (run["status"], run["attempts"], run["lease_token"]) == ("running", 1, None)
    assert _steps(sm, run["id"]) == [("error", "step_failed", "RuntimeError")]
    with sm() as s:
        dump = s.execute(
            sa.text(
                "SELECT (SELECT coalesce(string_agg(code || message, ''), '') "
                "FROM automation_run_steps) || (SELECT string_agg(summary::text || "
                "cursor::text, '') FROM automation_runs)"
            )
        ).scalar_one()
    assert "hunter2" not in dump
    assert "secret" not in dump


def test_unknown_job_fails_the_step(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "corpus_gc")
    assert _tick(sm) == runner.TickResult(ran="corpus_gc", steps=0)
    [run] = _runs(sm)
    assert _steps(sm, run["id"]) == [("error", "job_unavailable", "corpus_gc")]
    assert run["lease_token"] is None


def test_log_is_truncated_past_500_lines(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _enable(sm, "thresholds")
    lease = runner.claim(sm)
    assert lease is not None
    line = LogLine("warning", "c" * 80, "m" * 400, 5)
    assert runner.save_step(sm, lease, StepResult({"i": 1}, [line] * 499, False))
    lease = runner.claim(sm, now=_db_now(sm) + timedelta(seconds=121))
    assert lease is not None
    assert runner.save_step(sm, lease, StepResult({"i": 2}, [line] * 3, False))
    steps = _steps(sm, lease.run_id)
    assert len(steps) == 500
    assert steps[-1] == ("warning", "log_truncated", "Log truncated at 500 lines")
    assert steps[0] == ("warning", "c" * 64, "m" * 300)
    lease = runner.claim(sm, now=_db_now(sm) + timedelta(seconds=250))
    assert lease is not None
    assert runner.save_step(sm, lease, StepResult({"i": 3}, [line], True))
    assert len(_steps(sm, lease.run_id)) == 500


def test_old_runs_are_pruned_unless_a_pending_draft_names_them(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        ids = [
            s.execute(
                sa.text(
                    "INSERT INTO automation_runs (job_id, trigger, status, created_at, "
                    "finished_at) VALUES ('thresholds', 'cron', 'ok', now() - :age, now()) "
                    "RETURNING id"
                ),
                {"age": timedelta(days=days)},
            ).scalar_one()
            for days in (731, 731, 729)
        ]
    _draft_for(ids[1], sm)
    assert _tick(sm) == runner.TickResult(ran=None, steps=0)
    assert {r["id"] for r in _runs(sm)} == {ids[1], ids[2]}


def _old_run_with_steps(sm: SM, days: int, status: str = "ok") -> object:
    with sm.begin() as s:
        run = s.execute(
            sa.text(
                "INSERT INTO automation_runs (job_id, trigger, status, created_at, finished_at) "
                "VALUES ('thresholds', 'cron', :st, now() - :age, "
                "CASE WHEN CAST(:st AS varchar) IN ('queued', 'running') THEN NULL "
                "ELSE now() END) RETURNING id"
            ),
            {"st": status, "age": timedelta(days=days)},
        ).scalar_one()
        for seq in (1, 2):
            s.execute(
                sa.text(
                    "INSERT INTO automation_run_steps (run_id, seq, at, level, code, message) "
                    "VALUES (:r, :q, now() - :age, 'ok', 'fetched', 'one line')"
                ),
                {"r": run, "q": seq, "age": timedelta(days=days)},
            )
    return run


def test_a_closed_runs_log_is_dropped_after_90_days_but_the_run_is_kept(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    old, recent = _old_run_with_steps(sm, 91), _old_run_with_steps(sm, 89)
    assert _tick(sm) == runner.TickResult(ran=None, steps=0)
    assert {r["id"] for r in _runs(sm)} == {old, recent}
    assert _steps(sm, old) == []
    assert len(_steps(sm, recent)) == 2


def test_log_prune_skips_open_runs_and_goes_in_batches(
    migrated_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    sm = migrated_sessionmaker
    open_run = _old_run_with_steps(sm, 91, status="queued")
    closed = [_old_run_with_steps(sm, 91 + i, status="failed") for i in range(2)]
    monkeypatch.setattr(limits, "RUN_PRUNE_BATCH", 1)
    assert [runner.prune_run_steps(sm) for _ in range(3)] == [1, 1, 0]
    assert all(_steps(sm, run) == [] for run in closed)
    assert len(_steps(sm, open_run)) == 2


def test_run_now_while_a_claim_holds_the_due_job_does_not_deadlock(
    migrated_sessionmaker: SM, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The claim locks the due job, then inserts its run; Run now inserts without the job lock.

    Run now's foreign-key check needs KEY SHARE on the job row, which FOR NO KEY UPDATE
    leaves free; with FOR UPDATE each would wait on the other (40P01). The partial
    unique index still leaves exactly one open run.
    """
    sm = migrated_sessionmaker
    _enable(sm, "link_check")
    locked, go, inserted, commit = (threading.Event() for _ in range(4))
    errors: list[BaseException] = []
    leases: list[Lease | None] = []
    queued: list[uuid.UUID] = []
    original = runner._job_cursor

    def paused(job_id: str) -> sa.ScalarSelect[dict[str, object]]:
        if threading.current_thread().name == "tick":
            locked.set()  # the job row is locked: the claim is about to insert its run
            go.wait(10)
        return original(job_id)

    monkeypatch.setattr(runner, "_job_cursor", paused)

    def tick() -> None:
        try:
            leases.append(runner.claim(sm))
        except BaseException as exc:  # reported by the main thread
            errors.append(exc)

    def run_now() -> None:
        try:
            locked.wait(10)
            with sm.begin() as s:
                queued.append(runner.queue_run(s, "link_check", trigger="manual", admin_id=None).id)
                inserted.set()
                commit.wait(10)  # the claim's insert meets this uncommitted run
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=tick, name="tick"), threading.Thread(target=run_now)]
    for t in threads:
        t.start()
    inserted.wait(3)  # with FOR UPDATE, Run now's insert stays blocked here
    go.set()
    time.sleep(0.3)
    commit.set()
    for t in threads:
        t.join(30)
    assert errors == []
    open_runs = [r for r in _runs(sm) if r["status"] in ("queued", "running")]
    assert [r["id"] for r in open_runs] == queued
    lease = leases[0]
    assert lease is not None
    assert lease.run_id == queued[0], "the claim takes the Run now run instead of a second one"
