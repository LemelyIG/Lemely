"""ORM model registry.

Every model module must be imported for :attr:`lemely.db.Base.metadata` to be
complete (Alembic autogenerate and ``create_all`` only see imported models).
:func:`import_all_models` is the single place that imports them all; Alembic's
``env.py`` and the test harness call it so no model is ever silently missed.
"""

from __future__ import annotations

# Re-export model classes for convenient ``from lemely.db.models import User`` usage.
# These imports must come before import_all_models so they are always available
# regardless of whether the caller has already triggered the lazy imports.
from lemely.db.models.academic import ExamDate, MarkScheme, Paper, Subject
from lemely.db.models.admin_audit import AdminAuditLog
from lemely.db.models.attempts import Attempt, QuestionResult, Upload, WeaknessRecord
from lemely.db.models.auth_cooldowns import AuthCooldown
from lemely.db.models.auth_tokens import AuthToken
from lemely.db.models.billing import PlanTier, Subscription, SubscriptionPeriod
from lemely.db.models.catalogue import SubjectTopic, SyllabusPaper
from lemely.db.models.deletion import ClassPaperExclusion
from lemely.db.models.engagement import Streak, XpEvent
from lemely.db.models.enums import (
    SESSION_MONTH_LABELS,
    AttemptOrigin,
    AuthTokenPurpose,
    BoundarySource,
    ConfidenceBand,
    DifficultySource,
    ExamBoard,
    FriendshipStatus,
    InviteRole,
    MarkerSource,
    MembershipRole,
    NotificationType,
    PaperTier,
    PlanInterval,
    QualificationLevel,
    QuestionDifficulty,
    QuestionSource,
    QuizQuestionStatus,
    QuizStatus,
    QuizSubmissionStatus,
    ReviewReason,
    ReviewStatus,
    Role,
    SeatStatus,
    SessionMonth,
    SubscriptionStatus,
    TimestampMixin,
    UploadStatus,
    XpSource,
)
from lemely.db.models.flashcards import (
    CardSource,
    DeckOrigin,
    Flashcard,
    FlashcardDeck,
    FlashcardReview,
)
from lemely.db.models.flashcards import ReviewGrade as FlashcardReviewGrade
from lemely.db.models.invites import Invite
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.missing_pages import (
    FeatureSwitch,
    MarkingGeneration,
    ResultPublication,
    UploadSchemeVersion,
)
from lemely.db.models.ops import (
    Announcement,
    AnnouncementRead,
    AtRiskAcknowledgement,
    ConsoleQuestionOverride,
    Notification,
    NotificationPreference,
    PushSubscription,
    ReviewQueueItem,
)
from lemely.db.models.orgs import ClassEnrollment, School, SchoolClass, SchoolMembership, Seat
from lemely.db.models.parent_prefs import ParentInstantEmailPref, ParentWeeklyEmailPref
from lemely.db.models.practice_runs import PracticeCheckStatus, PracticeQuestionState
from lemely.db.models.profiles import (
    StudentConfidenceRating,
    StudentEnrolmentPaper,
    StudentProfile,
    StudentSubjectEnrolment,
)
from lemely.db.models.quizzes import (
    QuestionBank,
    Quiz,
    QuizAnswer,
    QuizAssignment,
    QuizQuestion,
    QuizSubmission,
)
from lemely.db.models.reference_admin import (
    CorpusFile,
    CorpusUpload,
    ReferenceChangeRow,
    ReferenceChangeset,
    ReferenceDraft,
    ReferenceVersion,
)
from lemely.db.models.reference_automation import (
    AdminAlert,
    AdminAlertEmail,
    AnomalyScanFingerprint,
    AutomationJob,
    AutomationRun,
    AutomationRunStep,
    CorpusObjectCheck,
    ReferenceAnomalyAck,
    SourceLinkCheck,
)
from lemely.db.models.reference_release import ReleaseChunk, ReleaseFile, ReleaseTransfer
from lemely.db.models.study_plan import StudyPlan as StudyPlanTable
from lemely.db.models.study_plan import StudyPlanActivityType
from lemely.db.models.study_plan import StudyPlanSession as StudyPlanSessionTable
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.models.team import TeacherMember
from lemely.db.models.thresholds import ComponentThreshold, OptionThreshold
from lemely.db.models.users import Device, Friendship, ParentChildLink, User


def import_all_models() -> None:
    """Import every ORM model module so ``Base.metadata`` is fully populated.

    New model modules are added here as the schema grows. Imports are performed
    lazily inside the function to avoid import-time cycles; the module-level
    re-exports above already trigger the imports when this package is loaded
    directly, but Alembic's env.py calls this function explicitly.
    """
    from lemely.db.models import (  # noqa: F401
        academic,
        admin_audit,
        attempts,
        auth_cooldowns,
        auth_tokens,
        billing,
        billing_ops,
        catalogue,
        challenges,
        deletion,
        engagement,
        flashcards,
        invites,
        marking,
        missing_pages,
        ops,
        orgs,
        otp_challenges,
        parent_prefs,
        practice_runs,
        profiles,
        quizzes,
        reference_admin,
        reference_automation,
        reference_release,
        study_plan,
        teacher_papers,
        teacher_upload_batches,
        team,
        thresholds,
        tutoring,
        usage,
        users,
        waitlist,
    )


