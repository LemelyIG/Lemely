"""Automation runs under a lease (phase 4 plan, Task 2).

A run moves through short steps. A tick claims one run, gets a lease token
valid for ``LEASE_SECONDS``, and runs steps until the job is done, the lease is
lost, or ``TICK_START_SECONDS`` have passed. Each step's result is saved only
while the lease is still held and names the step it ran, so a tick that lost
its lease (or ran past it) saves nothing and the next holder repeats the step
from the last saved cursor: a step's effect lands once. Attempts are counted at
claim, so a step that kills the process still fails the run after
``STEP_ATTEMPTS`` claims (A7).

Times come from the database clock. Nothing here publishes or writes reference
data; the run log keeps codes, counts and exception class names only.

Alerts (Task 10) are written in the transaction that closes or saves the run, so a
tick that lost its lease raises nothing. Each sits in a savepoint: an alert that
cannot be written is logged and the run's result still commits. A run failing its
last attempt raises ``automation:<job>:failed`` (high from the third failure in a
row); a finished run resolves it; a run needing review raises one normal alert per
job; a saved step logging a source event (``SOURCE_EVENTS``) raises a high one.
Titles and bodies are fixed wording and counts, never log text. Every tick ends by
mailing due alerts through :func:`~lemely.reference_admin.alerts.send_due`.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final, Literal, cast

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

from lemely.db.models.reference_admin import ReferenceDraft
from lemely.db.models.reference_automation import (
    OPEN_RUN_STATUSES,
    AutomationJob,
    AutomationRun,
    AutomationRunStep,
)
from lemely.reference_admin import limits
from lemely.reference_admin.alerts import (
    ADMIN_CONSOLE_URL,
    raise_alert,
    resolve_alert_by_key,
    send_due,
)
from lemely.reference_admin.automations.types import JobContext, Lease, LogLine
from lemely.reference_admin.errors import AdminError
from lemely.runtime.sandbox import SandboxBusy

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.auth.email import EmailProvider
    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import Job, JobId, StepResult, Trigger

log = structlog.get_logger(__name__)

_LEASE: Final = timedelta(seconds=limits.LEASE_SECONDS)
#: Queued (``follow_up``) after another job's run created or replaced a draft.
FOLLOW_UP_JOB: Final[JobId] = "anomaly_scan"
#: The partial unique index ``uq_automation_runs_open_job`` (one open run per job).
_OPEN_RUN_INDEX_WHERE: Final = sa.text("status IN ('queued', 'running')")
#: Bounds claim's "look again" after failing runs that ran out of attempts.
_CLAIM_LOOKS: Final = 20
#: Failures in a row past this add nothing to the wait (the interval caps it anyway).
_BACKOFF_MAX_DOUBLINGS: Final = 16

_CODE_MAX: Final = 64
# The tick locks job rows FOR NO KEY UPDATE (``key_share=True``): job ids never change,
# and Run now's run insert takes KEY SHARE on the job for its foreign key without the
# job lock, so FOR UPDATE here would deadlock against it.

#: The run summary's count of busy-sandbox tries of the current step.
_BUSY: Final = "sandbox_busy"
#: The run summary's count of busy waits that reached the limit (each is one review item).
_WAITS: Final = "sandbox_waits"
_MESSAGE_MAX: Final = 300

#: Where every automation alert points (the console's Automations screen, Task 12).
ALERT_LINK: Final = f"{ADMIN_CONSOLE_URL}/platform/automations"
#: Failed runs in a row from which the failure alert is high (plan Task 10).
FAILURES_HIGH: Final = 3
#: Warning codes a job logs for a source event an admin must see at once (high).
SOURCE_EVENTS: Final[Mapping[str, str]] = {
    "source_shrank": "Its source listed far fewer rows than last time; nothing was staged.",
    "index_changed": "Its source index page no longer matches the expected links.",
    "corpus_missing": "The bundled corpus is missing or unreadable.",
}
_LABELS: Final[Mapping[str, str]] = {
    "thresholds": "Grade thresholds",
    "mark_schemes": "Mark schemes",
    "timetable": "Exam timetable",
    "anomaly_scan": "Anomaly scan",
    "link_check": "Link check",
    "corpus_gc": "Corpus cleanup",
}


@dataclass(frozen=True)
class TickResult:
    """What one tick did: the job whose run it held, and the steps it started."""

    ran: JobId | None
    steps: int


@dataclass(frozen=True)
class QueuedRun:
    """The job's open run; ``changed`` when this call created it or made it manual."""

    id: uuid.UUID
    changed: bool


