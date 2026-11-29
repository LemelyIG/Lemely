"""Where a teacher upload's marks can be read (decision 9, redesign L6).

Revision ID: 0061_upload_results_link
Revises: 0056_marking_progress

Three nullable columns on ``teacher_papers``. A class set links to a class and an exam key, a
single-student upload to a student (the existing ``student_id``) and an attempt. All are NULL
until a writer sets them, so existing rows are untouched. The exam key and the class are set
together or not at all. Downgrade drops the check and the columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0061_upload_results_link"
down_revision: str | Sequence[str] | None = "0056_marking_progress"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "teacher_papers",
        sa.Column("result_class_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column("teacher_papers", sa.Column("result_exam_key", sa.String(120), nullable=True))
    op.add_column(
        "teacher_papers",
        sa.Column("result_attempt_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_teacher_papers_result_class_id_classes"),
        "teacher_papers",
        "classes",
        ["result_class_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_teacher_papers_result_attempt_id_attempts"),
        "teacher_papers",
        "attempts",
        ["result_attempt_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint(
        op.f("ck_teacher_papers_result_class_pair"),
        "teacher_papers",
        "(result_class_id IS NULL) = (result_exam_key IS NULL)",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("ck_teacher_papers_result_class_pair"), "teacher_papers", type_="check")
    op.drop_constraint(
        op.f("fk_teacher_papers_result_attempt_id_attempts"), "teacher_papers", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_teacher_papers_result_class_id_classes"), "teacher_papers", type_="foreignkey"
    )
    op.drop_column("teacher_papers", "result_attempt_id")
    op.drop_column("teacher_papers", "result_exam_key")
    op.drop_column("teacher_papers", "result_class_id")
