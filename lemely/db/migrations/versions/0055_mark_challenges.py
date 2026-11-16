"""mark challenges: a student's challenge to one marked answer (lane L7).

Revision ID: 0055_mark_challenges
Revises: 0054_waitlist_email_confirmation
Create Date: 2026-11-15 00:00:00.000000

Adds ``reviewreason`` member ``student_challenge`` and the ``mark_challenges`` table.

``downgrade`` drops the table and rewrites ``review_queue`` rows that carry
``student_challenge`` to ``manual``, so the downgraded code never reads a member it
does not know. Postgres cannot drop an enum value, so the member stays in the type;
the upgrade uses ``ADD VALUE IF NOT EXISTS`` and is idempotent on a re-run.

NEEDS USER APPROVAL before it runs against any shared database.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055_mark_challenges"
down_revision: str | Sequence[str] | None = "0054_waitlist_email_confirmation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "mark_challenges"


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TYPE reviewreason ADD VALUE IF NOT EXISTS 'student_challenge'")
    op.create_table(
        TABLE,
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("attempt_id", sa.UUID(), nullable=False),
        sa.Column("question_result_id", sa.UUID(), nullable=False),
        sa.Column("student_id", sa.UUID(), nullable=False),
        sa.Column("review_queue_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("confidence_at_send", sa.Float(), nullable=False),
        sa.Column("compared_with_scheme", sa.Boolean(), server_default=sa.false(), nullable=False),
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
        sa.CheckConstraint(
            "char_length(reason) BETWEEN 20 AND 1000",
            name=op.f("ck_mark_challenges_reason_length"),
        ),
        sa.CheckConstraint(
            "confidence_at_send BETWEEN 0 AND 1",
            name=op.f("ck_mark_challenges_confidence_range"),
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["attempts.id"],
            name=op.f("fk_mark_challenges_attempt_id_attempts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["question_result_id"],
            ["question_results.id"],
            name=op.f("fk_mark_challenges_question_result_id_question_results"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_mark_challenges_student_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["review_queue_id"],
            ["review_queue.id"],
            name=op.f("fk_mark_challenges_review_queue_id_review_queue"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mark_challenges")),
        sa.UniqueConstraint(
            "question_result_id", name=op.f("uq_mark_challenges_question_result_id")
        ),
    )
    op.create_index("ix_mark_challenges_attempt_id", TABLE, ["attempt_id"])
    op.create_index("ix_mark_challenges_student_id", TABLE, ["student_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_mark_challenges_student_id", table_name=TABLE)
    op.drop_index("ix_mark_challenges_attempt_id", table_name=TABLE)
    op.drop_table(TABLE)
    op.execute("UPDATE review_queue SET reason = 'manual' WHERE reason = 'student_challenge'")
