"""Per-question state for a student's practice run (redesign lane L3).

One row per ``(submission, question)``, written when the student flags a
question. ``quiz_answers`` keeps what the student wrote; this table keeps the
flag, which sends the question to teacher review at submit.

The ``check_*``, ``checked_*``, ``awarded_marks``, ``corrected``, ``cost_usd``
and ``check_attempts`` columns, and the ``practicecheckstatus`` enum, are
retired. The per-question "check this question" feature was removed on
2026-12-06 and nothing reads or writes them. They stay mapped only because the
migration (``0062_practice_question_states``) created them: dropping them takes
a new migration, which is the owner's decision.

Only ``practice``-kind quizzes write rows here. Teacher quizzes and
placement tests never do, so their marking path is unchanged.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import TimestampMixin


class PracticeCheckStatus(enum.Enum):
    """Retired: where one question's check was. Kept for the ``practicecheckstatus`` column."""

    checking = "checking"
    checked = "checked"
    failed = "failed"


class PracticeQuestionState(TimestampMixin, Base):
    """The student's flag for one question of one practice submission."""

    __tablename__ = "practice_question_states"
    __table_args__ = (
        sa.Index("uq_practice_question_states", "submission_id", "quiz_question_id", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("quiz_submissions.id", ondelete="CASCADE"),
        nullable=False,
    )
    quiz_question_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("quiz_questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    flagged: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.false())
    # Retired columns (see the module docstring): nothing reads or writes them.
    check_status: Mapped[PracticeCheckStatus | None] = mapped_column(
        sa.Enum(PracticeCheckStatus, name="practicecheckstatus"),
        nullable=True,
    )
    checked_answer_text: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    checked_working_text: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    awarded_marks: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    corrected: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # type: ignore[type-arg]
    cost_usd: Mapped[float] = mapped_column(sa.Float, nullable=False, server_default=sa.text("0"))
    check_error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    check_attempts: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=sa.text("0")
    )
    check_started_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    checked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


__all__ = ["PracticeCheckStatus", "PracticeQuestionState"]
