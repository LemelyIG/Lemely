"""Multi-source question pools: `quizzes.pool_sources` list column (D2d).

Adds `quizzes.pool_sources jsonb null`, backfilled from the existing
single-valued `pool_source` column via `jsonb_build_array`. `pool_source`
stays for one release — see `lemely.db.models.quizzes.Quiz.pool_sources`'s
docstring for the read-fallback rule — and neither `upgrade` nor `downgrade`
here touches it.

Revision ID: 0039_quiz_pool_sources
Revises: 0038_quests
Create Date: 2026-09-15 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0039_quiz_pool_sources"
down_revision: str | Sequence[str] | None = "0038_quests"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add `quizzes.pool_sources`, backfilled from `pool_source`."""
    op.add_column("quizzes", sa.Column("pool_sources", postgresql.JSONB(), nullable=True))
    op.execute(
        "UPDATE quizzes SET pool_sources = jsonb_build_array(pool_source::text) "
        "WHERE pool_source IS NOT NULL"
    )


def downgrade() -> None:
    """Drop `pool_sources`. `pool_source` is untouched."""
    op.drop_column("quizzes", "pool_sources")
