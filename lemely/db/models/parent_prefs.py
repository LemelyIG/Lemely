"""Parent-only preferences (lane L11): the weekly summary email, per child and subject.

One row per ``(parent, child, subject)`` that the parent has ever switched.
No row means :data:`lemely.db.parent_weekly_email_repo.DEFAULT_WEEKLY_ENABLED`.
Rows survive an unlink on purpose (a re-link restores the parent's choice);
readers filter to currently linked children. Deleting either user removes the
row (``ON DELETE CASCADE``).
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import TimestampMixin


class ParentWeeklyEmailPref(TimestampMixin, Base):
    """Whether a parent gets the Sunday summary for one child's subject."""

    __tablename__ = "parent_weekly_email_prefs"

    parent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    child_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    subject_code: Mapped[str] = mapped_column(sa.String(4), primary_key=True)
    enabled: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)


class ParentInstantEmailPref(TimestampMixin, Base):
    """Whether a parent gets one kind of instant email (opt-in; no row means off)."""

    __tablename__ = "parent_instant_email_prefs"
    __table_args__ = (
        sa.CheckConstraint(
            "kind IN ('paper_marked','teacher_message','look_at')", name="ck_parent_instant_kind"
        ),
    )

    parent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(sa.String(24), primary_key=True)
    enabled: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
