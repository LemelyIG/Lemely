"""Database enumeration types and shared ORM mixins.

All Python :class:`enum.Enum` subclasses defined here are mapped to Postgres
``ENUM`` types by SQLAlchemy.  The :class:`TimestampMixin` attaches
``created_at`` / ``updated_at`` columns to every model that inherits it.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

if TYPE_CHECKING:
    from lemely.core.exam_codes import SessionMonthLabel

# ---------------------------------------------------------------------------
# Enum definitions
# ---------------------------------------------------------------------------


class Role(enum.Enum):
    """User role within the platform."""

    student = "student"
    parent = "parent"
    teacher = "teacher"
    school_admin = "school_admin"
    platform_admin = "platform_admin"


class QualificationLevel(enum.Enum):
    """Qualification track a student is studying towards (P4.3 S-02, D4.5).

    Free-text ``grade_level`` (e.g. "Year 11") captures the school-year
    dimension; this captures the *qualification* dimension separately, since
    the same year group can sit different qualifications (an IGCSE resit
    alongside AS-level subjects, for instance).
    """

    igcse = "igcse"
    o_level = "o_level"
    as_level = "as_level"
    a_level = "a_level"


class PaperTier(enum.Enum):
    """Which tier of a tiered syllabus a paper belongs to.

    IGCSE splits some subjects into Core and Extended. The distinction is
    load-bearing rather than cosmetic: Cambridge publishes different grade
    thresholds for each, and a Core candidate cannot be awarded above C. A
    subject with no tiering (0606 Additional Mathematics) leaves the column
    NULL rather than inventing a tier for it.
    """

    core = "core"
    extended = "extended"


class SessionMonth(enum.Enum):
    """Exam session month codes.

    ``SESSION_MONTH_LABELS`` maps every member to its display string.

    ``january`` (migration ``0081_pearson_january_session``) exists for Pearson
    Edexcel's January series: 4MA1 sat it up to January 2023, inside the 2019
    window. CAIE never sits January, so a Cambridge subject never offers it:
    :func:`session_month_choices` adds it for the Edexcel board only. Pearson's June
    series is stored as ``may_june`` and its November series as ``oct_nov``.
    """

    may_june = "may_june"
    oct_nov = "oct_nov"
    feb_mar = "feb_mar"
    specimen = "specimen"
    january = "january"


#: Display labels for :class:`SessionMonth` members. Typed onto the exact
#: :data:`~lemely.core.exam_codes.SessionMonthLabel` ``Literal`` that
#: ``lemely.core.schemas.ExamMetadata.session_month`` declares, rather than the
#: wider ``str`` this dict used to carry -- a ``dict[SessionMonth, str]`` let
#: ``history_repo.py``/``review_repo.py`` feed a value with no static guarantee
#: of membership into that ``Literal`` field, which mypy's pydantic plugin does
#: not check on construction. Typing the lookup table itself closes every call
#: site at once. The four CAIE entries keep their order; ``january`` follows them.
SESSION_MONTH_LABELS: dict[SessionMonth, SessionMonthLabel] = {
    SessionMonth.may_june: "May/June",
    SessionMonth.oct_nov: "Oct/Nov",
    SessionMonth.feb_mar: "Feb/Mar",
    SessionMonth.specimen: "Specimen",
    SessionMonth.january: "January",
}


class ExamBoard(enum.Enum):
    """Exam board identifier.

    Only ``caie`` is used in Phase 1; the others are present for additive
    readiness in later phases.
    """

    caie = "caie"
    edexcel = "edexcel"
    oxford_aqa = "oxford_aqa"


_CAMBRIDGE_SESSION_CHOICES: tuple[SessionMonth, ...] = (
    SessionMonth.may_june,
    SessionMonth.oct_nov,
    SessionMonth.feb_mar,
    SessionMonth.specimen,
)


def session_month_choices(board: ExamBoard) -> tuple[SessionMonth, ...]:
    """The session months a student can pick for a subject of ``board``.

    Cambridge: May/June, Oct/Nov, Feb/Mar and Specimen, in that order. Pearson Edexcel adds
    January after them, because its January series (to January 2023) holds papers a student
    can sit at home or has to correct by hand. Any other board gets Cambridge's four.
    """
    if board is ExamBoard.edexcel:
        return (*_CAMBRIDGE_SESSION_CHOICES, SessionMonth.january)
    return _CAMBRIDGE_SESSION_CHOICES


#: What a subject with no board of its own gets, and the global session list: Cambridge's four.
SESSION_MONTH_CHOICES: tuple[SessionMonth, ...] = session_month_choices(ExamBoard.caie)


class ConfidenceBand(enum.Enum):
    """AI marking confidence band."""

    high = "high"
    medium = "medium"
    low = "low"


class MarkerSource(enum.Enum):
    """Which engine produced a question mark.

    ``dropped`` (US-038, migration ``0038_marker_source_dropped``): the model
    DID return an answer for this question, but extraction discarded it as
    malformed (unrecoverable ``question_id``/``answer`` shape) -- see
    ``lemely.core.schemas.CorrectedQuestion.marker_source``. Distinct from
    ``missing``, which covers "nothing was ever attempted". Before this
    migration the native Postgres enum had no fourth member, so
    ``AttemptRepository`` mapped ``"dropped"`` onto ``missing`` on write and
    the two review-detail readers (``review_repo.py``) disagreed on what a
    teacher saw for the identical situation -- this member removes that
    mapping and the disagreement it caused.

    ``blank`` (task #36, migration ``0040_marker_source_blank``): the student
    left the question empty and no marking call was made -- US-039's unflagged
    zero. It reused ``missing`` until this member existed, carrying the
    distinction in ``review_reason`` prose instead.

    ``missing``, ``dropped`` and ``blank`` all mean "no marker formed an
    opinion". ``lemely.core.schemas.UNSCORED_MARKER_SOURCES`` is the one place
    that set is written down, and ``lemely.core.schemas.marker_scored`` the one
    way to ask.
    """

    deterministic = "deterministic"
    ai = "ai"
    missing = "missing"
    dropped = "dropped"
    blank = "blank"


class BoundarySource(enum.Enum):
    """Origin of the grade boundary used for a prediction."""

    exact = "exact"
    subject_default = "subject_default"
    global_default = "global_default"


class PlanInterval(enum.Enum):
    """Billing plan recurrence interval."""

    monthly = "monthly"
    yearly = "yearly"


class SubscriptionStatus(enum.Enum):
    """Lifecycle state of a user subscription.

    Activation is manual (platform-admin toggle); payment is out of scope for
    Phase 1.

    ``rejected`` and ``cancelled`` are deliberately distinct (migration
    ``0019``): a rejection is the platform declining a request, a cancellation is
    the subscriber ending one. They are different events with different parties
    responsible, and X-02's queue is the one place that difference is read.

    ``pending_first_payment`` and ``past_due`` belong to the Paymob paid path
    (billing spec §4.3). ``inactive`` and ``rejected`` remain the manual
    activation path's states.
    """

    inactive = "inactive"
    active = "active"
    cancelled = "cancelled"
    expired = "expired"
    rejected = "rejected"
    #: Paid path (billing spec §4.3, migration 0053): checkout created, first
    #: payment not yet verified.
    pending_first_payment = "pending_first_payment"
    #: Paid path: a renewal failed and the grace (``billing_settings.grace_days``) is running.
    past_due = "past_due"


class SeatStatus(enum.Enum):
    """State of a school seat."""

    available = "available"
    assigned = "assigned"
    revoked = "revoked"


class MembershipRole(enum.Enum):
    """Role of a staff member within a school."""

    teacher = "teacher"
    school_admin = "school_admin"


class UploadStatus(enum.Enum):
    """Processing state of a student upload."""

    pending = "pending"
    processing = "processing"
    complete = "complete"
    failed = "failed"


class ReviewStatus(enum.Enum):
    """State of a review-queue item."""

    open = "open"
    resolved = "resolved"
    dismissed = "dismissed"
    withdrawn = "withdrawn"
    """The subject of the review went away — the student deleted the paper.

    Distinct from ``dismissed``, which is a teacher's judgement and stamps
    ``resolved_by``. Recording a student's deletion as ``dismissed`` would lie
    in the audit column and make every dismissed-by-teacher metric count
    deletions (design 2026-09-22 §6).
    """


class ReviewReason(enum.Enum):
    """Why a question result was flagged for teacher review.

    F4 removed the AI-generated-answer detector's review reason (migration
    ``0037``): the detector it named had no measured false-positive rate and
    JCQ guidance is that such a detector must never be sole evidence.
    Existing rows carrying that reason were rewritten to ``manual`` (one-way;
    see the migration's docstring). ``random_audit`` (N2) is a new member
    added in the same migration, so the two changes share one Alembic head
    instead of racing for it.

    ``student_evidence_unjudged`` arrives from the student self-review spec
    (``0037_question_result_pts``, which reaches this member with
    ``ALTER TYPE ... ADD VALUE IF NOT EXISTS``). Because that revision and
    ``0037_remove_ai_detection`` are Alembic *siblings* off
    ``0036_upload_idempotency_key``, whichever order the merge head resolves
    them in must leave the same member set — so ``0037_remove_ai_detection``'s
    enum REBUILD names this member in both its member lists rather than
    relying on develop's revision having already run. Dropping it is not a
    cosmetic loss: ``lemely.db.self_review_repo`` writes it into
    ``review_queue.reason``.
    """

    low_confidence = "low_confidence"
    plagiarism_flag = "plagiarism_flag"
    manual = "manual"
    random_audit = "random_audit"
    student_evidence_unjudged = "student_evidence_unjudged"
    student_challenge = "student_challenge"
    """A student challenged this mark from the result screen (lane L7, migration ``0055``).

    The student's reason lives on :class:`lemely.db.models.challenges.MarkChallenge`,
    whose ``review_queue_id`` points at this row.
    """


class NotificationType(enum.Enum):
    """Category of a user notification.

    The last eight members are the tutoring marketplace's (migration
    ``0044_tutoring_enums_ext``, SPEC ``docs/tutoring/SPEC.md`` §a.1). Each has a
    same-named ``notification_preferences`` column, pinned by
    ``tests/test_db_schema.py``'s enum/column vocabulary test. ``billing`` is the
    payment notices' type (migration ``0055``); it has a preference column but no user
    toggle.
    """

    grade_ready = "grade_ready"
    announcement = "announcement"
    streak_warning = "streak_warning"
    study_plan_reminder = "study_plan_reminder"
    at_risk_alert = "at_risk_alert"
    review_withdrawn = "review_withdrawn"
    booking_request = "booking_request"
    booking_update = "booking_update"
    booking_note = "booking_note"
    tutor_access = "tutor_access"
    tutor_review = "tutor_review"
    tutor_listing = "tutor_listing"
    parent_link = "parent_link"
    tutoring_report = "tutoring_report"
    billing = "billing"


class XpSource(enum.Enum):
    """Event type that generated an XP award."""

    paper_corrected = "paper_corrected"
    quiz_completed = "quiz_completed"
    flashcard_reviewed = "flashcard_reviewed"
    study_session_completed = "study_session_completed"


class FriendshipStatus(enum.Enum):
    """Lifecycle state of a :class:`~lemely.db.models.users.Friendship` row (P5.4, D5.1).

    Exactly two values — there is no ``declined``/``blocked`` state. A
    decline, a cancel and an unfriend are all the same database act (deleting
    the row, see ``lemely.db.friend_repo.FriendService.remove``), so there is
    no terminal-but-not-accepted state for this enum to represent; a removed
    friendship simply stops existing and the pair can be re-requested later.
    """

    pending = "pending"
    accepted = "accepted"


class QuizKind(enum.Enum):
    """What a ``quizzes`` row *is*, and therefore which owner column it uses (D4.6 §1).

    ``teacher`` is the P3.5 quiz a teacher builds and assigns to a class; the
    other three are platform-assembled and owned by the student they were
    assembled for. ``ck_quizzes_kind_owner`` ties the two together in the
    database: ``kind = 'teacher'`` exactly when ``teacher_id`` is set.

    **This is a label, not a tenancy filter** (D4.6 §3). Every query scopes on
    an owner/target predicate — ``teacher_id = :caller``, ``class_id IN
    (:enrolled)``, ``student_id = :caller``. ``kind`` may only *narrow* a
    query that is already owner-scoped, and only as a positive allowlist
    (``kind IN (...)``): ``kind != 'teacher'`` fails open the day a fifth kind
    is added.
    """

    teacher = "teacher"
    placement = "placement"
    practice = "practice"
    study_plan = "study_plan"


class QuizStatus(enum.Enum):
    """Lifecycle state of a teacher-built quiz (P3.5, ``docs/quiz-model.md`` §1.1).

    ``draft -> assigned -> closed -> archived``, plus ``draft -> archived``
    (an abandoned draft). No transition ever goes backwards: an assigned quiz
    whose questions a teacher wants to change is duplicated into a new draft
    rather than edited in place, so a live quiz never changes under students
    mid-attempt (§1.4).
    """

    draft = "draft"
    assigned = "assigned"
    closed = "closed"
    archived = "archived"


class QuizQuestionStatus(enum.Enum):
    """Whether a materialized :class:`quiz_questions` row is live or curated out."""

    included = "included"
    removed = "removed"  # curated out in step 5; row is kept (§1.5)


class QuizSubmissionStatus(enum.Enum):
    """Lifecycle state of a student's attempt at an assigned quiz."""

    not_started = "not_started"
    in_progress = "in_progress"
    submitted = "submitted"
    marked = "marked"


