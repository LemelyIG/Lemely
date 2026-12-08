"""Automations and anomalies: jobs, runs, acks, link and object checks, admin alerts.

Revision ID: 0071_reference_automation
Revises: 0070_merge_billing_kind_check
Create Date: 2026-12-04 00:00:00.000000

Additive only:

* ``automation_jobs``: the six jobs, seeded **disabled**; an admin turns each on. No mode column:
  nothing an automation does publishes.
* ``automation_runs`` (at most one queued or running per job) and their log,
  ``automation_run_steps`` (deleted with the run; indexed on ``at`` so the tick drops a closed
  run's lines after 90 days while the run itself is kept two years).
* ``reference_drafts.automation_run_id``: the run that wrote a draft, ``SET NULL`` when the run is
  deleted, and only on a draft whose origin is ``automation:<job>``. ``reference_changesets`` is
  not changed: its kinds stay ``publish``, ``rollback`` and ``release``.
* ``reference_drafts (changeset_id) WHERE changeset_id IS NOT NULL``: staging joins each
  candidate to its published drafts.
* ``reference_anomaly_acks``, ``source_link_checks``, ``corpus_object_checks`` and
  ``admin_alerts`` (at most one open alert per ``dedupe_key``).
* ``anomaly_scan_fingerprints``: the high findings the anomaly scan's last run saw.
* ``admin_alert_emails``: one row per alert email, append-only but for setting ``sent_at`` once
  (trigger ``trg_admin_alert_emails_append_only``); the daily email cap counts it.

Safe on production: the tables exist, every job is disabled, and the staging gate keeps them idle.
Every user foreign key is ``SET NULL``, so purging an admin keeps the record.

**Lock behaviour:** adding the nullable column, its foreign key and its check takes an ACCESS
EXCLUSIVE lock on ``reference_drafts`` until the migration commits (the check scans the table,
which holds staged edits only). ``lock_timeout`` makes a blocked statement fail fast; both
directions reset it, because ``env.py`` shares the transaction with the next migration.

``downgrade`` drops the new tables and the run link of drafts; drafts and changesets stay.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0071_reference_automation"
down_revision: str | Sequence[str] | None = "0070_merge_billing_kind_check"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JOBS = (
    ("thresholds", 60),
    ("mark_schemes", 60),
    ("timetable", 1440),
    ("anomaly_scan", 60),
    ("link_check", 1440),
    ("corpus_gc", 10080),
)
_HEX64 = "~ '^[0-9a-f]{64}$'"

#: ``lemely.db.models.reference_automation`` declares the same SQL; a test compares them.
_ALERT_EMAIL_LOG_FUNCTION = """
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

_ALERT_EMAIL_LOG_TRIGGER = """
CREATE TRIGGER trg_admin_alert_emails_append_only
BEFORE UPDATE OR DELETE ON admin_alert_emails
FOR EACH ROW EXECUTE FUNCTION admin_alert_emails_append_only()
"""


def _now(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _when(name: str) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def _uuid_pk() -> sa.Column[uuid.UUID]:
    return sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def _jsonb(name: str) -> sa.Column[postgresql.JSONB]:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=sa.text("'{}'::jsonb"),
        nullable=False,
    )