# --- claim -------------------------------------------------------------------


def claim(sm: sessionmaker[Session], *, now: datetime | None = None) -> Lease | None:
    """Claim the next run in its own transaction (see :func:`claim_in`)."""
    with sm.begin() as session:
        return claim_in(session, now=now)


def claim_in(session: Session, *, now: datetime | None = None) -> Lease | None:
    """Lease the oldest open run that nobody holds, else start the earliest due job.

    A run waiting on a busy sandbox comes last, after due jobs, so busy runs taking
    turns never hold off the other jobs. ``now`` replaces the database clock (tests);
    claims never wait on a lock held by another claim. Manual runs are claimed even
    when their job is disabled.
    """
    clock: sa.ColumnElement[datetime] = (
        sa.func.now() if now is None else sa.literal(now, sa.DateTime(timezone=True))
    )
    for _ in range(_CLAIM_LOOKS):
        run = _open_run(session, clock, busy=False)
        if run is None:
            started = _start_due(session, clock)
            if started == "again":
                continue
            if started is not None:
                return started
            run = _open_run(session, clock, busy=True)
            if run is None:
                return None
        if run.attempts >= limits.STEP_ATTEMPTS:
            _fail_run(
                session,
                run.id,
                run.job_id,
                clock=clock,
                line=LogLine(
                    "error",
                    "attempts_exhausted",
                    f"Step {run.step} failed {limits.STEP_ATTEMPTS} times",
                ),
            )
            continue
        token = uuid.uuid4()
        session.execute(
            sa.update(AutomationRun)
            .where(AutomationRun.id == run.id)
            .values(
                status="running",
                attempts=AutomationRun.attempts + 1,
                lease_token=token,
                lease_until=clock + _LEASE,
                started_at=sa.func.coalesce(AutomationRun.started_at, clock),
            )
        )
        return Lease(run.id, cast("JobId", run.job_id), token, run.step)
    return None


def _open_run(
    session: Session, clock: sa.ColumnElement[datetime], *, busy: bool
) -> sa.Row[tuple[uuid.UUID, str, int, int]] | None:
    """Lock the oldest claimable open run that is (or is not) in a busy-sandbox wait."""
    waiting = AutomationRun.summary.has_key(_BUSY)
    return session.execute(
        sa.select(
            AutomationRun.id, AutomationRun.job_id, AutomationRun.attempts, AutomationRun.step
        )
        .join(AutomationJob, AutomationJob.id == AutomationRun.job_id)
        .where(
            sa.or_(
                AutomationRun.status == "queued",
                sa.and_(
                    AutomationRun.status == "running",
                    sa.or_(
                        AutomationRun.lease_until.is_(None),
                        AutomationRun.lease_until <= clock,
                    ),
                ),
            ),
            sa.or_(AutomationJob.enabled, AutomationRun.trigger == "manual"),
            waiting if busy else ~waiting,
        )
        .order_by(AutomationRun.created_at, AutomationRun.id)
        .limit(1)
        .with_for_update(of=AutomationRun, skip_locked=True)
    ).one_or_none()


