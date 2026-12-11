"""ORM models for review queue, announcements, notifications, and acks.

Covers the review queue, announcements, notifications, and at-risk
acknowledgements tables.
"""

from __future__ import annotations

import uuid
from datetime import datetime, time

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from lemely.core.at_risk import AtRiskReason
from lemely.db.base import Base
from lemely.db.models.enums import (
    NotificationType,
    ReviewReason,
    ReviewStatus,
    TimestampMixin,
)


class ReviewQueueItem(TimestampMixin, Base):
    """A marked question that requires teacher review, from either source.

    A row hangs off **exactly one** of two sources (``ck_review_queue_one_source``,
    migration ``0034``):

    * ``attempt_id`` — a student submission, written by
      ``AttemptRepository.persist_correction``. Its question is a real
      ``question_results`` row (``question_result_id``), which is where a
      teacher's mark override is persisted.
    * ``teacher_paper_id`` — a scan uploaded through the grading console,
      written by ``TeacherPaperRepository.finish``. A console paper is never
      attributed to a student (``teacher_papers.student_id`` is always NULL,
      D1.12) so it has no ``Attempt`` and no ``question_results`` rows at all;
      its per-question marks live inside ``teacher_papers.report_json`` and the
      flagged question is named by the mark scheme's own ``question_id``.

    The two FKs are the discriminator — there is no separate "source" column
    that could disagree with them.
    """

    __tablename__ = "review_queue"
    __table_args__ = (
        sa.Index("ix_review_queue_status", "status"),
        sa.Index(
            "ix_review_queue_teacher_paper",
            "teacher_paper_id",
            postgresql_where=sa.text("teacher_paper_id IS NOT NULL"),
        ),
        sa.CheckConstraint(
            "(attempt_id IS NOT NULL) <> (teacher_paper_id IS NOT NULL)",
            name="one_source",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("attempts.id", ondelete="CASCADE"),
        nullable=True,
    )
    teacher_paper_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("teacher_papers.id", ondelete="CASCADE"),
        nullable=True,
    )
    question_result_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("question_results.id"),
        nullable=True,
    )
    #: The mark scheme's question id, for a console-sourced row only — there is
    #: no ``question_results`` row to point ``question_result_id`` at.
    question_id: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    reason: Mapped[ReviewReason] = mapped_column(
        sa.Enum(ReviewReason, name="reviewreason"),
        nullable=False,
    )
    status: Mapped[ReviewStatus] = mapped_column(
        sa.Enum(ReviewStatus, name="reviewstatus"),
        nullable=False,
        server_default=sa.text("'open'::reviewstatus"),
    )
    assigned_teacher_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id"),
        nullable=True,
    )
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id"),
        nullable=True,
    )
    resolution_note: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    #: Migration ``0037`` (F4/N2): True when this row exists for random-audit
    #: sampling (``ReviewReason.random_audit``) rather than a marking or
    #: integrity signal. Added alongside F4's enum rebuild so N2 does not
    #: need a second Alembic head; N2 itself (the sampler that sets it) is
    #: not implemented here. Defaults False on every existing row.
    #: ``default=False`` alongside ``server_default`` so an unflushed,
    #: freshly-constructed :class:`ReviewQueueItem` also reads ``False``
    #: rather than ``None`` before it ever reaches the database.
    is_audit: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    """Set with ``status = withdrawn`` when the attempt was soft-deleted.

    Holds **exactly** the attempt's ``deleted_at``, which is what lets restore
    reopen precisely the items that deletion withdrew and no others
    (design 2026-09-22 §6).
    """

    question_result: Mapped[object] = relationship(
        "QuestionResult", back_populates="review_queue_items"
    )


