"""Daily quests: `quests` + `quest_progress` tables, `quest_completed` XP source (D1c).

Three quests a day, one per :class:`~lemely.db.models.enums.QuestKind`
(``mark_paper``, ``review_cards``, ``complete_practice``) — see
``lemely.core.quests`` for the target and the ``xp_events`` source each kind's
progress counts, and ``lemely.db.quest_repo.QuestService`` for how a day's
three rows get created: lazily, on read (``GET /api/student/quests``), only
for today (no backfill, no sweeper).

Two tables because completion is the only thing that ever changes after a
quest is created (progress itself is derived from ``xp_events`` on every
read, never stored): ``quests`` is the immutable "what is today's set", and
``quest_progress`` is the one mutable fact — has it been completed, and which
``xp_events`` row (if any) paid the reward — kept in its own row so a quest's
identity and its completion state have distinct lifecycles, the same split
``xp_events``/``streaks`` already makes between an append-only ledger and a
resolved-on-read summary.

``uq_quests_user_date_kind`` is what makes lazy per-day creation idempotent
against a concurrent second read the same day: a speculative insert that
violates it means "today's set already exists", the same
insert-then-catch-the-unique-violation pattern migration `0037_mastery_events`
established for `mastery_events`.

`ALTER TYPE ... ADD VALUE` follows the additive-enum pattern of migrations
`0019` and `0034_parent_invites`: transaction-safe from PostgreSQL 12 onward
as long as the new value is only declared here and not used in the same
transaction, and `IF NOT EXISTS` keeps this re-runnable. As with those two,
the value cannot be dropped on downgrade — PostgreSQL has no `ALTER TYPE ...
DROP VALUE`.

Revision ID: 0038_quests
Revises: 0037_mastery_events
Create Date: 2026-09-15 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0038_quests"
down_revision: str | Sequence[str] | None = "0037_mastery_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the `questkind` enum, `quests`/`quest_progress`, and `quest_completed`."""
    op.execute("ALTER TYPE xpsource ADD VALUE IF NOT EXISTS 'quest_completed'")

    quest_kind = sa.Enum(
        "mark_paper",
        "review_cards",
        "complete_practice",
        name="questkind",
    )
    quest_kind.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "quests",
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
        sa.Column("quest_date", sa.Date(), nullable=False),
        sa.Column(
            "kind",
            postgresql.ENUM(
                "mark_paper",
                "review_cards",
                "complete_practice",
                name="questkind",
                create_type=False,
            ),
            nullable=False,
        ),
        sa.Column("target", sa.Integer(), nullable=False),
        sa.Column("xp_reward", sa.Integer(), nullable=False),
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
        sa.UniqueConstraint("user_id", "quest_date", "kind", name="uq_quests_user_date_kind"),
    )
    op.create_index("ix_quests_user_id_quest_date", "quests", ["user_id", "quest_date"])

    op.create_table(
        "quest_progress",
        sa.Column(
            "quest_id",
            UUID(as_uuid=True),
            sa.ForeignKey("quests.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "reward_event_id",
            UUID(as_uuid=True),
            sa.ForeignKey("xp_events.id", ondelete="SET NULL"),
            nullable=True,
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


def downgrade() -> None:
    """Drop `quest_progress`, `quests`, and the `questkind` enum.

    `quest_completed` stays on `xpsource` — see this migration's docstring.
    """
    op.drop_table("quest_progress")
    op.drop_table("quests")
    sa.Enum(name="questkind").drop(op.get_bind(), checkfirst=True)
