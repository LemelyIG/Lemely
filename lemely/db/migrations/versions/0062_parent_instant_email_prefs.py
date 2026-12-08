"""parent instant email prefs: per-parent, per-kind instant email flags (lane L11).

Revision ID: 0062_parent_instant_email_prefs
Revises: 0061_parent_weekly_email_prefs
Create Date: 2026-11-29 00:00:00.000000

One new table keyed (parent_id, kind), parent cascading on delete. Additive;
downgrade drops the table and nothing else.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0062_parent_instant_email_prefs"
down_revision: str | Sequence[str] | None = "0061_parent_weekly_email_prefs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "parent_instant_email_prefs"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("parent_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["parent_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("parent_id", "kind"),
        sa.CheckConstraint(
            "kind IN ('paper_marked','teacher_message','look_at')", name="ck_parent_instant_kind"
        ),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