class QuestionSource(enum.Enum):
    """Provenance of a :class:`question_bank` row."""

    past_paper = "past_paper"
    generated = "generated"
    teacher_upload = "teacher_upload"


class QuestionDifficulty(enum.Enum):
    """Difficulty band of a question.

    Deliberately identical to :data:`lemely.core.difficulty.Band` and to
    ``GeneratedQuestion.difficulty``'s ``Literal`` — one vocabulary, pinned by
    ``tests/test_db_schema.py``'s vocabulary-agreement test so the three can
    never drift apart. A generated question's band is stored verbatim, never
    re-derived (``docs/quiz-model.md`` §1.1).
    """

    foundation = "foundation"
    standard = "standard"
    challenge = "challenge"


class DifficultySource(enum.Enum):
    """How a :class:`question_bank` row's ``difficulty`` was determined."""

    declared_by_generator = "declared_by_generator"
    inferred_from_marks = "inferred_from_marks"
    teacher_set = "teacher_set"


class AttemptOrigin(enum.Enum):
    """What kind of assessment produced an :class:`Attempt` row.

    Quiz marks are written as ``Attempt`` rows but carry no grade boundaries
    (a ten-question quiz has no grade claim to make); this column is what
    lets grade-bearing consumers (``grade_distribution``, ``cohort_trend``,
    ``at_risk._check_below_target``, ...) exclude quiz attempts in exactly
    one place rather than re-deriving "is this grade-bearing" per consumer
    (``docs/quiz-model.md`` §1.2).
    """

    past_paper = "past_paper"
    quiz = "quiz"
    custom_paper = "custom_paper"  # T-11, marked through the same path


