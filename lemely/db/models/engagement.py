"""ORM models for XP events, streaks, and achievements (gamification layer)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import MasteryKind, TimestampMixin, XpSource


class XpEvent(TimestampMixin, Base):
    """A single XP award earned by a user for completing an activity.

    ``subject_code`` and ``dedupe_key`` were added in migration ``0013``
    (P5.2 chunk A, D5.1 §7/§8, corrected by D5.2) — see that migration's
    docstring for why ``dedupe_key`` is nullable with a *partial* unique
    index rather than ``NOT NULL``.
    """

    __tablename__ = "xp_events"
    __table_args__ = (
        sa.Index("ix_xp_events_user_id_awarded_on", "user_id", "awarded_on"),
        sa.Index("ix_xp_events_subject_code", "subject_code"),
        sa.Index(
            "uq_xp_events_user_source_dedupe",
            "user_id",
            "source",
            "dedupe_key",
            unique=True,
            postgresql_where=sa.text("dedupe_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    source: Mapped[XpSource] = mapped_column(
        sa.Enum(XpSource, name="xpsource"),
        nullable=False,
    )
    amount: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    awarded_on: Mapped[date] = mapped_column(sa.Date, nullable=False)
    subject_code: Mapped[str | None] = mapped_column(
        sa.String,
        sa.ForeignKey("subjects.code", ondelete="SET NULL"),
        nullable=True,
    )
    dedupe_key: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    event_metadata: Mapped[dict] = mapped_column(  # type: ignore[type-arg]
        JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"), name="metadata"
    )


class Streak(TimestampMixin, Base):
    """Running streak record for a user (one row per user)."""

    __tablename__ = "streaks"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    current_length: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=sa.literal(0)
    )
    longest_length: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=sa.literal(0)
    )
    last_active_on: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    freezes_available: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default=sa.literal(0)
    )


class MasteryEvent(TimestampMixin, Base):
    """One earned achievement (D1), detected honestly from real history.

    Exactly three kinds (:class:`MasteryKind`) — see
    ``lemely.core.achievements`` for the rule each one implements, and
    ``lemely.db.achievement_repo.AchievementService`` for how a row here gets
    written: lazily, on read, never by a ``POST`` route (there isn't one —
    achievements describe XP-earning behaviour, they do not create more of
    it).

    ``period_key`` is what makes evaluation idempotent (migration
    ``0037_mastery_events``'s docstring has the full reasoning): it is the
    fact each kind's period is really keyed on — the third qualifying
    paper's recorded date for ``subject_mastery``, the ISO week's Monday for
    ``weekly_top3``, the return date for ``comeback`` — so re-evaluating the
    same history twice inserts the same row twice and the unique constraint
    below turns the second attempt into a no-op, not a duplicate.
    """

    __tablename__ = "mastery_events"
    __table_args__ = (
        sa.Index("ix_mastery_events_user_id_earned_at", "user_id", "earned_at"),
        # A plain UniqueConstraint on a nullable column does not do what the
        # class docstring promises: Postgres treats every NULL as distinct
        # from every other NULL, so two `weekly_top3`/`comeback` rows (whose
        # `subject_code` is always NULL) would never collide and idempotency
        # would silently break for exactly the two kinds that most need it.
        # `coalesce(subject_code, '')` folds NULL to one comparable value —
        # see migration `0037_mastery_events`'s docstring for the same note.
        sa.Index(
            "uq_mastery_events_user_kind_subject_period",
            "user_id",
            "kind",
            sa.func.coalesce(sa.column("subject_code"), ""),
            "period_key",
            unique=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[MasteryKind] = mapped_column(
        sa.Enum(MasteryKind, name="masterykind"),
        nullable=False,
    )
    subject_code: Mapped[str | None] = mapped_column(
        sa.String,
        sa.ForeignKey("subjects.code", ondelete="SET NULL"),
        nullable=True,
    )
    period_key: Mapped[str] = mapped_column(sa.String, nullable=False)
    earned_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    evidence: Mapped[dict] = mapped_column(  # type: ignore[type-arg]
        JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
    )


__all__ = ["MasteryEvent", "Streak", "XpEvent"]
