"""quiz submissions: marking claim fence.

Revision ID: 0062_quiz_marking_claim
Revises: 0061_flashcard_generation
Create Date: 2026-11-29 00:00:00.000000

One nullable column, ``quiz_submissions.marking_claimed_at``. Marking runs from a Cloud Task
that is delivered at least once; the worker claims the submission with one conditional UPDATE
before any paid model call, so only one delivery marks it. Additive; ``downgrade`` drops it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0062_quiz_marking_claim"
down_revision: str | Sequence[str] | None = "0061_flashcard_generation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "quiz_submissions",
        sa.Column("marking_claimed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("quiz_submissions", "marking_claimed_at")
