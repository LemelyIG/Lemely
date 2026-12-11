"""audited grading-console question mark overrides

Revision ID: 0082_console_question_overrides
Revises: 0051_tutor_evidence_uploads
Create Date: 2026-12-10 00:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0082_console_question_overrides"
down_revision: str | Sequence[str] | None = "0081_pearson_january_session"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "console_question_overrides",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("teacher_paper_id", sa.UUID(), nullable=False),
        sa.Column("question_id", sa.Text(), nullable=False),
        sa.Column("awarded_marks", sa.Integer(), nullable=False),
        sa.Column("breakdown", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("actor_id", sa.UUID(), nullable=False),
        sa.Column("overridden_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name=op.f("fk_console_question_overrides_actor_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["teacher_paper_id"], ["teacher_papers.id"],
            name=op.f("fk_console_question_overrides_teacher_paper_id_teacher_papers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_console_question_overrides")),
        sa.UniqueConstraint(
            "teacher_paper_id", "question_id",
            name="uq_console_question_overrides_paper_question",
        ),
    )


def downgrade() -> None:
    op.drop_table("console_question_overrides")