class AuthTokenPurpose(enum.StrEnum):
    """What a row in ``auth_tokens`` entitles its holder to do (D7.7).

    Two purposes, one table: the lifecycle is identical (mint, single-use,
    expire, revoke-all-on-password-change), so a second table would duplicate
    a repository rather than express a distinction. The purpose is part of the
    redemption predicate, never inferred — a verification token presented to
    the reset route must not be accepted, and matching on ``purpose`` in the
    lookup is what makes that structural rather than careful.
    """

    email_verification = "email_verification"
    password_reset = "password_reset"  # noqa: S105 - an enum member value, not a credential


class InviteRole(enum.StrEnum):
    """The role an invite code provisions (D7.3).

    Deliberately **not** :class:`Role`. An invite may only ever produce a
    student, a teacher, or a parent; reusing the five-member ``Role`` here
    would put ``platform_admin`` in the type system of a code an anonymous
    caller redeems, and the only thing standing between that and an
    escalation would be a validation nobody had written yet. A narrower type
    cannot express the mistake.

    ``assistant`` (paymob billing Phase 03, spec §4.4) is a teacher's single-use,
    expiring invite for another teacher account to become their assistant. Its target
    is ``invites.team_teacher_id``; it is redeemed only through
    ``POST /api/teacher/team/assistants/redeem``.
    """

    student = "student"
    teacher = "teacher"
    parent = "parent"
    assistant = "assistant"


