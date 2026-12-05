"""ORM models for automations and anomalies (migration ``0071_reference_automation``).

A *job* (``automation_jobs``) is one of six fixed automations, seeded disabled. A *run* is one go
of a job: a tick leases it (``lease_token`` until ``lease_until``), runs steps and saves the
cursor after each; its log is ``automation_run_steps``. A job writes only staging drafts
(``reference_drafts.automation_run_id``), never a changeset: nothing automatic publishes.

Anomaly findings are computed from rows on read. Only what cannot be recomputed is stored: an
admin's ack of one finding (``reference_anomaly_acks``, tied to the values judged), the last link
and object checks, the alerts raised for admins (``admin_alerts``) and the emails sent about them
(``admin_alert_emails``, append-only but for ``sent_at``: the daily email cap counts it).

Every user foreign key is ``SET NULL``, so purging an admin keeps the record.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base

#: Statuses of a run that is not finished; at most one per job.
OPEN_RUN_STATUSES: Final = ("queued", "running")

_HEX64: Final = "~ '^[0-9a-f]{64}$'"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _user_fk() -> Mapped[uuid.UUID | None]:
    return mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


def _now() -> Mapped[datetime]:
    return mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _when() -> Mapped[datetime | None]:
    return mapped_column(sa.DateTime(timezone=True), nullable=True)


class AutomationJob(Base):
    """One automation and its schedule. ``cursor`` is kept between runs (a job's memory)."""

    __tablename__ = "automation_jobs"
    __table_args__ = (
        sa.CheckConstraint("interval_minutes >= 15", name="interval_min"),
        sa.CheckConstraint("revision >= 1", name="revision_min"),
        sa.CheckConstraint("failures >= 0", name="failures_min"),
    )

    id: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(
        sa.Boolean, server_default=sa.text("false"), nullable=False
    )
    interval_minutes: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    next_due_at: Mapped[datetime] = _now()
    #: Bumped on every admin change (optimistic concurrency).
    revision: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("1"), nullable=False)
    #: Runs that failed in a row; reset by a run that finishes.
    failures: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("0"), nullable=False)
    cursor: Mapped[dict[str, object]] = mapped_column(
        JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False
    )


class AutomationRun(Base):
    """One run of a job, resumable from ``cursor`` by whichever tick holds its lease."""

    __tablename__ = "automation_runs"
    __table_args__ = (
        sa.CheckConstraint("trigger IN ('cron', 'manual', 'follow_up')", name="trigger_known"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'ok', 'needs_review', 'failed')", name="status_known"
        ),
        sa.CheckConstraint(
            "(status IN ('queued', 'running')) = (finished_at IS NULL)", name="finished_when_closed"
        ),
        sa.CheckConstraint("(lease_token IS NULL) = (lease_until IS NULL)", name="lease_whole"),
        sa.CheckConstraint("step >= 0", name="step_min"),
        sa.CheckConstraint("attempts >= 0", name="attempts_min"),
        sa.Index(
            "uq_automation_runs_open_job",
            "job_id",
            unique=True,
            postgresql_where=sa.text("status IN ('queued', 'running')"),
        ),
        sa.Index("ix_automation_runs_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    job_id: Mapped[str] = mapped_column(
        sa.Text, sa.ForeignKey("automation_jobs.id"), nullable=False
    )
    trigger: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    #: The admin who asked for a manual run.
    triggered_by: Mapped[uuid.UUID | None] = _user_fk()
    status: Mapped[str] = mapped_column(
        sa.String(16), server_default=sa.text("'queued'"), nullable=False
    )
    cursor: Mapped[dict[str, object]] = mapped_column(
        JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False
    )
    #: Steps saved so far.
    step: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("0"), nullable=False)
    #: Claims of the current cursor that did not save a step.
    attempts: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("0"), nullable=False)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    lease_until: Mapped[datetime | None] = _when()
    #: Counts only: ``found``, ``needsReview`` and the like.
    summary: Mapped[dict[str, object]] = mapped_column(
        JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False
    )
    created_at: Mapped[datetime] = _now()
    started_at: Mapped[datetime | None] = _when()
    finished_at: Mapped[datetime | None] = _when()