def _start_due(
    session: Session, clock: sa.ColumnElement[datetime]
) -> Lease | Literal["again"] | None:
    """Start a run of the earliest due job; ``"again"`` when a Run now beat it to the job."""
    job_id = session.execute(
        sa.select(AutomationJob.id)
        .where(
            AutomationJob.enabled,
            AutomationJob.next_due_at <= clock,
            ~sa.exists().where(
                AutomationRun.job_id == AutomationJob.id,
                AutomationRun.status.in_(OPEN_RUN_STATUSES),
            ),
        )
        .order_by(AutomationJob.next_due_at, AutomationJob.id)
        .limit(1)
        .with_for_update(of=AutomationJob, skip_locked=True, key_share=True)
    ).scalar_one_or_none()
    if job_id is None:
        return None
    token = uuid.uuid4()
    run_id = session.execute(
        pg_insert(AutomationRun)
        .values(
            job_id=job_id,
            trigger="cron",
            status="running",
            cursor=_job_cursor(job_id),
            attempts=1,
            lease_token=token,
            lease_until=clock + _LEASE,
            started_at=clock,
        )
        .on_conflict_do_nothing(
            index_elements=[AutomationRun.job_id], index_where=_OPEN_RUN_INDEX_WHERE
        )
        .returning(AutomationRun.id)
    ).scalar_one_or_none()
    if run_id is None:
        return "again"  # a Run now committed an open run for this job meanwhile
    return Lease(run_id, cast("JobId", job_id), token, 0)


def queue_run(
    session: Session, job_id: JobId, *, trigger: Trigger, admin_id: uuid.UUID | None
) -> QueuedRun:
    """Queue a run for the next tick, or return the job's open run (A6).

    Run now on an open cron or follow-up run makes it a manual run, so it goes on
    while the job is disabled. ``changed`` is decided under the run's lock; the job row
    is not locked, so this never waits on a tick that holds the run and then the job.
    The caller commits.
    """
    if (
        session.execute(sa.select(AutomationJob.id).where(AutomationJob.id == job_id)).first()
        is None
    ):
        raise AdminError("not_found", status=404)
    for _ in range(_CLAIM_LOOKS):
        open_run = session.execute(
            sa.select(AutomationRun.id, AutomationRun.trigger)
            .where(AutomationRun.job_id == job_id, AutomationRun.status.in_(OPEN_RUN_STATUSES))
            .with_for_update()
        ).one_or_none()
        if open_run is not None:
            promote = trigger == "manual" and open_run.trigger != "manual"
            if promote:
                session.execute(
                    sa.update(AutomationRun)
                    .where(AutomationRun.id == open_run.id)
                    .values(trigger="manual", triggered_by=admin_id)
                )
            return QueuedRun(cast("uuid.UUID", open_run.id), changed=promote)
        run_id = session.execute(
            pg_insert(AutomationRun)
            .values(
                job_id=job_id,
                trigger=trigger,
                triggered_by=admin_id,
                status="queued",
                cursor=_job_cursor(job_id),
            )
            .on_conflict_do_nothing(
                index_elements=[AutomationRun.job_id], index_where=_OPEN_RUN_INDEX_WHERE
            )
            .returning(AutomationRun.id)
        ).scalar_one_or_none()
        if run_id is not None:
            return QueuedRun(run_id, changed=True)
    raise AdminError("busy_retry", status=503)


def _job_cursor(job_id: str) -> sa.ScalarSelect[dict[str, object]]:
    """A new run starts from the cursor the job's last finished run left."""
    return sa.select(AutomationJob.cursor).where(AutomationJob.id == job_id).scalar_subquery()


# --- steps -------------------------------------------------------------------


