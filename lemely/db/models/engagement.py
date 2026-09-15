"""ORM models for XP events, streaks, and achievements (gamification layer)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import MasteryKind, QuestKind, TimestampMixin, XpSource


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

    ``earned_at`` is the underlying event's date, not the moment this row
    was detected: :meth:`~lemely.db.achievement_repo.AchievementService
    ._insert_if_new` sets it from the same date ``period_key`` is keyed on
    (see above), so a paper marked six months ago that only just started
    qualifying reads as earned six months ago, not "just now".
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


class Quest(TimestampMixin, Base):
    """One of a day's three quests (D1c), lazily created the first time it is read.

    Exactly one row per ``(user_id, quest_date, kind)`` — the unique
    constraint below is what makes lazy creation idempotent against a
    concurrent second read the same day (``QuestService``'s own
    "already exists" fallback, mirroring the pattern migration
    ``0037_mastery_events``'s functional index established for
    ``mastery_events``). ``target``/``xp_reward`` are copied from
    ``lemely.core.quests.QUEST_DEFINITIONS``/``QUEST_XP`` at creation time
    rather than read live from that module on every request, so a quest a
    student already saw never silently changes shape mid-day if the constant
    is ever tuned.
    """

    __tablename__ = "quests"
    __table_args__ = (
        sa.UniqueConstraint("user_id", "quest_date", "kind", name="uq_quests_user_date_kind"),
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
    quest_date: Mapped[date] = mapped_column(sa.Date, nullable=False)
    kind: Mapped[QuestKind] = mapped_column(
        sa.Enum(QuestKind, name="questkind"),
        nullable=False,
    )
    target: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    xp_reward: Mapped[int] = mapped_column(sa.Integer, nullable=False)


class QuestProgress(TimestampMixin, Base):
    """Completion state for one :class:`Quest` row — the only part of a quest that mutates.

    Progress itself is never stored here — it is derived from ``xp_events``
    on every read (``QuestService``'s own docstring) — this table only
    records the one fact that must persist once true: that the quest's
    target was reached, and which ``xp_events`` row (if any) paid the
    reward. ``completed_at``/``reward_event_id`` are set exactly once, the
    first time a read finds the derived progress has reached ``target``;
    a later re-derivation the same day cannot un-complete a quest or award
    it a second time (D1c behaviours 1/2).
    """

    __tablename__ = "quest_progress"

    quest_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("quests.id", ondelete="CASCADE"),
        primary_key=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    reward_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("xp_events.id", ondelete="SET NULL"),
        nullable=True,
    )


__all__ = ["MasteryEvent", "Quest", "QuestProgress", "Streak", "XpEvent"]
