"""Achievements: `mastery_events` table and the three honest triggers (D1).

Three kinds, one table (`masterykind`: `subject_mastery`, `weekly_top3`,
`comeback`) — see `lemely.core.achievements` for the rule each detects and
`lemely.db.achievement_repo.AchievementService` for how a row here gets
written: lazily, on read (`GET /api/student/achievements`), never by a
`POST` route. There is no such route because an achievement describes
XP-earning behaviour a student's history already shows; it does not create
more of it.

`period_key` is what makes lazy, repeated evaluation idempotent. Each kind
is keyed on the fact that actually identifies "this specific earning", not
on a wall-clock timestamp:

* `subject_mastery`: the third qualifying paper's `recorded_at` date. A
  fourth A-grade paper extending the same run does not shift this key, so
  it does not re-earn the achievement; a later dip and a fresh run of three
  produces a new key and earns it again.
* `weekly_top3`: the ISO week's Monday (the same `week_bounds` the
  leaderboard uses), so re-evaluating on every day of that week keeps
  hitting the same key.
* `comeback`: the return date (the `xp_events.awarded_on` that closed a
  >=14-day gap).

`subject_code` is nullable — only `subject_mastery` carries one — and FKs
`subjects.code` `ON DELETE SET NULL` rather than cascading a delete: a
subject going away should not erase a student's already-earned badge, only
its subject attribution (the same non-cascading choice `xp_events
.subject_code` already made, migration `0013`).

`uq_mastery_events_user_kind_subject_period` is the actual idempotency
guarantee — `AchievementService.evaluate` inserts speculatively and treats
a violation of exactly this constraint as "already earned", the same
pattern `xp_events`' `uq_xp_events_user_source_dedupe` established for XP
dedupe (D5.1 §8). It is a *functional* unique index on
`coalesce(subject_code, '')` rather than a plain `UniqueConstraint` on the
raw nullable column: Postgres treats every NULL as distinct from every
other NULL, so a plain constraint would never collide two `weekly_top3` or
`comeback` rows — the two kinds whose `subject_code` is always NULL, and
therefore the two kinds idempotency matters most for.

Revision ID: 0037_mastery_events
Revises: 0036_upload_idempotency_key
Create Date: 2026-09-15 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB, UUID

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0037_mastery_events"
down_revision: str | Sequence[str] | None = "0036_upload_idempotency_key"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the `masterykind` enum and the `mastery_events` table."""
    mastery_kind = sa.Enum(
        "subject_mastery",
        "weekly_top3",
        "comeback",
        name="masterykind",
    )
    mastery_kind.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "mastery_events",
        sa.Column(
            "id",
            UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "kind",
            postgresql.ENUM(
                "subject_mastery",
                "weekly_top3",
                "comeback",
                name="masterykind",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "subject_code",
            sa.String(),
            sa.ForeignKey("subjects.code", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("period_key", sa.String(), nullable=False),
        sa.Column("earned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "evidence",
            JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_mastery_events_user_id_earned_at",
        "mastery_events",
        ["user_id", "earned_at"],
    )
    # Functional unique index — see this migration's module docstring for
    # why `coalesce(subject_code, '')` replaces the raw nullable column.
    op.execute(
        "CREATE UNIQUE INDEX uq_mastery_events_user_kind_subject_period "
        "ON mastery_events (user_id, kind, COALESCE(subject_code, ''), period_key)"
    )


def downgrade() -> None:
    """Drop `mastery_events` and the `masterykind` enum."""
    op.drop_table("mastery_events")
    sa.Enum(name="masterykind").drop(op.get_bind(), checkfirst=True)
