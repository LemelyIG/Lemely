"""Marking progress, detected paper and saved crops.

Revision ID: 0056_marking_progress
Revises: 0054_waitlist_email_confirmation

The progress row belongs to either an upload or a teacher paper. Attempts and
claimed deliveries identify Cloud Tasks work; the JSON columns retain progress
and scan metadata. Downgrade removes the table and the three added columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0056_marking_progress"
down_revision: str | Sequence[str] | None = "0054_waitlist_email_confirmation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "marking_progress",
        sa.Column("paper_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_kind", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(16), nullable=True),
        sa.Column(
            "questions", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "missing_pages",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("mark_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("delivery", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("paper_id", name=op.f("pk_marking_progress")),
        sa.CheckConstraint(
            "owner_kind IN ('student', 'teacher')", name=op.f("ck_marking_progress_owner_kind")
        ),
    )
    op.add_column("uploads", sa.Column("metadata_json", postgresql.JSONB(), nullable=True))
    op.add_column("uploads", sa.Column("page_crops", postgresql.JSONB(), nullable=True))
    op.add_column("teacher_papers", sa.Column("page_crops", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("teacher_papers", "page_crops")
    op.drop_column("uploads", "page_crops")
    op.drop_column("uploads", "metadata_json")
    op.drop_table("marking_progress")
