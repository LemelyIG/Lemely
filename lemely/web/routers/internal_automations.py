"""The admin automations tick: ``POST /api/internal/automations/tick`` (phase 4, A1-A5).

Cloud Scheduler calls it every minute, in staging only (the job lists ``["staging"]`` and the
deploy renders a blank secret elsewhere). The guards run in this order, all before any database
read: the ``X-Cron-Secret`` header (unset secret 404; missing, empty or wrong 403), then the
staging gate (409 ``edit_in_staging``). Then one tick runs the steps of at most one run and
mails due admin alerts (Task 10); a failed send changes nothing the tick answers.

A job that fails still answers 200: the failure is recorded on its run, and a retry from Cloud
Scheduler would only start the next step early. Only an unreachable database answers 503, with
no detail. The handler is a plain ``def`` so the blocking tick runs in the thread pool.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from functools import partial
from typing import Annotated

import sqlalchemy.exc
import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict

from lemely.auth.email import EmailProvider  # noqa: TC001 - FastAPI resolves it
from lemely.db.session import get_sessionmaker
from lemely.io.safe_fetch import SafeFetch
from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.jobs.anomaly_scan import AnomalyScanJob
from lemely.reference_admin.automations.jobs.corpus_gc import CorpusGcJob
from lemely.reference_admin.automations.jobs.link_check import LinkCheckJob
from lemely.reference_admin.automations.jobs.mark_schemes import MarkSchemesJob
from lemely.reference_admin.automations.jobs.thresholds import ThresholdsJob
from lemely.reference_admin.automations.jobs.timetable import TimetableJob
from lemely.reference_admin.automations.types import (  # noqa: TC001 - FastAPI resolves them
    Job,
    JobId,
)
from lemely.reference_admin.gate import reference_writable
from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.web.cron_auth import require_cron_secret
from lemely.web.deps import get_corpus_store, get_email_provider, get_settings

log = structlog.get_logger(__name__)

TICK_PATH = "/api/internal/automations/tick"

Tick = Callable[[], runner.TickResult]


def require_automation_secret(
    settings: Annotated[Settings, Depends(get_settings)],
    x_cron_secret: Annotated[str | None, Header()] = None,
) -> None:
    """Refuse unless the call carried the configured secret (unset secret: 404)."""
    require_cron_secret(settings.automation.secret, x_cron_secret)


def require_automation_environment(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    """Automations write staging drafts only; elsewhere **409** ``edit_in_staging`` (D1)."""
    if not reference_writable(settings, os.environ.get("K_SERVICE")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"code": "edit_in_staging"}
        )


def get_automation_jobs() -> Mapping[JobId, Job]:
    """The jobs a tick may run, by id. Each job module adds itself here as it lands.

    A run of a job missing here fails its step with ``job_unavailable``; every job starts
    disabled, so nothing runs until an admin enables it.
    """
    jobs: tuple[Job, ...] = (
        ThresholdsJob(),
        MarkSchemesJob(),
        TimetableJob(),
        AnomalyScanJob(),
        LinkCheckJob(),
        CorpusGcJob(),
    )
    return {job.id: job for job in jobs}


_fetch: SafeFetch | None = None
_fetch_lock = threading.Lock()


def _safe_fetch() -> SafeFetch:
    """One :class:`SafeFetch` per process, so its per-host spacing holds across ticks.

    Sync routes run in a thread pool: two first ticks could race, hence the lock.
    """
    global _fetch
    with _fetch_lock:
        if _fetch is None:
            _fetch = SafeFetch()
        return _fetch


def get_automation_tick(
    settings: Annotated[Settings, Depends(get_settings)],
    jobs: Annotated[Mapping[JobId, Job], Depends(get_automation_jobs)],
    provider: Annotated[EmailProvider, Depends(get_email_provider)],
) -> Tick:
    """The tick, built only after both guards passed (it opens no connection itself).

    It ends by mailing due admin alerts through ``provider`` (the process provider; with no
    ``[email] api_key`` it is the mock, which sends nothing).
    """
    return partial(
        runner.tick,
        get_sessionmaker(settings),
        jobs,
        fetch=_safe_fetch(),
        store=get_corpus_store(),
        provider=provider,
    )


class TickOut(BaseModel):  # type: ignore[explicit-any]  # pydantic plugin
    """What one tick did: the job it ran a step of (if any) and how many steps."""

    model_config = ConfigDict(extra="forbid")

    ran: JobId | None
    steps: int


router = APIRouter(
    prefix="/api/internal/automations",
    tags=["internal"],
    include_in_schema=False,
    dependencies=[Depends(require_automation_secret), Depends(require_automation_environment)],
)


@router.post("/tick", response_model=TickOut)
def automations_tick(tick: Annotated[Tick, Depends(get_automation_tick)]) -> TickOut:
    """Run one tick. A failed job is 200 (recorded on its run); a dead database is 503."""
    try:
        result = tick()
    except sqlalchemy.exc.OperationalError as error:
        log.warning("automations_tick_database_unavailable", error=type(error).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service unavailable"
        ) from None
    return TickOut(ran=result.ran, steps=result.steps)