def save_step(sm: sessionmaker[Session], lease: Lease, result: StepResult) -> bool:
    """Save a step's cursor and log while ``lease`` still holds the run.

    False, with nothing written, when the lease was lost, expired, or already
    saved this step. A ``done`` result finishes the run in the same transaction.
    """
    with sm.begin() as session:
        summary = session.execute(
            sa.update(AutomationRun)
            .where(
                AutomationRun.id == lease.run_id,
                AutomationRun.lease_token == lease.token,
                AutomationRun.lease_until > sa.func.now(),
                AutomationRun.step == lease.step,
                AutomationRun.status == "running",
            )
            .values(
                cursor=result.cursor,
                step=AutomationRun.step + 1,
                attempts=0,
                lease_until=sa.func.now() + _LEASE,
                # A saved step starts the busy-sandbox count over.
                summary=AutomationRun.summary.op("||")(
                    sa.func.jsonb_build_object(
                        "found",
                        _total("found", result.found),
                        "needs_review",
                        _total("needs_review", result.needs_review),
                    )
                ).op("-")(sa.literal(_BUSY, sa.Text)),
            )
            .returning(AutomationRun.summary)
        ).scalar_one_or_none()
        if summary is None:
            return False
        _append_log(session, lease.run_id, result.log)
        if summary.get(_WAITS):  # a step got through after a busy wait was shown: it ended
            _resolve(session, lease.job_id, "sandbox_busy")
        for code in sorted(
            {ln.code for ln in result.log if ln.level != "ok"} & SOURCE_EVENTS.keys()
        ):
            _raise(
                session,
                lease.job_id,
                code,
                kind=code,
                severity="high",
                title=f"{_label(lease.job_id)}: {code.replace('_', ' ')}",
                body=SOURCE_EVENTS[code],
            )
        if result.done:
            _finish(session, lease, cursor=result.cursor, summary=summary)
    return True


def _total(key: str, add: int) -> sa.ColumnElement[int]:
    return sa.func.coalesce(AutomationRun.summary[key].as_integer(), 0) + add


def _finish(
    session: Session, lease: Lease, *, cursor: dict[str, JsonValue], summary: dict[str, object]
) -> None:
    """Close a run whose last step was saved; schedule the job's next run.

    A busy wait shown by its own alert counts as a review item of the run but raises
    no second alert.
    """
    needs_review = cast("int", summary.get("needs_review", 0)) > 0
    items = cast("int", summary.get("needs_review", 0)) - cast("int", summary.get(_WAITS, 0))
    session.execute(
        sa.update(AutomationRun)
        .where(AutomationRun.id == lease.run_id)
        .values(
            status="needs_review" if needs_review else "ok",
            finished_at=sa.func.now(),
            lease_token=None,
            lease_until=None,
        )
    )
    interval = session.execute(
        sa.select(AutomationJob.interval_minutes)
        .where(AutomationJob.id == lease.job_id)
        .with_for_update(key_share=True)
    ).scalar_one()
    session.execute(
        sa.update(AutomationJob)
        .where(AutomationJob.id == lease.job_id)
        .values(
            failures=0,
            cursor=cursor,
            next_due_at=sa.func.now() + timedelta(minutes=interval),
        )
    )
    if lease.job_id != FOLLOW_UP_JOB and _drafted(session, lease.run_id):
        follow_up_enabled = session.execute(
            sa.select(AutomationJob.enabled).where(AutomationJob.id == FOLLOW_UP_JOB)
        ).scalar_one()
        if follow_up_enabled:
            queue_run(session, FOLLOW_UP_JOB, trigger="follow_up", admin_id=None)
    _resolve(session, lease.job_id, "failed")  # the busy alert closed as the step saved
    if items > 0:
        _raise(
            session,
            lease.job_id,
            "needs_review",
            kind="automation_needs_review",
            severity="normal",
            title=f"{_label(lease.job_id)} needs review",
            body=f"{items} item(s) of its last run need a person.",
        )


# --- alerts ------------------------------------------------------------------


def _label(job_id: str) -> str:
    return _LABELS.get(job_id, "An automation")


def _alert_key(job_id: str, what: str) -> str:
    return f"automation:{job_id}:{what}"


