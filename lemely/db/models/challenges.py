"""ORM model for a student's challenge to one marked answer (lane L7, S1 result).

A challenge is friction on purpose: a written reason (longer when the marker was
confident), at most :data:`CHALLENGES_PER_PAPER` per paper, and one per question.
Each opens a ``review_queue`` row with ``ReviewReason.student_challenge`` so it
reaches the student's teacher in the existing queue; ``review_queue_id`` links the
two, and its status is the challenge's status.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import TimestampMixin

#: The most challenges a student may send on one paper.
CHALLENGES_PER_PAPER = 3
#: The shortest reason the table accepts. The service asks for 40 characters on a
#: mark the marker was at least 70% sure of; 20 is the floor for any mark.
REASON_MIN_CHARS = 20
#: The longest reason the table accepts.
REASON_MAX_CHARS = 1000


class MarkChallenge(TimestampMixin, Base):
    """One student's challenge to one ``question_results`` row."""

    __tablename__ = "mark_challenges"
    __table_args__ = (
        sa.UniqueConstraint("question_result_id"),
        sa.Index("ix_mark_challenges_attempt_id", "attempt_id"),
        sa.Index("ix_mark_challenges_student_id", "student_id"),
        sa.CheckConstraint(
            f"char_length(reason) BETWEEN {REASON_MIN_CHARS} AND {REASON_MAX_CHARS}",
            name="reason_length",
        ),
        sa.CheckConstraint("confidence_at_send BETWEEN 0 AND 1", name="confidence_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("attempts.id", ondelete="CASCADE"), nullable=False
    )
    question_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("question_results.id", ondelete="CASCADE"),
        nullable=False,
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    review_queue_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("review_queue.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(sa.Text, nullable=False)
    confidence_at_send: Mapped[float] = mapped_column(sa.Float, nullable=False)
    compared_with_scheme: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
