"""practice question states: per-question flag and check outcome for the practice run (L3).

Revision ID: 0055_practice_question_states
Revises: 0054_waitlist_email_confirmation
Create Date: 2026-11-15 00:00:00.000000

One new table and one new enum type. Entirely additive.

* ``practice_question_states``: one row per (quiz submission, quiz question)
  once the student flags the question or asks for it to be checked. Holds the
  flag, the check status (``practicecheckstatus``), the answer snapshot that
  was checked, the awarded marks, the marker's ``CorrectedQuestion`` as JSONB,
  the model cost, any error and ``check_attempts`` (model-backed checks started,
  capped at 3 per question per run). Unique on ``(submission_id, quiz_question_id)``.
  Rows cascade with their submission and question.

``downgrade`` drops the table (its index goes with it) and the enum type, nothing else.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0055_practice_question_states"
down_revision: str | Sequence[str] | None = "0054_waitlist_email_confirmation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "practice_question_states",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("submission_id", sa.UUID(), nullable=False),
        sa.Column("quiz_question_id", sa.UUID(), nullable=False),
        sa.Column("flagged", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "check_status",
            sa.Enum("checking", "checked", "failed", name="practicecheckstatus"),
            nullable=True,
        ),
        sa.Column("checked_answer_text", sa.Text(), nullable=True),
        sa.Column("checked_working_text", sa.Text(), nullable=True),
        sa.Column("awarded_marks", sa.Integer(), nullable=True),
        sa.Column("corrected", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("cost_usd", sa.Float(), server_default=sa.text("0"), nullable=False),
        sa.Column("check_error", sa.Text(), nullable=True),
        sa.Column("check_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("check_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["submission_id"],
            ["quiz_submissions.id"],
            name=op.f("fk_practice_question_states_submission_id_quiz_submissions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["quiz_question_id"],
            ["quiz_questions.id"],
            name=op.f("fk_practice_question_states_quiz_question_id_quiz_questions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_practice_question_states")),
    )
    op.create_index(
        "uq_practice_question_states",
        "practice_question_states",
        ["submission_id", "quiz_question_id"],
        unique=True,
    )


def downgrade() -> None:
    """Downgrade schema: drop the table (its index goes with it) and its enum type."""
    op.drop_table("practice_question_states")
    op.execute("DROP TYPE practicecheckstatus")
