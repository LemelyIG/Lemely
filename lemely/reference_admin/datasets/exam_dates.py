"""Exam dates, keyed like ``uq_exam_dates_variant`` (D8: a NULL zone is read only)."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Annotated, ClassVar

from pydantic import AfterValidator

from lemely.db.exam_zones import ExamZone  # noqa: TC001 -- pydantic needs it at runtime
from lemely.db.models.academic import ExamDate
from lemely.db.models.enums import SessionMonth
from lemely.db.pearson_paper import is_pearson_subject
from lemely.reference_admin.datasets._table import Finding, Kind, Payload, TableDataset
from lemely.reference_admin.datasets.boundaries import (
    BoundaryMonth,  # noqa: TC001 -- pydantic needs it at runtime
)
from lemely.reference_admin.urls import https_host, on_domain

if TYPE_CHECKING:
    import enum
    from collections.abc import Mapping

    import sqlalchemy as sa
    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import Change, RowState

SOURCE_DOMAIN = "cambridgeinternational.org"
PEARSON_DOMAIN = "qualifications.pearson.com"
NO_UNIQUE_KEY = "no_unique_key"


def _iso_date(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        msg = "must be an ISO date (YYYY-MM-DD)"
        raise ValueError(msg)
    return value


class ExamDatePayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    subject_code: str
    session_month: BoundaryMonth
    session_year: int
    paper_number: int
    paper_variant: str
    zone: ExamZone
    exam_date: Annotated[str, AfterValidator(_iso_date)]
    starts_at_local: str | None
    duration_minutes: int | None
    source: str


def source_is_cambridge(source: str) -> bool:
    """An https URL on cambridgeinternational.org or a subdomain.

    The host must match exactly, with no credentials and no port; see
    :func:`~lemely.reference_admin.urls.https_host` for what else is refused.
    """
    return on_domain(https_host(source), SOURCE_DOMAIN)


def source_is_pearson(source: str) -> bool:
    """An https URL on qualifications.pearson.com or a subdomain (same rules as Cambridge's)."""
    return on_domain(https_host(source), PEARSON_DOMAIN)


class ExamDateKind(Kind):
    name = None
    table: ClassVar[sa.Table] = ExamDate.__table__  # type: ignore[assignment]
    model = ExamDatePayload
    key_fields = ("subjectCode", "sessionMonth", "sessionYear", "paperVariant", "zone")
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {"session_month": SessionMonth}
    subject_field = "subject_code"

    def to_db(self, name: str, value: JsonValue) -> object:
        if name == "exam_date" and isinstance(value, str):
            return date.fromisoformat(value)
        return super().to_db(name, value)

    def key_findings(self, key: Mapping[str, JsonValue]) -> list[Finding]:
        # A NULL zone is a valid key to name (and refuse) a legacy row.
        if key.get("zone") is None and set(key) == set(self.key_fields):
            return super().key_findings({**key, "zone": "1"})
        return super().key_findings(key)

    def change_findings(self, change: Change) -> list[Finding]:
        if change.key.get("zone") is None:
            return [
                Finding(
                    "zone",
                    "a date with no zone has no unique key; it is read only "
                    "(add the zoned row instead)",
                )
            ]
        return []

    def protected(self, state: RowState) -> str | None:
        return NO_UNIQUE_KEY if state.row.get("zone") is None else None

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, ExamDatePayload)  # noqa: S101 -- this kind's model
        if before is not None and before.row == self.dump(model):
            return []  # only new or edited rows are checked
        findings = []
        if model.paper_number < 1:
            findings.append(Finding("paperNumber", "a paper number is at least 1"))
        if not model.paper_variant.strip():
            findings.append(Finding("paperVariant", "a paper variant cannot be blank"))
        if date.fromisoformat(model.exam_date).year != model.session_year:
            findings.append(Finding("examDate", "the date falls outside the session's year"))
        if is_pearson_subject(model.subject_code):
            if not source_is_pearson(model.source):
                findings.append(
                    Finding("source", f"the source must be an https URL on {PEARSON_DOMAIN}")
                )
        else:
            if model.session_month == "january":
                findings.append(Finding("sessionMonth", "only Edexcel sits a January series"))
            if not source_is_cambridge(model.source):
                findings.append(
                    Finding("source", f"the source must be an https URL on {SOURCE_DOMAIN}")
                )
        if model.duration_minutes is not None and model.duration_minutes < 1:
            findings.append(Finding("durationMinutes", "a duration is at least one minute"))
        return findings


DATASET = TableDataset("exam_dates", "Exam dates", [ExamDateKind()])