def _raise(
    session: Session,
    job_id: str,
    what: str,
    *,
    kind: str,
    severity: str,
    title: str,
    body: str,
) -> None:
    """Raise (or count a repeat of) the job's ``what`` alert inside its own savepoint."""
    _alert_write(
        session,
        lambda: raise_alert(
            session,
            dedupe_key=_alert_key(job_id, what),
            kind=kind,
            severity=severity,
            title=title,
            body=body,
            link=ALERT_LINK,
        ),
        what=what,
        job=job_id,
    )


def _resolve(session: Session, job_id: str, what: str) -> None:
    """Close the job's open ``what`` alert, if any, inside its own savepoint."""
    _alert_write(
        session,
        lambda: resolve_alert_by_key(session, _alert_key(job_id, what)),
        what=f"resolve_{what}",
        job=job_id,
    )


def _alert_write(session: Session, write: Callable[[], object], *, what: str, job: str) -> None:
    """Run one alert write in a savepoint; a failure is logged, never undoes the run."""
    try:
        with session.begin_nested():
            write()
    except SQLAlchemyError as exc:
        log.warning("automation_alert_not_written", job=job, alert=what, error=type(exc).__name__)


def _drafted(session: Session, run_id: uuid.UUID) -> bool:
    """The run created or replaced a draft (a replaced draft is a new row too)."""
    return (
        session.execute(
            sa.select(ReferenceDraft.id).where(ReferenceDraft.automation_run_id == run_id).limit(1)
        ).first()
        is not None
    )


def fail_step(sm: sessionmaker[Session], lease: Lease, exc: BaseException) -> None:
    """Record a step that raised: its exception class only, never its text."""
    log.warning(
        "automation_step_failed",
        job=lease.job_id,
        step=lease.step,
        error=type(exc).__name__,
    )
    _fail(sm, lease, LogLine("error", "step_failed", type(exc).__name__))


def _fail(sm: sessionmaker[Session], lease: Lease, line: LogLine) -> None:
    """Release the lease so the next tick retries; fail the run on its last attempt."""
    with sm.begin() as session:
        attempts = session.execute(
            sa.select(AutomationRun.attempts)
            .where(
                AutomationRun.id == lease.run_id,
                AutomationRun.lease_token == lease.token,
                AutomationRun.lease_until > sa.func.now(),
                AutomationRun.step == lease.step,
                AutomationRun.status == "running",
            )
            .with_for_update()
        ).scalar_one_or_none()
        if attempts is None:
            return  # the lease is gone: the run is someone else's now
        if attempts >= limits.STEP_ATTEMPTS:
            _fail_run(session, lease.run_id, lease.job_id, clock=sa.func.now(), line=line)
            return
        _append_log(session, lease.run_id, [line])
        session.execute(
            sa.update(AutomationRun)
            .where(AutomationRun.id == lease.run_id)
            .values(lease_token=None, lease_until=None)
        )


