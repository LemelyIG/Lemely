"""Bodies and answers of the automations, alerts and anomaly routes (phase 4, Task 11).

Bodies are strict and refuse unknown fields: a job is turned on or off, never given a mode,
and nothing here can publish. Answers are plain JSON built here, so the field names live in
one place. Private columns (leases, cursors, dedupe keys, email claims) are never sent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Final

from pydantic import BaseModel, ConfigDict, JsonValue, StringConstraints

from lemely.reference_admin.anomalies.rules import RuleId  # noqa: TC001 -- pydantic needs it
from lemely.reference_admin.types import DatasetId  # noqa: TC001 -- pydantic needs it
from lemely.web.schemas_admin_reference import Sha256  # noqa: TC001 -- pydantic needs it

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping

    from lemely.db.models.reference_automation import (
        AdminAlert,
        AutomationJob,
        AutomationRun,
        AutomationRunStep,
    )
    from lemely.reference_admin.automations.types import JobId
    from lemely.reference_admin.types import JsonDict

#: Every job, in the order the console lists them, with the name admins see.
JOB_LABELS: Final[dict[JobId, str]] = {
    "thresholds": "Grade thresholds",
    "mark_schemes": "Mark schemes",
    "timetable": "Exam timetable",
    "anomaly_scan": "Anomaly scan",
    "link_check": "Source link check",
    "corpus_gc": "Corpus file report",
}

#: Alerts are listed ten to a page.
ALERT_PAGE_SIZE: Final = 10
NOTE_MAX_CHARS: Final = 2000
REASON_MAX_CHARS: Final = 2000


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SetEnabledBody(_Body):
    """Turn a job on or off; ``revision`` is the one the admin saw."""

    revision: int
    enabled: bool


class ResolveAlertBody(_Body):
    note: Annotated[str, StringConstraints(max_length=NOTE_MAX_CHARS)] | None = None


class AckBody(_Body):
    """Mark one current finding expected."""

    rule: RuleId
    dataset: DatasetId
    key: dict[str, JsonValue]
    findingSha256: Sha256
    reason: Annotated[str, StringConstraints(max_length=REASON_MAX_CHARS)]


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _count(summary: dict[str, object], name: str) -> int:
    value = summary.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def run_dto(run: AutomationRun) -> JsonDict:
    return {
        "id": str(run.id),
        "jobId": run.job_id,
        "trigger": run.trigger,
        "status": run.status,
        "createdAt": run.created_at.isoformat(),
        "startedAt": None if run.started_at is None else run.started_at.isoformat(),
        "finishedAt": None if run.finished_at is None else run.finished_at.isoformat(),
        "summary": {
            "found": _count(run.summary, "found"),
            "needsReview": _count(run.summary, "needs_review"),
        },
    }


def job_dto(job: AutomationJob, last_run: AutomationRun | None) -> JsonDict:
    return {
        "id": job.id,
        "label": JOB_LABELS.get(job.id, job.id),  # type: ignore[call-overload]
        "enabled": job.enabled,
        "revision": job.revision,
        "intervalMinutes": job.interval_minutes,
        "nextDueAt": job.next_due_at.isoformat(),
        "failures": job.failures,
        "lastRun": None if last_run is None else run_dto(last_run),
    }


def log_line_dto(step: AutomationRunStep) -> JsonDict:
    return {
        "level": step.level,
        "code": step.code,
        "message": step.message,
        "ms": step.ms,
        "at": step.at.isoformat(),
    }


def alert_dto(alert: AdminAlert, names: Mapping[uuid.UUID, str]) -> JsonDict:
    """``names`` from ``admin_names``: ``resolvedByName`` is null for a deleted admin."""
    return {
        "id": str(alert.id),
        "kind": alert.kind,
        "severity": alert.severity,
        "title": alert.title,
        "body": alert.body,
        "link": alert.link,
        "createdAt": alert.created_at.isoformat(),
        "lastSeenAt": alert.last_seen_at.isoformat(),
        "times": alert.times,
        "emailedAt": None if alert.emailed_at is None else alert.emailed_at.isoformat(),
        "resolvedAt": None if alert.resolved_at is None else alert.resolved_at.isoformat(),
        "resolvedBy": _text(alert.resolved_by),
        "resolvedByName": None if alert.resolved_by is None else names.get(alert.resolved_by),
        "note": alert.note,
    }
