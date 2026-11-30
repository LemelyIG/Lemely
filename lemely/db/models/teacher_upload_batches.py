"""ORM model for a teacher's bulk upload batch (redesign L6, cover linking)."""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import TimestampMixin


class TeacherUploadBatch(TimestampMixin, Base):
    """One bulk upload: one PDF per student, linked to students by reading each cover.

    ``teacher_papers.batch_id`` points here and cascades on delete. The optional
    shared mark scheme is copied onto each paper that has none. ``released_at`` and
    ``released_by`` are set together when the teacher releases the batch's marks.
    """

    __tablename__ = "teacher_upload_batches"
    __table_args__ = (
        sa.Index("ix_teacher_upload_batches_uploaded_by_created_at", "uploaded_by", "created_at"),
        sa.CheckConstraint("(released_at IS NULL) = (released_by IS NULL)", name="release_pair"),
        sa.CheckConstraint(
            "released_by IS NULL OR released_by = uploaded_by", name="releaser_is_uploader"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    scheme_storage_path: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    released_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )


__all__ = ["TeacherUploadBatch"]
