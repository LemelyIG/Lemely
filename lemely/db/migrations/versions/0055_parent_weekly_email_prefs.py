"""parent weekly email prefs: per-child, per-subject weekly summary flags (lane L11).

Revision ID: 0055_parent_weekly_email_prefs
Revises: 0054_waitlist_email_confirmation
Create Date: 2026-11-15 00:00:00.000000

One new table, ``parent_weekly_email_prefs``, keyed ``(parent_id, child_id,
subject_code)``, both user columns cascading on delete. Additive: no existing
table changes. ``downgrade`` drops the table and nothing else.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0055_parent_weekly_email_prefs"
down_revision: str | Sequence[str] | None = "0054_waitlist_email_confirmation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "parent_weekly_email_prefs"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        TABLE,
        sa.Column("parent_id", sa.UUID(), nullable=False),
        sa.Column("child_id", sa.UUID(), nullable=False),
        sa.Column("subject_code", sa.String(length=4), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["parent_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["child_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("parent_id", "child_id", "subject_code"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table(TABLE)