class ConsoleQuestionOverride(Base):
    """Audited teacher mark override for a grading-console question."""

    __tablename__ = "console_question_overrides"
    __table_args__ = (
        sa.UniqueConstraint(
            "teacher_paper_id", "question_id", name="uq_console_question_overrides_paper_question"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    teacher_paper_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("teacher_papers.id", ondelete="CASCADE"),
        nullable=False,
    )
    question_id: Mapped[str] = mapped_column(sa.Text, nullable=False)
    awarded_marks: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    breakdown: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # type: ignore[type-arg]
    note: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False
    )
    overridden_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class Announcement(TimestampMixin, Base):
    """An announcement published by a teacher or school admin.

    ``notified_at`` (migration ``0030``, push-delivery spec §1) is when the
    notification fan-out for this row **completed**; ``NULL`` means it has not.
    The composer stamps it right after an immediate fan-out; the sweeper in
    :mod:`lemely.web.scheduled_notifications` claims unstamped rows whose
    ``publish_at`` has passed, fans out, and stamps **after** the send — so a
    crash between the two re-runs the row, and migration ``0018``'s unique
    index on ``notifications`` makes that re-run harmless. The partial index is
    the only shape the sweeper's claim needs.
    """

    __tablename__ = "announcements"
    __table_args__ = (
        sa.Index(
            "ix_announcements_due_unnotified",
            "publish_at",
            postgresql_where=sa.text("notified_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id"),
        nullable=False,
    )
    school_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("schools.id"),
        nullable=True,
    )
    class_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("classes.id"),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(sa.String, nullable=False)
    body: Mapped[str] = mapped_column(sa.Text, nullable=False)
    publish_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class AnnouncementRead(TimestampMixin, Base):
    """A read receipt: this user opened this announcement, at this time.

    The receipt **is** the row. There is no "unread" row and no boolean —
    ``announcements`` holds one row per audience rather than per recipient
    (a class-wide post is a single row hundreds of students see), so unread
    can only be expressed as the absence of a receipt. See migration
    ``0016_announcement_reads`` for why that shape was chosen over a flag.

    ``uq_announcement_reads_pair`` is what makes marking-as-read idempotent
    under concurrency; ``read_at`` is the *first* read and is never moved by
    a re-open.
    """

    __tablename__ = "announcement_reads"
    __table_args__ = (
        sa.UniqueConstraint("announcement_id", "user_id", name="uq_announcement_reads_pair"),
        sa.Index("ix_announcement_reads_user_id_announcement_id", "user_id", "announcement_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    announcement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("announcements.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    read_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)


class Notification(TimestampMixin, Base):
    """An in-app notification delivered to a specific user."""

    __tablename__ = "notifications"
    __table_args__ = (
        sa.Index("ix_notifications_user_id_read_at", "user_id", "read_at"),
        sa.Index(
            "uq_notifications_user_type_dedupe",
            "user_id",
            "type",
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
    type: Mapped[NotificationType] = mapped_column(
        sa.Enum(NotificationType, name="notificationtype"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(sa.String, nullable=False)
    body: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    payload: Mapped[dict] = mapped_column(  # type: ignore[type-arg]
        JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
    )
    read_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(sa.String, nullable=True)


class PushSubscription(TimestampMixin, Base):
    """One browser's Web Push subscription for one user (P5.6, D5.9 §4).

    **This is not** :class:`~lemely.db.models.users.Device`. A ``devices`` row
    is a *session* the 3-device limit counts (D1.11); a row here is a *push
    endpoint* a browser handed us. The two are deliberately separate: a user
    can revoke a push subscription without ending their session, a session can
    exist on a browser that never granted notification permission, and the
    push service can kill an endpoint without the session being affected.
    Folding push keys into ``devices`` would make one of those three states
    unrepresentable.

    **``endpoint`` is unique across the whole table, not per user, and that is
    a privacy constraint rather than a tidiness one.** The endpoint URL
    identifies a browser install. If two users sign in on one browser, the
    second subscription carries the *same* endpoint, and a per-user unique
    would leave the first user's row in place — so the first user's
    notifications would keep being pushed to a browser now being used by the
    second. Global uniqueness forces the re-subscribe to *move* the row to the
    new user instead (see :meth:`~lemely.db.notification_repo.NotificationService.subscribe`).

    ``p256dh`` and ``auth`` are the browser's public encryption material,
    handed to us by ``PushSubscription.toJSON()``. They are useless without
    the browser's private key, so they are not secrets — but they are also
    never returned on any wire DTO, because nothing a client needs is in them.
    """

    __tablename__ = "push_subscriptions"
    __table_args__ = (sa.Index("ix_push_subscriptions_user_id", "user_id"),)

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
    endpoint: Mapped[str] = mapped_column(sa.Text, nullable=False, unique=True)
    p256dh: Mapped[str] = mapped_column(sa.String, nullable=False)
    auth: Mapped[str] = mapped_column(sa.String, nullable=False)
    user_agent: Mapped[str | None] = mapped_column(sa.String, nullable=True)


class AtRiskAcknowledgement(TimestampMixin, Base):
    """A teacher's "seen this" tag on one (student, reason) at-risk flag (D3.5, T-06).

    **Why this table exists at all.** At-risk flags are derived, not stored —
    :func:`lemely.core.at_risk.assess_at_risk` recomputes them from history on
    every request (D3.3), so there is no flag row an acknowledgement could
    reference by id. This table is the *only* persistent state the
    acknowledge-with-a-note action needs: who (``teacher_id``) acknowledged
    which signal (``student_id``, ``reason``) against what evidence
    (``evidence_fingerprint``), with an optional note.

    **``evidence_fingerprint`` is the whole mechanism that keeps an
    acknowledgement honest.** It is not a bookkeeping nicety — a stored ack
    with no fingerprint would silently swallow a student's *next* decline too
    (permanent-mute failure mode D3.5 rejects). A flag reads as acknowledged
    only when a row exists here **and** its fingerprint equals
    :func:`~lemely.core.at_risk.flag_fingerprint` of the flag currently
    firing; new evidence (a further decline, a fresh submission ending an
    inactivity streak) changes the fingerprint and the flag re-surfaces
    unacknowledged, exactly like a flag that was never acknowledged at all.

    **Unique on ``(teacher_id, student_id, reason)``, not a fourth column.**
    Per-teacher scoping is deliberate (D3.5): teacher A acknowledging a
    student does not blind teacher B, who carries their own responsibility
    for the same student in a different class. An upsert against this key
    (rather than always inserting) means re-acknowledging the *same*
    evidence just refreshes ``note``/``updated_at`` rather than
    accumulating rows — see :mod:`lemely.db.at_risk_repo`.

    **``reason`` reuses the core** :class:`~lemely.core.at_risk.AtRiskReason`
    **enum directly, not a private db-layer copy.** Every other native-enum
    column in this package (``ReviewReason``, ``NotificationType``, ...) is
    declared in :mod:`lemely.db.models.enums`, which might suggest a mirrored
    ``AtRiskReason`` belongs there too. It deliberately does not: the import
    would run the wrong direction (``lemely.db.models.enums`` importing a
    *rules-engine* concept out of ``lemely.core.at_risk``, rather than the db
    layer depending on core, which is how every other core/db coupling in
    this codebase already runs — see ``lemely.db.history_repo``,
    ``lemely.db.review_repo``, both of which import Pydantic models straight
    out of ``lemely.core``). A second, hand-copied ``AtRiskReason`` in
    ``enums.py`` would be exactly the drift D2.2's "single-sourced constant"
    discipline exists to prevent: the day ``lemely.core.at_risk`` gains a
    fourth rule, this table would silently keep accepting only three reason
    values until someone remembered to update a second definition by hand.
    ``tests/test_at_risk_repo.py`` pins the two representations in sync
    (every :class:`AtRiskReason` member round-trips through the Postgres
    enum) so this can never quietly drift regardless.

    This import is **not** a layering violation: ``import-linter``'s layered
    contract (``pyproject.toml``) governs only ``lemely.app`` / ``lemely.io``
    / ``lemely.core`` (``lemely.db`` is a separate top-level package the
    contract does not enumerate), and ``lemely.db`` already imports
    Pydantic/enum types out of ``lemely.core`` throughout
    (``history_repo.py``, ``review_repo.py``, ``attempt_repo.py``) — this is
    the same, already-established direction, not a new one.
    """

    __tablename__ = "at_risk_acknowledgements"
    __table_args__ = (
        sa.UniqueConstraint(
            "teacher_id",
            "student_id",
            "reason",
            name="uq_at_risk_acknowledgements_teacher_id_student_id_reason",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    teacher_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    student_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    reason: Mapped[AtRiskReason] = mapped_column(
        # `values_callable` is load-bearing, not decoration (P3.7 chunk d
        # defect found by a real E2E run, not by `pytest`). Every *other*
        # native-enum column in this package (`ReviewReason`,
        # `NotificationType`, `Role`, ...) is deliberately declared with
        # lowercase member names equal to their values
        # (`low_confidence = "low_confidence"`) specifically so
        # SQLAlchemy's default enum binding — which converts a Python enum
        # instance to its DB value using `.name`, not `.value`, unless told
        # otherwise — happens to produce the right string anyway.
        # `AtRiskReason` (`lemely/core/at_risk.py`) is the one enum reused
        # directly from `lemely.core` rather than mirrored in this module's
        # own lowercase-name convention, and it uses ordinary
        # SCREAMING_SNAKE_CASE members (`DECLINING_TREND = "declining_trend"`)
        # — so without `values_callable`, every acknowledge/unacknowledge
        # query binds `"DECLINING_TREND"`, which the migration's real
        # Postgres enum (`0006_at_risk_acknowledgements`, literal lowercase
        # labels) rejects with `DataError: invalid input value for enum
        # atriskreason`. `tests/test_at_risk_repo.py` never caught this
        # because its Postgres schema comes from `Base.metadata.create_all()`
        # (see that test module), which derives the enum's DDL labels from
        # this same class using the same (buggy) default — self-consistently
        # wrong, so every unit test passed while every real,
        # Alembic-migrated stack 500'd on every acknowledge call. This does
        # not need a migration: the real DB enum type already holds the
        # correct lowercase labels (migration 0006); only the Python-side
        # bind/read conversion was wrong.
        sa.Enum(
            AtRiskReason,
            name="atriskreason",
            values_callable=lambda enum_cls: [e.value for e in enum_cls],
        ),
        nullable=False,
    )
    # The evidence identity this ack covers — see class docstring. Always the
    # output of flag_fingerprint(); never hand-constructed by a caller.
    evidence_fingerprint: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # Teacher-facing only, never surfaced on any student/parent route (D3.5) —
    # unlike QuestionResult.teacher_note (P3.4/T-08), which is explicitly a
    # note *to* the student.
    note: Mapped[str | None] = mapped_column(sa.Text, nullable=True)


class NotificationPreference(TimestampMixin, Base):
    """Per-user notification toggle + quiet-hours settings (G-12, P3.6 chunk B).

    One row per user, keyed directly on ``user_id`` — no synthetic ``id``,
    unlike :class:`~lemely.db.models.engagement.Streak` (also one-row-per-user)
    which carries both; a preferences row has no reason to be addressed by
    anything other than the user it belongs to.

    **One explicit ``NOT NULL BOOLEAN DEFAULT true`` column per**
    :class:`NotificationType` **member**, not a JSONB blob and not a
    row-per-type table: this keeps every toggle typed, and the day a sixth
    notification type is added, the migration that adds its column is where
    someone has to make an explicit, reviewed decision about its default —
    a JSONB key would just silently default to "off" (missing key) with no
    migration at all. ``tests/test_db_schema.py``'s
    ``test_notification_type_enum_matches_preference_columns`` pins the two
    vocabularies together (P3.5 chunk A's three-way-pin pattern) so they can
    never drift apart.

    **Absent row reads as all-defaults and is never auto-created on read** —
    see :meth:`~lemely.db.notification_prefs_repo.NotificationPreferencesService.get`,
    which returns the defaults value directly rather than materialising a
    row; a GET must not have a write side effect.

    ``quiet_hours_start``/``quiet_hours_end`` are both nullable :class:`sa.Time`
    (time-of-day, no date/timezone component); both null means "no quiet
    hours configured". :class:`~lemely.db.notification_prefs_repo.NotificationPreferencesService`
    enforces "both or neither" — a window with only one bound set is not a
    representable state.

    **This table stores a preference, it does not deliver anything.** No
    query anywhere reads this table to decide whether to actually send/queue
    a notification, including against the quiet-hours window — that
    interpretation belongs to P5, which owns notification delivery end to
    end. G-12 also lists a "weekly summary" toggle; it has no corresponding
    :class:`NotificationType` member and nothing in this codebase emits that
    notification, so it is deliberately NOT a column here — inventing one
    would be a toggle with no backing preference to toggle. Deferred to P5.
    """

    __tablename__ = "notification_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    grade_ready: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    announcement: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    streak_warning: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    study_plan_reminder: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    at_risk_alert: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    review_withdrawn: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    # The eight tutoring types (migration 0044_tutoring_enums_ext, SPEC §a.1).
    # Which roles see and set each toggle is decided in lemely.web.routers.me.
    booking_request: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    booking_update: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    booking_note: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    tutor_access: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    tutor_review: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    tutor_listing: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    parent_link: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    tutoring_report: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.true()
    )
    # Payment notices (migration 0055, Paymob billing). Not user-switchable: no /api/me toggle
    # and no NotificationPreferencesService.set keyword write it.
    billing: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.true())
    quiet_hours_start: Mapped[time | None] = mapped_column(sa.Time(), nullable=True)
    quiet_hours_end: Mapped[time | None] = mapped_column(sa.Time(), nullable=True)


__all__ = [
    "Announcement",
    "AtRiskAcknowledgement",
    "Notification",
    "NotificationPreference",
    "PushSubscription",
    "ReviewQueueItem",
]
