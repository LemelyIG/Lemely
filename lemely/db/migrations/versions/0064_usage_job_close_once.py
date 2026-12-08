"""usage jobs: a closed job keeps its outcome.

Revision ID: 0064_usage_job_close_once
Revises: 0062_quiz_marking_claim
Create Date: 2026-12-04 00:00:00.000000

One trigger on ``usage_jobs``. Once a job is settled, released or expired, an UPDATE that
changes its status, ``reserved``, ``charged``, ``debt_created``, ``actual_cost_usd`` or
``settled_at`` raises, so a job is settled or released exactly once whatever the application
does. The ledger already closes only open jobs under row locks, so no existing write is
refused. No data change; ``downgrade`` drops the trigger and its function.
"""

from collections.abc import Sequence

from alembic import op

# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0064_usage_job_close_once"
down_revision: str | Sequence[str] | None = "0062_quiz_marking_claim"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: lemely.db.models.usage installs the same statements on create_all.
_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION usage_jobs_close_once() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'open' AND (
        NEW.status IS DISTINCT FROM OLD.status
        OR NEW.reserved IS DISTINCT FROM OLD.reserved
        OR NEW.charged IS DISTINCT FROM OLD.charged
        OR NEW.debt_created IS DISTINCT FROM OLD.debt_created
        OR NEW.actual_cost_usd IS DISTINCT FROM OLD.actual_cost_usd
        OR NEW.settled_at IS DISTINCT FROM OLD.settled_at
    ) THEN
        RAISE EXCEPTION 'usage job % is closed (%): its outcome cannot change',
            OLD.job_id, OLD.status;
    END IF;
    RETURN NEW;
END;
$$
"""

_TRIGGER_SQL = """
CREATE TRIGGER trg_usage_jobs_close_once
BEFORE UPDATE ON usage_jobs
FOR EACH ROW EXECUTE FUNCTION usage_jobs_close_once()
"""


def upgrade() -> None:
    op.execute(_FUNCTION_SQL)
    op.execute(_TRIGGER_SQL)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_usage_jobs_close_once ON usage_jobs")
    op.execute("DROP FUNCTION IF EXISTS usage_jobs_close_once()")