def _fail_run(
    session: Session,
    run_id: uuid.UUID,
    job_id: str,
    *,
    clock: sa.ColumnElement[datetime],
    line: LogLine,
) -> None:
    """Close a locked run as failed.

    A run the schedule started (cron, follow-up) counts as a failure in a row, and the
    job waits 15 min * 2^(failures before), at most its interval. A manual run's
    failure is alerted but leaves the count and the schedule alone: Run now on a
    disabled job must not build up failures for when it is enabled.
    """
    _append_log(session, run_id, [line])
    trigger = session.execute(
        sa.update(AutomationRun)
        .where(AutomationRun.id == run_id)
        .values(status="failed", finished_at=clock, lease_token=None, lease_until=None)
        .returning(AutomationRun.trigger)
    ).scalar_one()
    _resolve(session, job_id, "sandbox_busy")  # the run's wait is over: the failure says the rest
    if trigger == "manual":
        _raise(
            session,
            job_id,
            "failed",
            kind="automation_failed",
            severity="normal",
            title=f"{_label(job_id)} failed",
            body=(
                f"Its manual run failed after {limits.STEP_ATTEMPTS} attempts. "
                "The run log names the step."
            ),
        )
        return
    job = session.execute(
        sa.select(AutomationJob.interval_minutes, AutomationJob.failures)
        .where(AutomationJob.id == job_id)
        .with_for_update(key_share=True)
    ).one()
    wait = min(
        job.interval_minutes,
        limits.BACKOFF_BASE_MINUTES * 2 ** min(job.failures, _BACKOFF_MAX_DOUBLINGS),
    )
    session.execute(
        sa.update(AutomationJob)
        .where(AutomationJob.id == job_id)
        .values(failures=AutomationJob.failures + 1, next_due_at=clock + timedelta(minutes=wait))
    )
    in_a_row = job.failures + 1
    _raise(
        session,
        job_id,
        "failed",
        kind="automation_failed",
        severity="high" if in_a_row >= FAILURES_HIGH else "normal",
        title=f"{_label(job_id)} failed",
        body=(
            f"Its run failed after {limits.STEP_ATTEMPTS} attempts "
            f"({in_a_row} failed run(s) in a row). The run log names the step."
        ),
    )


def _append_log(session: Session, run_id: uuid.UUID, lines: Sequence[LogLine]) -> None:
    """Append to a run's log (its row is locked); past the cap, one "log truncated" line."""
    if not lines:
        return
    last = session.execute(
        sa.select(sa.func.coalesce(sa.func.max(AutomationRunStep.seq), 0)).where(
            AutomationRunStep.run_id == run_id
        )
    ).scalar_one()
    cap = limits.RUN_LOG_MAX_LINES
    if last >= cap:
        return
    kept = list(lines)
    if last + len(kept) > cap - 1:
        kept = [
            *kept[: cap - 1 - last],
            LogLine("warning", "log_truncated", f"Log truncated at {cap} lines"),
        ]
    session.execute(
        sa.insert(AutomationRunStep),
        [
            {
                "run_id": run_id,
                "seq": last + n,
                "level": line.level,
                "code": line.code[:_CODE_MAX],
                "message": line.message[:_MESSAGE_MAX],
                "ms": line.ms,
            }
            for n, line in enumerate(kept, start=1)
        ],
    )


def _begin_step(sm: sessionmaker[Session], lease: Lease) -> bool:
    """Count an attempt for a step this lease reached after a save (A7: 3 per cursor).

    A claim counts the first step of a lease; this counts every later one, before it
    runs, so a step that fails or kills the process runs at most ``STEP_ATTEMPTS`` times.
    """
    with sm.begin() as session:
        counted = session.execute(
            sa.update(AutomationRun)
            .where(
                AutomationRun.id == lease.run_id,
                AutomationRun.lease_token == lease.token,
                AutomationRun.lease_until > sa.func.now(),
                AutomationRun.step == lease.step,
                AutomationRun.status == "running",
            )
            .values(attempts=AutomationRun.attempts + 1)
            .returning(AutomationRun.id)
        ).scalar_one_or_none()
    return counted is not None


def _release(sm: sessionmaker[Session], lease: Lease) -> None:
    """Give the run back at once (the next tick resumes it from the saved cursor)."""
    with sm.begin() as session:
        session.execute(
            sa.update(AutomationRun)
            .where(
                AutomationRun.id == lease.run_id,
                AutomationRun.lease_token == lease.token,
                AutomationRun.step == lease.step,
            )
            .values(lease_token=None, lease_until=None)
        )


