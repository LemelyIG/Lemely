"""Upload batches and cover-link state on teacher papers (redesign L6).

Revision ID: 0064_bulk_upload_link
Revises: 0063_upload_results_link

New table ``teacher_upload_batches``, and three nullable columns on ``teacher_papers``:
``batch_id`` (FK, ON DELETE CASCADE), ``link_state`` (String with a CHECK, not a PG enum) and
``link_candidates`` (JSONB, student ids and scores only). A partial unique index allows one live
paper per student per batch. Everything is nullable with no backfill, so existing rows are
untouched. Only the uploader can release, so ``released_by`` is CHECKed equal to
``uploaded_by`` and both FKs cascade. Downgrade drops the index, checks, FKs, columns and then the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0064_bulk_upload_link"
down_revision: str | Sequence[str] | None = "0063_upload_results_link"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LINK_STATES = "'auto','confirmed','declined','weak','no_match','no_name','no_roster','read_failed'"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "teacher_upload_batches",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("uploaded_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scheme_storage_path", sa.String(), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "(released_at IS NULL) = (released_by IS NULL)",
            name=op.f("ck_teacher_upload_batches_release_pair"),
        ),
        sa.CheckConstraint(
            "released_by IS NULL OR released_by = uploaded_by",
            name=op.f("ck_teacher_upload_batches_releaser_is_uploader"),
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_teacher_upload_batches_uploaded_by_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["released_by"],
            ["users.id"],
            name=op.f("fk_teacher_upload_batches_released_by_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_teacher_upload_batches")),
    )
    op.create_index(
        "ix_teacher_upload_batches_uploaded_by_created_at",
        "teacher_upload_batches",
        ["uploaded_by", "created_at"],
    )

    op.add_column(
        "teacher_papers", sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=True)
    )
    op.add_column("teacher_papers", sa.Column("link_state", sa.String(16), nullable=True))
    op.add_column(
        "teacher_papers",
        sa.Column("link_candidates", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_teacher_papers_batch_id_teacher_upload_batches"),
        "teacher_papers",
        "teacher_upload_batches",
        ["batch_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(
        op.f("ck_teacher_papers_link_state"),
        "teacher_papers",
        f"link_state IN ({LINK_STATES})",
    )
    op.create_index("ix_teacher_papers_batch_id", "teacher_papers", ["batch_id"])
    op.create_index(
        "uq_teacher_papers_batch_student",
        "teacher_papers",
        ["batch_id", "student_id"],
        unique=True,
        postgresql_where=sa.text(
            "batch_id IS NOT NULL AND student_id IS NOT NULL AND deleted_at IS NULL"
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("uq_teacher_papers_batch_student", table_name="teacher_papers")
    op.drop_index("ix_teacher_papers_batch_id", table_name="teacher_papers")
    op.drop_constraint(op.f("ck_teacher_papers_link_state"), "teacher_papers", type_="check")
    op.drop_constraint(
        op.f("fk_teacher_papers_batch_id_teacher_upload_batches"),
        "teacher_papers",
        type_="foreignkey",
    )
    op.drop_column("teacher_papers", "link_candidates")
    op.drop_column("teacher_papers", "link_state")
    op.drop_column("teacher_papers", "batch_id")
    op.drop_index("ix_teacher_upload_batches_uploaded_by_created_at", "teacher_upload_batches")
    op.drop_table("teacher_upload_batches")