class RevisionSource(enum.Enum):
    """What produced a :class:`QuestionResultRevision`.

    ``ai`` is written at correction time (the only writer today —
    ``AttemptRepository._persist``). ``teacher`` exists for a future writer:
    the current override path (``ReviewRepository.resolve``) records a
    teacher's correction on ``QuestionResult.teacher_awarded_marks`` directly
    and never writes a ``QuestionResultRevision``, so no revision with
    ``source=teacher`` is produced today. ``student_selfmark`` and ``remark``
    are likewise written by the student self-review spec; all three exist
    here so that spec needs no enum migration of its own (spec 2026-09-17 D5).
    """

    ai = "ai"
    teacher = "teacher"
    student_selfmark = "student_selfmark"
    remark = "remark"


class EvidenceVerdict(enum.Enum):
    """Outcome of judging a student's written claim on a mark point.

    Written by the student self-review spec; created here per D5.
    """

    accepted = "accepted"
    rejected = "rejected"
    not_required = "not_required"


# ---------------------------------------------------------------------------
# Tutoring marketplace (migration 0044_tutoring_enums_ext, SPEC §a.1)
#
# Sixteen native Postgres enum types, each named exactly as SPEC §a.1 prints it.
# Every member's name equals its value, so SQLAlchemy's default name binding is
# correct (``tests/test_db_schema.py``'s enum-binding test guards that). The
# pure core modules mirror ``BookingState``/``BookingParty`` as ``Literal``
# vocabularies; a later test pins the two sides equal (PLAN §1.4 #11).
# ---------------------------------------------------------------------------