def _busy(sm: sessionmaker[Session], lease: Lease) -> None:
    """Give back the attempt of a step the busy PDF sandbox turned away; retry it later.

    Nothing is failed or logged: the lease is cut to ``SANDBOX_BUSY_RETRY_SECONDS`` so
    other jobs' runs are claimed meanwhile, then the same step runs again. The
    ``SANDBOX_BUSY_TICKS``-th busy try in a row (a saved step starts the count over)
    logs ``sandbox_busy``, marks the run for review and raises one normal alert.
    """
    with sm.begin() as session:
        busy = session.execute(
            sa.update(AutomationRun)
            .where(
                AutomationRun.id == lease.run_id,
                AutomationRun.lease_token == lease.token,
                AutomationRun.lease_until > sa.func.now(),
                AutomationRun.step == lease.step,
                AutomationRun.status == "running",
                AutomationRun.attempts > 0,
            )
            .values(
                attempts=AutomationRun.attempts - 1,
                lease_until=sa.func.now() + timedelta(seconds=limits.SANDBOX_BUSY_RETRY_SECONDS),
                summary=AutomationRun.summary.op("||")(
                    sa.func.jsonb_build_object(_BUSY, _total(_BUSY, 1))
                ),
            )
            .returning(AutomationRun.summary[_BUSY].as_integer())
        ).scalar_one_or_none()
        if busy != limits.SANDBOX_BUSY_TICKS:
            return  # the lease is gone, or the wait is still short
        session.execute(
            sa.update(AutomationRun)
            .where(AutomationRun.id == lease.run_id)
            .values(
                summary=AutomationRun.summary.op("||")(
                    sa.func.jsonb_build_object(
                        "needs_review", _total("needs_review", 1), _WAITS, _total(_WAITS, 1)
                    )
                )
            )
        )
        _append_log(
            session,
            lease.run_id,
            [LogLine("warning", "sandbox_busy", f"The PDF sandbox was busy {busy} times in a row")],
        )
        _raise(
            session,
            lease.job_id,
            "sandbox_busy",
            kind="sandbox_busy",
            severity="normal",
            title=f"{_label(lease.job_id)} is waiting for the PDF sandbox",
            body=f"The sandbox was busy {busy} times in a row; the run keeps retrying.",
        )


def _held_cursor(sm: sessionmaker[Session], lease: Lease) -> dict[str, JsonValue] | None:
    with sm() as session:
        cursor = session.execute(
            sa.select(AutomationRun.cursor).where(
                AutomationRun.id == lease.run_id, AutomationRun.lease_token == lease.token
            )
        ).scalar_one_or_none()
    return cast("dict[str, JsonValue] | None", cursor)


def _may_step(sm: sessionmaker[Session], lease: Lease) -> bool:
    """The job is enabled, or the run is manual (A6: a disabled job stops between steps)."""
    with sm() as session:
        return bool(
            session.execute(
                sa.select(sa.or_(AutomationJob.enabled, AutomationRun.trigger == "manual"))
                .select_from(AutomationRun)
                .join(AutomationJob, AutomationJob.id == AutomationRun.job_id)
                .where(AutomationRun.id == lease.run_id)
            ).scalar_one()
        )


# --- tick --------------------------------------------------------------------


def prune_runs(sm: sessionmaker[Session]) -> int:
    """Delete up to ``RUN_PRUNE_BATCH`` closed runs past ``RUN_KEEP_DAYS``.

    A run that a pending draft names stays until the draft is published or discarded.
    """
    old = (
        sa.select(AutomationRun.id)
        .where(
            AutomationRun.created_at < sa.func.now() - timedelta(days=limits.RUN_KEEP_DAYS),
            AutomationRun.status.not_in(OPEN_RUN_STATUSES),
            ~sa.exists().where(
                ReferenceDraft.automation_run_id == AutomationRun.id,
                ReferenceDraft.status == "pending",
            ),
        )
        .order_by(AutomationRun.created_at)
        .limit(limits.RUN_PRUNE_BATCH)
        .with_for_update(skip_locked=True)
    )
    with sm.begin() as session:
        deleted = session.execute(
            sa.delete(AutomationRun)
            .where(AutomationRun.id.in_(old.scalar_subquery()))
            .returning(AutomationRun.id)
        ).all()
    return len(deleted)