def _user_fk(table: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], ["users.id"], name=op.f(f"fk_{table}_{column}_users"), ondelete="SET NULL"
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("SET lock_timeout = '5s'")

    jobs = op.create_table(
        "automation_jobs",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        _now("next_due_at"),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _jsonb("cursor"),
        sa.CheckConstraint("interval_minutes >= 15", name=op.f("ck_automation_jobs_interval_min")),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_automation_jobs_revision_min")),
        sa.CheckConstraint("failures >= 0", name=op.f("ck_automation_jobs_failures_min")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automation_jobs")),
    )
    op.bulk_insert(jobs, [{"id": job, "interval_minutes": minutes} for job, minutes in _JOBS])

    op.create_table(
        "automation_runs",
        _uuid_pk(),
        sa.Column("job_id", sa.Text(), nullable=False),
        sa.Column("trigger", sa.String(length=16), nullable=False),
        sa.Column("triggered_by", sa.UUID(), nullable=True),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'queued'"), nullable=False
        ),
        _jsonb("cursor"),
        sa.Column("step", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lease_token", sa.UUID(), nullable=True),
        _when("lease_until"),
        _jsonb("summary"),
        _now("created_at"),
        _when("started_at"),
        _when("finished_at"),
        sa.CheckConstraint(
            "trigger IN ('cron', 'manual', 'follow_up')",
            name=op.f("ck_automation_runs_trigger_known"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'ok', 'needs_review', 'failed')",
            name=op.f("ck_automation_runs_status_known"),
        ),
        sa.CheckConstraint(
            "(status IN ('queued', 'running')) = (finished_at IS NULL)",
            name=op.f("ck_automation_runs_finished_when_closed"),
        ),
        sa.CheckConstraint(
            "(lease_token IS NULL) = (lease_until IS NULL)",
            name=op.f("ck_automation_runs_lease_whole"),
        ),
        sa.CheckConstraint("step >= 0", name=op.f("ck_automation_runs_step_min")),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_automation_runs_attempts_min")),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["automation_jobs.id"],
            name=op.f("fk_automation_runs_job_id_automation_jobs"),
        ),
        _user_fk("automation_runs", "triggered_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_automation_runs")),
    )
    op.create_index(
        "uq_automation_runs_open_job",
        "automation_runs",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(op.f("ix_automation_runs_created_at"), "automation_runs", ["created_at"])

    op.create_table(
        "automation_run_steps",
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), autoincrement=False, nullable=False),
        _now("at"),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("message", sa.String(length=300), nullable=False),
        sa.Column("ms", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "level IN ('ok', 'warning', 'error')", name=op.f("ck_automation_run_steps_level_known")
        ),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_automation_run_steps_seq_min")),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["automation_runs.id"],
            name=op.f("fk_automation_run_steps_run_id_automation_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_automation_run_steps")),
    )
    op.create_index(op.f("ix_automation_run_steps_at"), "automation_run_steps", ["at"])

    # One transaction holds add_column's ACCESS EXCLUSIVE lock to the end, so the new
    # constraints are added plainly: NOT VALID + VALIDATE would shorten no lock here.
    op.add_column("reference_drafts", sa.Column("automation_run_id", sa.UUID(), nullable=True))
    op.add_column(
        "reference_drafts",
        sa.Column("staged_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_reference_drafts_automation_run_id_automation_runs"),
        "reference_drafts",
        "automation_runs",
        ["automation_run_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_reference_drafts_run_is_automation"),
        "reference_drafts",
        "origin LIKE 'automation:%' OR automation_run_id IS NULL",
    )
    op.create_check_constraint(
        op.f("ck_reference_drafts_staged_is_automation"),
        "reference_drafts",
        "origin LIKE 'automation:%' OR staged_payload IS NULL",
    )
    op.create_check_constraint(
        op.f("ck_reference_drafts_staged_payload_object"),
        "reference_drafts",
        "jsonb_typeof(staged_payload) = 'object'",
    )
    op.create_index(
        "ix_reference_drafts_automation_run",
        "reference_drafts",
        ["automation_run_id", "dataset", "key_id"],
    )
    op.create_index(
        "ix_reference_drafts_changeset",
        "reference_drafts",
        ["changeset_id"],
        postgresql_where=sa.text("changeset_id IS NOT NULL"),
    )

    op.create_table(
        "reference_anomaly_acks",
        _uuid_pk(),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("key_id", sa.Text(), nullable=False),
        sa.Column("natural_key", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("finding_sha256", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("acked_by", sa.UUID(), nullable=True),
        _now("created_at"),
        sa.CheckConstraint(
            f"finding_sha256 {_HEX64}", name=op.f("ck_reference_anomaly_acks_finding_sha256_hex")
        ),
        sa.CheckConstraint(r"reason ~ '\S'", name=op.f("ck_reference_anomaly_acks_reason_present")),
        _user_fk("reference_anomaly_acks", "acked_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reference_anomaly_acks")),
        sa.UniqueConstraint(
            "rule",
            "dataset",
            "key_id",
            "finding_sha256",
            name=op.f("uq_reference_anomaly_acks_rule"),
        ),
    )

    op.create_table(
        "source_link_checks",
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("status", sa.Integer(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        _when("first_broken_at"),
        sa.CheckConstraint(
            "result IN ('ok', 'broken', 'moved', 'unknown')",
            name=op.f("ck_source_link_checks_result_known"),
        ),
        sa.PrimaryKeyConstraint("url", name=op.f("pk_source_link_checks")),
    )

    op.create_table(
        "corpus_object_checks",
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_bytes", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(f"sha256 {_HEX64}", name=op.f("ck_corpus_object_checks_sha256_hex")),
        sa.CheckConstraint(
            "result IN ('ok', 'missing', 'mismatch')",
            name=op.f("ck_corpus_object_checks_result_known"),
        ),
        sa.CheckConstraint(
            "(observed_bytes IS NOT NULL) = (result = 'mismatch') AND observed_bytes >= 0",
            name=op.f("ck_corpus_object_checks_observed_bytes_on_mismatch"),
        ),
        sa.PrimaryKeyConstraint("sha256", name=op.f("pk_corpus_object_checks")),
    )

    op.create_table(
        "anomaly_scan_fingerprints",
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.CheckConstraint(
            f"fingerprint {_HEX64}", name=op.f("ck_anomaly_scan_fingerprints_fingerprint_hex")
        ),
        sa.PrimaryKeyConstraint("rule", "fingerprint", name=op.f("pk_anomaly_scan_fingerprints")),
    )

    op.create_table(
        "admin_alerts",
        _uuid_pk(),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("link", sa.Text(), nullable=True),
        _now("created_at"),
        _now("last_seen_at"),
        sa.Column("times", sa.Integer(), server_default=sa.text("1"), nullable=False),
        _when("email_claimed_at"),
        _when("emailed_at"),
        _when("resolved_at"),
        sa.Column("resolved_by", sa.UUID(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "severity IN ('high', 'normal')", name=op.f("ck_admin_alerts_severity_known")
        ),
        sa.CheckConstraint("times >= 1", name=op.f("ck_admin_alerts_times_min")),
        sa.CheckConstraint(
            "resolved_by IS NULL OR resolved_at IS NOT NULL",
            name=op.f("ck_admin_alerts_resolver_when"),
        ),
        _user_fk("admin_alerts", "resolved_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_alerts")),
    )
    op.create_index(
        "uq_admin_alerts_open_dedupe_key",
        "admin_alerts",
        ["dedupe_key"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )

    op.create_table(
        "admin_alert_emails",
        _uuid_pk(),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=False),
        _when("sent_at"),
        sa.Column("severity_high", sa.Boolean(), nullable=False),
        sa.Column("alert_ids", postgresql.ARRAY(sa.UUID()), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_alert_emails")),
    )
    op.create_index("ix_admin_alert_emails_claimed_at", "admin_alert_emails", ["claimed_at"])
    op.execute(_ALERT_EMAIL_LOG_FUNCTION)
    op.execute(_ALERT_EMAIL_LOG_TRIGGER)

    op.execute("RESET lock_timeout")


def downgrade() -> None:
    """Downgrade schema. Drafts and changesets stay; drafts lose only their run link."""
    op.execute("SET lock_timeout = '5s'")
    op.drop_table("admin_alert_emails")  # its index and trigger go with it
    op.execute("DROP FUNCTION admin_alert_emails_append_only()")
    op.drop_index("uq_admin_alerts_open_dedupe_key", table_name="admin_alerts")
    op.drop_table("admin_alerts")
    op.drop_table("anomaly_scan_fingerprints")
    op.drop_table("corpus_object_checks")
    op.drop_table("source_link_checks")
    op.drop_table("reference_anomaly_acks")
    op.drop_index("ix_reference_drafts_changeset", table_name="reference_drafts")
    op.drop_index("ix_reference_drafts_automation_run", table_name="reference_drafts")
    op.drop_constraint(
        op.f("ck_reference_drafts_run_is_automation"), "reference_drafts", type_="check"
    )
    op.drop_constraint(
        op.f("fk_reference_drafts_automation_run_id_automation_runs"),
        "reference_drafts",
        type_="foreignkey",
    )
    op.drop_column("reference_drafts", "staged_payload")  # its checks go with it
    op.drop_column("reference_drafts", "automation_run_id")
    op.drop_index(op.f("ix_automation_run_steps_at"), table_name="automation_run_steps")
    op.drop_table("automation_run_steps")
    op.drop_index(op.f("ix_automation_runs_created_at"), table_name="automation_runs")
    op.drop_index("uq_automation_runs_open_job", table_name="automation_runs")
    op.drop_table("automation_runs")
    op.drop_table("automation_jobs")
    op.execute("RESET lock_timeout")
