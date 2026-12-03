"""Per-question state for a student's practice run (redesign lane L3).

One row per ``(submission, question)``, written when the student flags a
question or asks for it to be checked. ``quiz_answers`` keeps what the
student wrote. This table keeps what the run did with it: the flag, and the
outcome of the per-question check. ``corrected`` is the marker's
:class:`~lemely.core.schemas.CorrectedQuestion`, stored verbatim
(``model_dump(mode="json")``) so the final submit
(:mod:`lemely.db.quiz_marking_repo`) reuses it and never marks the same
answer twice.

Only ``practice``-kind quizzes write rows here. Teacher quizzes and
placement tests never do, so their marking path is unchanged.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.core.schemas import marker_scored
from lemely.db.base import Base
from lemely.db.models.enums import TimestampMixin

#: A ``checking`` row older than this is treated as failed (the server
#: restarted mid-check, say). It reads as ``failed``, can be restarted, and no
#: longer locks the answer.
CHECK_STALE_AFTER = timedelta(minutes=2)


class PracticeCheckStatus(enum.Enum):
    """Where one question's check is. ``failed`` is retryable and unlocks the answer."""

    checking = "checking"
    checked = "checked"
    failed = "failed"


class PracticeQuestionState(TimestampMixin, Base):
    """The flag and check outcome for one question of one practice submission."""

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

    def is_stale(self, now: datetime) -> bool:
        """Whether a running check's lease has expired."""
        return self.check_status == PracticeCheckStatus.checking and (
            self.check_started_at is None or now - self.check_started_at > CHECK_STALE_AFTER
        )

    def holds_unscored_result(self) -> bool:
        """Whether a ``checked`` row stores the marker's failure fallback, not a mark.

        ``correct_paper`` turns a per-question marker failure into a 0-mark row
        no marker scored and returns normally. Builds that stored that row as
        ``checked`` left it behind. It must never count as a check: it reads as
        ``failed``, unlocks the answer, and the final submit marks the question fresh.
        """
        if self.check_status != PracticeCheckStatus.checked or not self.corrected:
            return False
        source = self.corrected.get("marker_source")
        return isinstance(source, str) and not marker_scored(source)

    def retire_check(self) -> None:
        """Release an expired lease so its worker cannot write back."""
        self.check_status = PracticeCheckStatus.failed
        self.check_error = "check_failed"
        self.check_started_at = None


__all__ = ["CHECK_STALE_AFTER", "PracticeCheckStatus", "PracticeQuestionState"]
