"""Automations and admin alerts: ``/api/admin/automations`` and ``/api/admin/alerts`` (Task 11).

Every route is staging only. Like the reference console's writes, each one checks a platform
admin by token *and* by stored role, then :func:`require_reference_writes` (409
``edit_in_staging``), before it reads a body or opens a session; that is why no route declares
a body parameter.

An admin turns a job on or off and asks for a run. Run now only queues the run: the scheduler's
tick runs it, so no request starts a thread or does a job's work. Nothing here publishes: a job
writes staging drafts, and only an admin's publish turns them into a changeset.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Annotated, Final, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse  # noqa: TC002  # FastAPI reads return types at runtime

from lemely.db.models.reference_admin import ReferenceDraft
from lemely.db.models.reference_automation import (
    AdminAlert,
    AutomationJob,
    AutomationRun,
    AutomationRunStep,
)
from lemely.reference_admin.alerts import resolve_alert_by_id
from lemely.reference_admin.automations.runner import queue_run
from lemely.reference_admin.changesets import plain_reason
from lemely.reference_admin.drafts import write_audit
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.types import Issue
from lemely.web.reference_route import ReferenceRoute
from lemely.web.routers.admin_reference import (
    Page,
    Writer,
    _json,
    _parse,
    _writer,
    admin_names,
)
from lemely.web.schemas_admin_automations import (
    ALERT_PAGE_SIZE,
    JOB_LABELS,
    ResolveAlertBody,
    SetEnabledBody,
    alert_dto,
    job_dto,
    log_line_dto,
    run_dto,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from lemely.reference_admin.automations.types import JobId
    from lemely.reference_admin.types import JsonDict

router = APIRouter(prefix="/api/admin", tags=["admin-automations"], route_class=ReferenceRoute)

#: The bodies here are a revision and a flag, or a short note.
BODY_MAX_BYTES: Final = 16 * 1024

Staging = Annotated[Writer, Depends(_writer(None))]
StagingWithBody = Annotated[Writer, Depends(_writer(lambda: BODY_MAX_BYTES))]


def job_target(job_id: str) -> uuid.UUID:
    """The audit target of a job: job ids are text, the audit log keys by uuid."""
    return uuid.uuid5(uuid.NAMESPACE_URL, "lemely:automation:" + job_id)


def _job_id(job_id: str) -> JobId:
    if job_id not in JOB_LABELS:
        raise AdminError("not_found", 404)
    return job_id


def _last_runs(session: Session, job_ids: list[str]) -> dict[str, AutomationRun]:
    runs = session.scalars(
        sa.select(AutomationRun)
        .where(AutomationRun.job_id.in_(job_ids))
        .distinct(AutomationRun.job_id)
        .order_by(AutomationRun.job_id, AutomationRun.created_at.desc(), AutomationRun.id.desc())
    ).all()
    return {run.job_id: run for run in runs}


def _job(session: Session, job: AutomationJob) -> JsonDict:
    return job_dto(job, _last_runs(session, [job.id]).get(job.id))


# ── automations ───────────────────────────────────────────────────────────────


@router.get("/automations")
def list_jobs(writer: Staging) -> JSONResponse:
    order = list(JOB_LABELS)
    with writer.sm() as s:
        jobs = {
            job.id: job
            for job in s.scalars(sa.select(AutomationJob).where(AutomationJob.id.in_(order)))
        }
        last = _last_runs(s, list(jobs))
        open_alerts, high = s.execute(
            sa.select(
                sa.func.count(),
                sa.func.count().filter(AdminAlert.severity == "high"),
            ).where(AdminAlert.resolved_at.is_(None))
        ).one()
        rows = [job_dto(jobs[i], last.get(i)) for i in order if i in jobs]
    return _json({"jobs": rows, "alerts": {"open": int(open_alerts), "high": int(high)}})


@router.get("/automations/runs/{run_id}")
def get_run(run_id: uuid.UUID, writer: Staging) -> JSONResponse:
    with writer.sm() as s:
        run = s.get(AutomationRun, run_id)
        if run is None:
            raise AdminError("not_found", 404)
        steps = s.scalars(
            sa.select(AutomationRunStep)
            .where(AutomationRunStep.run_id == run_id)
            .order_by(AutomationRunStep.seq)
        ).all()
        drafts = s.execute(
            sa.select(sa.func.count()).where(ReferenceDraft.automation_run_id == run_id)
        ).scalar_one()
        body = {
            **run_dto(run),
            "steps": [log_line_dto(step) for step in steps],
            "draftCount": int(drafts),
        }
    return _json(body)


@router.patch("/automations/{job_id}")
def set_enabled(job_id: str, writer: StagingWithBody) -> JSONResponse:
    """Turn a job on or off. 409 ``job_changed{current}`` when ``revision`` is not current."""
    known = _job_id(job_id)
    body = _parse(SetEnabledBody, writer.body)
    with writer.sm.begin() as s:
        job = s.scalars(
            sa.select(AutomationJob).where(AutomationJob.id == known).with_for_update()
        ).one_or_none()
        if job is None:
            raise AdminError("not_found", 404)
        if job.revision != body.revision:
            raise AdminError("job_changed", 409, current=_job(s, job))
        if job.enabled != body.enabled:
            job.enabled = body.enabled
            job.revision += 1
            s.flush()
            write_audit(
                s,
                action="automation.enabled",
                target_kind="automation_job",
                target_id=job_target(job.id),
                admin_id=writer.admin_id,
                reason=f"Turned automation {'on' if body.enabled else 'off'}",
                facts={"jobId": job.id, "enabled": job.enabled, "revision": job.revision},
            )
        answer = _job(s, job)
    return _json(answer)


@router.post("/automations/{job_id}/run", status_code=202)
def run_now(job_id: str, writer: StagingWithBody) -> JSONResponse:
    """Queue a manual run for the next tick; a job's open run answers with its own id.

    It takes no body. The job row is not locked here: the tick locks run then job, so
    ``queue_run`` decides under the run's lock alone (no lock-order deadlock).
    """
    known = _job_id(job_id)
    if writer.body:
        raise invalid([Issue(None, "body", "Run now takes no body.")])
    with writer.sm.begin() as s:
        queued = queue_run(s, known, trigger="manual", admin_id=writer.admin_id)
        if queued.changed:  # a new run, or an open scheduled one made manual
            write_audit(
                s,
                action="automation.run",
                target_kind="automation_run",
                target_id=queued.id,
                admin_id=writer.admin_id,
                reason="Asked for a run now",
                facts={"jobId": known, "runId": str(queued.id)},
            )
    return _json({"runId": str(queued.id)}, 202)


# ── alerts ────────────────────────────────────────────────────────────────────


@router.get("/alerts")
def list_alerts(
    writer: Staging, status: Literal["open", "resolved"] = "open", page: Page = 1
) -> JSONResponse:
    open_ = AdminAlert.resolved_at.is_(None)
    where = open_ if status == "open" else ~open_
    with writer.sm() as s:
        total = s.execute(sa.select(sa.func.count()).where(where)).scalar_one()
        alerts = s.scalars(
            sa.select(AdminAlert)
            .where(where)
            .order_by(AdminAlert.last_seen_at.desc(), AdminAlert.id)
            .offset((page - 1) * ALERT_PAGE_SIZE)
            .limit(ALERT_PAGE_SIZE)
        ).all()
        names = admin_names(s, (a.resolved_by for a in alerts))
        rows = [alert_dto(a, names) for a in alerts]
    return _json({"rows": rows, "total": int(total), "page": page})


def _note(raw: bytes) -> str | None:
    body = ResolveAlertBody() if not raw.strip() else _parse(ResolveAlertBody, raw)
    try:
        note = plain_reason(body.note)
    except AdminError:
        raise invalid([Issue(None, "note", "Use plain text.")]) from None
    return note or None


@router.post("/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: uuid.UUID, writer: StagingWithBody) -> JSONResponse:
    """Close an alert; resolving it again answers the first resolution."""
    note = _note(writer.body)
    with writer.sm.begin() as s:
        alert = resolve_alert_by_id(s, alert_id, admin_id=writer.admin_id, note=note)
        if alert is None:
            raise AdminError("not_found", 404)
        answer = alert_dto(alert, admin_names(s, [alert.resolved_by]))
    return _json(answer)