class TutorListingState(enum.Enum):
    """Where a tutor profile is in the listing lifecycle (``tutorlistingstate``, SPEC §a.3)."""

    draft = "draft"
    pending_review = "pending_review"
    listed = "listed"
    rejected = "rejected"
    suspended = "suspended"
    closed = "closed"


class TutoringMode(enum.Enum):
    """How a tutor offers sessions, and how one booking takes place (``tutoringmode``)."""

    virtual = "virtual"
    in_person = "in_person"
    other = "other"


class BookingState(enum.Enum):
    """The stored state of a tutoring booking (``bookingstate``, SPEC §a.3).

    ``awaiting_outcome`` and the read-time ``expired`` of a stale request are
    derived, never stored: see ``lemely.db.tutoring_predicates``.
    """

    requested = "requested"
    accepted = "accepted"
    declined = "declined"
    cancelled = "cancelled"
    completed = "completed"
    no_show = "no_show"
    expired = "expired"


class BookingParty(enum.Enum):
    """Who acted on a booking, a note or a report (``bookingparty``)."""

    student = "student"
    parent = "parent"
    tutor = "tutor"
    platform_admin = "platform_admin"
    system = "system"


class ModerationState(enum.Enum):
    """Moderation of review and reply text (``moderationstate``).

    ``none`` means a review with stars and no text; a reply is never ``none``.
    """

    none = "none"
    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class TutorGrantScope(enum.Enum):
    """What a student's data grant to a tutor covers (``tutorgrantscope``, decision row 3b)."""

    all_subjects_derived = "all_subjects_derived"


class GrantRevokeReason(enum.Enum):
    """Why a data grant ended (``grantrevokereason``)."""

    student = "student"
    block = "block"
    tutor_suspended = "tutor_suspended"
    tutor_closed = "tutor_closed"