# Deliberately *not* in the alphabetised re-export block above, and imported
# here rather than there. `lemely.auth` eagerly imports `lemely.db.models`
# (``lemely/auth/__init__.py`` -> ``lemely.auth.mirror`` ->
# ``from lemely.db.models import User``), and ``otp_challenges`` needs
# ``lemely.auth.otp.OtpChannel``. Importing it anywhere in that block — before
# this module has finished binding every name in it, ``User`` included — would
# recreate exactly that cycle: ``lemely.db.models`` (mid-init) -> otp_challenges
# -> lemely.auth -> lemely.auth.mirror -> ``lemely.db.models`` (for ``User``,
# not yet bound) -> ImportError. Placed after this module's own top-level
# imports are done, `User` already exists by the time this runs. A ruff/isort
# autofix would otherwise happily sort this back up into that block (verified:
# it does), which is why it lives here instead, past the point isort will move
# imports to.
from lemely.db.models.otp_challenges import OtpChallenge  # noqa: E402

__all__ = [
    "SESSION_MONTH_LABELS",
    # Models
    "AdminAlert",
    "AdminAlertEmail",
    "AdminAuditLog",
    "Announcement",
    "AnnouncementRead",
    "AnomalyScanFingerprint",
    "AtRiskAcknowledgement",
    "Attempt",
    # Enums and mixins
    "AttemptOrigin",
    "AuthCooldown",
    "AuthToken",
    "AuthTokenPurpose",
    "AutomationJob",
    "AutomationRun",
    "AutomationRunStep",
    "BoundarySource",
    "CardSource",
    "ClassEnrollment",
    "ClassPaperExclusion",
    "ComponentThreshold",
    "ConfidenceBand",
    "ConsoleQuestionOverride",
    "CorpusFile",
    "CorpusObjectCheck",
    "CorpusUpload",
    "DeckOrigin",
    "Device",
    "DifficultySource",
    "ExamBoard",
    "ExamDate",
    "FeatureSwitch",
    "Flashcard",
    "FlashcardDeck",
    "FlashcardReview",
    "FlashcardReviewGrade",
    "Friendship",
    "FriendshipStatus",
    "Invite",
    "InviteRole",
    "MarkScheme",
    "MarkerSource",
    "MarkingGeneration",
    "MarkingProgress",
    "MembershipRole",
    "Notification",
    "NotificationPreference",
    "NotificationType",
    "OptionThreshold",
    "OtpChallenge",
    "Paper",
    "PaperTier",
    "ParentChildLink",
    "ParentInstantEmailPref",
    "ParentWeeklyEmailPref",
    "PlanInterval",
    "PlanTier",
    "PracticeCheckStatus",
    "PracticeQuestionState",
    "PushSubscription",
    "QualificationLevel",
    "QuestionBank",
    "QuestionDifficulty",
    "QuestionResult",
    "QuestionSource",
    "Quiz",
    "QuizAnswer",
    "QuizAssignment",
    "QuizQuestion",
    "QuizQuestionStatus",
    "QuizStatus",
    "QuizSubmission",
    "QuizSubmissionStatus",
    "ReferenceAnomalyAck",
    "ReferenceChangeRow",
    "ReferenceChangeset",
    "ReferenceDraft",
    "ReferenceVersion",
    "ReleaseChunk",
    "ReleaseFile",
    "ReleaseTransfer",
    "ResultPublication",
    "ReviewQueueItem",
    "ReviewReason",
    "ReviewStatus",
    "Role",
    "School",
    "SchoolClass",
    "SchoolMembership",
    "Seat",
    "SeatStatus",
    "SessionMonth",
    "SourceLinkCheck",
    "Streak",
    "StudentConfidenceRating",
    "StudentEnrolmentPaper",
    "StudentProfile",
    "StudentSubjectEnrolment",
    "StudyPlanActivityType",
    "StudyPlanSessionTable",
    "StudyPlanTable",
    "Subject",
    "SubjectTopic",
    "Subscription",
    "SubscriptionPeriod",
    "SubscriptionStatus",
    "SyllabusPaper",
    "TeacherMember",
    "TeacherPaper",
    "TeacherUploadBatch",
    "TimestampMixin",
    "Upload",
    "UploadSchemeVersion",
    "UploadStatus",
    "User",
    "WeaknessRecord",
    "XpEvent",
    "XpSource",
    # Registry function
    "import_all_models",
]
