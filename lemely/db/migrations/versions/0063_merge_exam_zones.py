"""Merge the mark-challenges head (``0055_mark_challenges``) and the exam-zones head.

``0055_mark_challenges`` (PR #384) and ``0062_exam_zones`` (PR #391) were each chained from
``0061_flashcard_generation`` and merged to ``develop`` separately, which leaves Alembic with two
heads. ``alembic upgrade head`` refuses to run while "head" is ambiguous
(``.github/workflows/deploy.yml`` ``migrate`` job, ``.github/workflows/ci.yml``,
``docker-entrypoint.sh``).

This revision does nothing to the schema. It is the join point only, exactly like
``0035_merge_parent_invites_review``, ``0043_merge_heads`` and ``0060_merge_heads``. The order
Alembic picks between the two parents does not matter, because the two revisions touch disjoint
schema (mark challenges versus exam zones).

The merge preserves the existing revision IDs on both sides. Lanes still in flight must chain
from ``0063_merge_exam_zones``.

Revision ID: 0063_merge_exam_zones
Revises: 0055_mark_challenges, 0062_exam_zones
Create Date: 2026-11-30 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
# "0063_merge_exam_zones" is 21.
revision: str = "0063_merge_exam_zones"
down_revision: str | Sequence[str] | None = (
    "0055_mark_challenges",
    "0062_exam_zones",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """No schema change: this revision only merges the mark-challenges and exam-zones heads."""


def downgrade() -> None:
    """No schema change: this revision only merges the mark-challenges and exam-zones heads."""