class TutorAccessAction(enum.Enum):
    """Which granted read a ``tutor_access_audit`` row records (``tutoraccessaction``)."""

    list = "list"
    detail = "detail"


class TutorApprovalDecision(enum.Enum):
    """A platform admin's decision on a tutor profile (``tutorapprovaldecision``)."""

    approved = "approved"
    rejected = "rejected"
    suspended = "suspended"
    reinstated = "reinstated"
    closed = "closed"


class ReportTargetType(enum.Enum):
    """What a tutoring report points at (``reporttargettype``)."""

    tutor_profile = "tutor_profile"
    review = "review"
    review_reply = "review_reply"
    booking = "booking"
    booking_note = "booking_note"


class ReportReason(enum.Enum):
    """Why a tutoring report was filed (``reportreason``)."""

    safety_concern = "safety_concern"
    inappropriate_content = "inappropriate_content"
    harassment = "harassment"
    spam = "spam"
    fake_profile = "fake_profile"
    disputed_outcome = "disputed_outcome"
    other = "other"


class ReportState(enum.Enum):
    """Lifecycle of a tutoring report (``reportstate``)."""

    open = "open"
    dismissed = "dismissed"
    actioned = "actioned"


class ReportResolution(enum.Enum):
    """What resolving a tutoring report did (``reportresolution``)."""

    dismissed = "dismissed"
    content_hidden = "content_hidden"
    tutor_suspended = "tutor_suspended"
    booking_cancelled = "booking_cancelled"
    booking_completed = "booking_completed"


class EmailOutboxStatus(enum.Enum):
    """Delivery state of one transactional email (``emailoutboxstatus``)."""

    pending = "pending"
    sent = "sent"
    failed = "failed"
    skipped = "skipped"


class ParentLinkEvent(enum.Enum):
    """A change to a parent-child link (``parentlinkevent``, SC-1)."""

    linked = "linked"
    unlinked = "unlinked"


class TutoringAdminAction(enum.Enum):
    """A platform-admin read logged in ``tutoring_admin_access`` (``tutoringadminaction``)."""

    report_thread_view = "report_thread_view"
    evidence_open = "evidence_open"


# ---------------------------------------------------------------------------
# Shared ORM mixins
# ---------------------------------------------------------------------------


class TimestampMixin:
    """Adds ``created_at`` / ``updated_at`` columns to an ORM model.

    Both columns carry ``timezone=True`` and are server-defaulted to
    ``now()``; ``updated_at`` is also updated automatically on every row
    modification via ``onupdate``.
    """

    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------

__all__ = [
    "SESSION_MONTH_CHOICES",
    "SESSION_MONTH_LABELS",
    "AttemptOrigin",
    "AuthTokenPurpose",
    "BookingParty",
    "BookingState",
    "BoundarySource",
    "ConfidenceBand",
    "DifficultySource",
    "EmailOutboxStatus",
    "EvidenceVerdict",
    "ExamBoard",
    "FriendshipStatus",
    "GrantRevokeReason",
    "InviteRole",
    "MarkerSource",
    "MembershipRole",
    "ModerationState",
    "NotificationType",
    "PaperTier",
    "ParentLinkEvent",
    "PlanInterval",
    "QualificationLevel",
    "QuestionDifficulty",
    "QuestionSource",
    "QuizKind",
    "QuizQuestionStatus",
    "QuizStatus",
    "QuizSubmissionStatus",
    "ReportReason",
    "ReportResolution",
    "ReportState",
    "ReportTargetType",
    "ReviewReason",
    "ReviewStatus",
    "RevisionSource",
    "Role",
    "SeatStatus",
    "SessionMonth",
    "SubscriptionStatus",
    "TimestampMixin",
    "TutorAccessAction",
    "TutorApprovalDecision",
    "TutorGrantScope",
    "TutorListingState",
    "TutoringAdminAction",
    "TutoringMode",
    "UploadStatus",
    "XpSource",
    "session_month_choices",
]