class AutomationRunStep(Base):
    """One run log line: a level, a code and a short message, never a body or a secret."""

    __tablename__ = "automation_run_steps"
    __table_args__ = (
        sa.CheckConstraint("level IN ('ok', 'warning', 'error')", name="level_known"),
        sa.CheckConstraint("seq >= 1", name="seq_min"),
        #: Finds the lines past ``RUN_STEPS_KEEP_DAYS`` without scanning two years of runs.
        sa.Index("ix_automation_run_steps_at", "at"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("automation_runs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    seq: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=False)
    at: Mapped[datetime] = _now()
    level: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    code: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    message: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    ms: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)


class ReferenceAnomalyAck(Base):
    """An admin marked one finding expected. A different wrong value has a different hash."""

    __tablename__ = "reference_anomaly_acks"
    __table_args__ = (
        sa.CheckConstraint(f"finding_sha256 {_HEX64}", name="finding_sha256_hex"),
        sa.CheckConstraint(r"reason ~ '\S'", name="reason_present"),
        sa.UniqueConstraint("rule", "dataset", "key_id", "finding_sha256"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    rule: Mapped[str] = mapped_column(sa.Text, nullable=False)
    dataset: Mapped[str] = mapped_column(sa.Text, nullable=False)
    key_id: Mapped[str] = mapped_column(sa.Text, nullable=False)
    natural_key: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    finding_sha256: Mapped[str] = mapped_column(sa.Text, nullable=False)
    reason: Mapped[str] = mapped_column(sa.Text, nullable=False)
    acked_by: Mapped[uuid.UUID | None] = _user_fk()
    created_at: Mapped[datetime] = _now()


class SourceLinkCheck(Base):
    """The last check of one allowlisted source URL."""

    __tablename__ = "source_link_checks"
    __table_args__ = (
        sa.CheckConstraint("result IN ('ok', 'broken', 'moved', 'unknown')", name="result_known"),
    )

    url: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    result: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    status: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    #: The first 404 or 410 of the current streak.
    first_broken_at: Mapped[datetime | None] = _when()


class CorpusObjectCheck(Base):
    """The last check that a corpus file's object exists with its recorded size."""

    __tablename__ = "corpus_object_checks"
    __table_args__ = (
        sa.CheckConstraint(f"sha256 {_HEX64}", name="sha256_hex"),
        sa.CheckConstraint("result IN ('ok', 'missing', 'mismatch')", name="result_known"),
        sa.CheckConstraint(
            "(observed_bytes IS NOT NULL) = (result = 'mismatch') AND observed_bytes >= 0",
            name="observed_bytes_on_mismatch",
        ),
    )

    sha256: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    result: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    #: The size found, for a ``mismatch`` only; it is part of the finding an ack is bound to.
    observed_bytes: Mapped[int | None] = mapped_column(sa.BigInteger)


class AnomalyScanFingerprint(Base):
    """A high finding's hash the anomaly scan's last run saw, kept to tell new ones apart."""

    __tablename__ = "anomaly_scan_fingerprints"
    __table_args__ = (sa.CheckConstraint(f"fingerprint {_HEX64}", name="fingerprint_hex"),)

    rule: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(sa.Text, primary_key=True)


class AdminAlert(Base):
    """Something an admin should look at; a repeat of an open alert counts in ``times``."""

    __tablename__ = "admin_alerts"
    __table_args__ = (
        sa.CheckConstraint("severity IN ('high', 'normal')", name="severity_known"),
        sa.CheckConstraint("times >= 1", name="times_min"),
        sa.CheckConstraint("resolved_by IS NULL OR resolved_at IS NOT NULL", name="resolver_when"),
        sa.Index(
            "uq_admin_alerts_open_dedupe_key",
            "dedupe_key",
            unique=True,
            postgresql_where=sa.text("resolved_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    dedupe_key: Mapped[str] = mapped_column(sa.Text, nullable=False)
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    severity: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    title: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    body: Mapped[str] = mapped_column(sa.Text, nullable=False)
    link: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime] = _now()
    times: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("1"), nullable=False)
    email_claimed_at: Mapped[datetime | None] = _when()
    emailed_at: Mapped[datetime | None] = _when()
    resolved_at: Mapped[datetime | None] = _when()
    resolved_by: Mapped[uuid.UUID | None] = _user_fk()
    note: Mapped[str | None] = mapped_column(sa.Text, nullable=True)


#: Migration 0071 executes the same SQL; a test compares the installed definitions.
ALERT_EMAIL_LOG_FUNCTION_SQL: Final = """
CREATE OR REPLACE FUNCTION admin_alert_emails_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.sent_at IS NULL AND NEW.sent_at IS NOT NULL
        AND (NEW.id, NEW.idempotency_key, NEW.claimed_at, NEW.severity_high, NEW.alert_ids)
            IS NOT DISTINCT FROM
            (OLD.id, OLD.idempotency_key, OLD.claimed_at, OLD.severity_high, OLD.alert_ids)
    THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION '% is append-only but for setting sent_at once', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$
"""

ALERT_EMAIL_LOG_TRIGGER_SQL: Final = """
CREATE TRIGGER trg_admin_alert_emails_append_only
BEFORE UPDATE OR DELETE ON admin_alert_emails
FOR EACH ROW EXECUTE FUNCTION admin_alert_emails_append_only()
"""


class AdminAlertEmail(Base):
    """One alert email: inserted when its batch is claimed, ``sent_at`` set once when marked.

    The daily cap counts these rows, never alert rows, so no later alert change can take a
    sent email off the count. Retrying a batch under the same key reuses today's row.
    """

    __tablename__ = "admin_alert_emails"
    __table_args__ = (sa.Index("ix_admin_alert_emails_claimed_at", "claimed_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    idempotency_key: Mapped[str] = mapped_column(sa.Text, nullable=False)
    claimed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime | None] = _when()
    #: Whether an open high alert was in the batch: such an email may use any slot left.
    severity_high: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    #: Every member of the batch, resolved ones too.
    alert_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(UUID(as_uuid=True)), nullable=False)


def _install_alert_email_log_trigger(
    target: sa.Table, connection: sa.Connection, **_kw: object
) -> None:
    """Install the append-only trigger right after ``create_all`` creates the table."""
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(ALERT_EMAIL_LOG_FUNCTION_SQL))
        connection.execute(sa.text(ALERT_EMAIL_LOG_TRIGGER_SQL))


event.listen(AdminAlertEmail.__table__, "after_create", _install_alert_email_log_trigger)


__all__ = [
    "OPEN_RUN_STATUSES",
    "AdminAlert",
    "AdminAlertEmail",
    "AutomationJob",
    "AutomationRun",
    "AutomationRunStep",
    "CorpusObjectCheck",
    "ReferenceAnomalyAck",
    "SourceLinkCheck",
]