def prune_run_steps(sm: sessionmaker[Session]) -> int:
    """Drop the log lines of up to ``RUN_PRUNE_BATCH`` closed runs past ``RUN_STEPS_KEEP_DAYS``.

    The run row and its counts stay until ``prune_runs``. Old runs are found from
    their lines (``ix_automation_run_steps_at``), so runs already emptied cost nothing.
    Returns the number of runs whose log was dropped.
    """
    cutoff = sa.func.now() - timedelta(days=limits.RUN_STEPS_KEEP_DAYS)
    old = (
        sa.select(AutomationRunStep.run_id)
        .where(
            AutomationRunStep.at < cutoff,
            sa.exists().where(
                AutomationRun.id == AutomationRunStep.run_id,
                AutomationRun.created_at < cutoff,
                AutomationRun.status.not_in(OPEN_RUN_STATUSES),
            ),
        )
        .group_by(AutomationRunStep.run_id)
        .limit(limits.RUN_PRUNE_BATCH)
    )
    with sm.begin() as session:
        deleted = session.execute(
            sa.delete(AutomationRunStep)
            .where(AutomationRunStep.run_id.in_(old.scalar_subquery()))
            .returning(AutomationRunStep.run_id)
        ).scalars()
        return len(set(deleted))


def tick(
    sm: sessionmaker[Session],
    jobs: Mapping[JobId, Job],
    *,
    clock: Callable[[], float] = time.monotonic,
    fetch: SafeFetch,
    store: CorpusStore,
    provider: EmailProvider | None = None,
) -> TickResult:
    """Run the steps of one lease until done, lease lost, or 45 s used; then mail due alerts.

    The caller has checked the cron secret and the staging gate. ``clock`` is
    monotonic; each step's ``deadline`` is in its terms. With a ``provider``, due
    alerts are mailed after the steps, also when no job was due; a failed send
    changes nothing the tick reports.
    """
    result = _run(sm, jobs, clock=clock, fetch=fetch, store=store)
    if provider is not None:
        _send_alerts(sm, provider)
    return result


def _send_alerts(sm: sessionmaker[Session], provider: EmailProvider) -> None:
    try:
        send_due(sm, provider, now=datetime.now(UTC))
    except Exception as exc:  # mail is best effort; the run results are already saved
        log.warning("automation_alert_mail_failed", error=type(exc).__name__)


def _run(
    sm: sessionmaker[Session],
    jobs: Mapping[JobId, Job],
    *,
    clock: Callable[[], float],
    fetch: SafeFetch,
    store: CorpusStore,
) -> TickResult:
    started = clock()
    prune_runs(sm)
    prune_run_steps(sm)
    lease = claim(sm)
    if lease is None:
        return TickResult(ran=None, steps=0)
    cursor = _held_cursor(sm, lease)
    steps = 0
    while cursor is not None:
        if clock() - started >= limits.TICK_START_SECONDS or not _may_step(sm, lease):
            _release(sm, lease)
            break
        if steps and not _begin_step(sm, lease):
            break  # the lease ran out between steps
        job = jobs.get(lease.job_id)
        if job is None:
            _fail(sm, lease, LogLine("error", "job_unavailable", lease.job_id))
            break
        ctx = JobContext(
            sm=sm,
            lease=lease,
            fetch=fetch,
            store=store,
            now=datetime.now(UTC),
            deadline=clock() + limits.STEP_SECONDS,
        )
        steps += 1
        try:
            result = job.step(ctx, cursor)
        except SandboxBusy:  # not a failure: the same cursor is asked again later
            _busy(sm, lease)
            break
        except Exception as exc:  # recorded by class; the tick still answers
            fail_step(sm, lease, exc)
            break
        if not save_step(sm, lease, result) or result.done:
            break
        lease = replace(lease, step=lease.step + 1)
        cursor = result.cursor
    return TickResult(ran=lease.job_id, steps=steps)
