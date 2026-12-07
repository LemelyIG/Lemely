"""Add a nullable fencing token for student marking runs.

Revision ID: 0071_upload_run_claim
Revises: 0070_merge_billing_kind_check

Deploy the migration before the new application; roll the application back before
removing the column. Existing upload data is not modified by the upgrade.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0071_upload_run_claim"
down_revision: str | Sequence[str] | None = "0070_merge_billing_kind_check"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.add_column("uploads", sa.Column("run_started_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.drop_column("uploads", "run_started_at")
    op.execute("RESET lock_timeout")
