"""ORM model for a marking run's live progress."""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import TimestampMixin


class MarkingProgress(TimestampMixin, Base):
    """Progress for an upload or teacher paper, authorised through its owning table.

    The polymorphic paper id has no foreign key. Questions contain per-question
    ids, states and optional blank flags.
    """

    __tablename__ = "marking_progress"
    __table_args__ = (
        sa.CheckConstraint("owner_kind IN ('student', 'teacher')", name="owner_kind"),
    )

    paper_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_kind: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    stage: Mapped[str | None] = mapped_column(sa.String(16), nullable=True)
    questions: Mapped[list[dict[str, str | bool | None]]] = mapped_column(
        JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
    )
    missing_pages: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
    )
    mark_started_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default=sa.text("0"))
    delivery: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)


__all__ = ["MarkingProgress"]
