"""Dependency singletons and JWT auth for the FastAPI backend.

Provides lazily-constructed, process-wide singletons for :class:`Settings`,
:class:`HistoryStore`, and :class:`GeminiClient`, plus the real bearer-token
authentication dependency (:func:`get_auth_context`). FastAPI ``Depends(...)``
wrappers make these injectable into routers and overridable in tests via
``app.dependency_overrides``.
"""

from __future__ import annotations

import hmac
import os
import random
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Annotated, Final

import structlog
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, SecurityScopes

from lemely.auth.email import EmailProvider, MockEmailProvider, ResendEmailProvider
from lemely.auth.gotrue import HttpGoTrueBackend
from lemely.auth.mirror import DbUserMirror, UserMirror
from lemely.auth.service import AuthService
from lemely.auth.sms import MockSmsProvider
from lemely.auth.tokens import TokenError, decode_elevated_token, decode_token
from lemely.core.access import is_allowed_email
from lemely.db.admin_repo import PlatformAdminService
from lemely.db.announcement_repo import AnnouncementService
from lemely.db.at_risk_repo import AtRiskAckService
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.auth_token_repo import AuthTokenService
from lemely.db.billing_observability_repo import JobRunRecorder
from lemely.db.catalogue_repo import CatalogueService
from lemely.db.child_topic_activity_repo import ChildTopicActivityReader
from lemely.db.class_exclusion_repo import ClassExclusionRepository
from lemely.db.class_repo import ClassService
from lemely.db.cooldown_repo import DbCooldownStore
from lemely.db.deletion_repo import PaperDeletionService, TeacherPaperDeletionService
from lemely.db.device_repo import DeviceRegistry
from lemely.db.exam_calendar_repo import ExamCalendarService
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.flashcard_repo import FlashcardService
from lemely.db.friend_repo import FriendService
from lemely.db.history_repo import DbHistoryStore
from lemely.db.invite_repo import InviteService
from lemely.db.leaderboard_repo import LeaderboardService
from lemely.db.missing_pages_lifecycle import LeasePolicy
from lemely.db.models.enums import Role
from lemely.db.notification_prefs_repo import NotificationPreferencesService
from lemely.db.notification_repo import NotificationService
from lemely.db.otp_repo import DbOtpStore
from lemely.db.paper_result_repo import PaperResultService
from lemely.db.parent_instant_email_repo import ParentInstantEmailService
from lemely.db.parent_repo import ParentLinkService
from lemely.db.parent_weekly_email_repo import ParentWeeklyEmailService
from lemely.db.placement_repo import PlacementService
from lemely.db.practice_repo import PracticeService
from lemely.db.practice_run_repo import PracticeRunService
from lemely.db.question_bank_repo import QuestionBankService
from lemely.db.quiz_marking_repo import QuizMarkingService
from lemely.db.quiz_repo import QuizService
from lemely.db.quiz_results_repo import QuizResultsService
from lemely.db.quiz_taking_repo import QuizTakingService
from lemely.db.review_repo import ReviewService
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
from lemely.db.school_admin_repo import SchoolAdminService
from lemely.db.school_provisioning_repo import SchoolProvisioningService
from lemely.db.seat_repo import SeatService
from lemely.db.self_review_repo import SelfReviewService
from lemely.db.session import get_sessionmaker
from lemely.db.student_profile_repo import StudentProfileService
from lemely.db.study_plan_repo import StudyPlanService
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.db.teacher_team_repo import TeacherTeamStore
from lemely.db.threshold_repo import ThresholdService
from lemely.db.upload_batch_repo import UploadBatchRepository
from lemely.db.upload_repo import StudentUploadRepository
from lemely.db.xp_repo import UserZoneReader, XpService
from lemely.io.evidence_judge import GeminiEvidenceJudge
from lemely.io.flashcard_generation import FlashcardGenerator
from lemely.io.gemini import GeminiClient
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.io.notify_email import build_transactional_provider
from lemely.io.storage import StorageBackend, build_corpus_store, default_corpus_store
from lemely.io.storage_gcs import GcsStorageBackend
from lemely.io.storage_local import LocalFileStorageBackend
from lemely.reference_admin.gate import reference_writable, release_writable
from lemely.runtime.config import Settings, llm_key_configured, load_settings
from lemely.runtime.errors import AuthError
from lemely.web.push import NotificationTransport, VapidPushTransport
from lemely.web.ratelimit import SlidingWindowLimiter
from lemely.web.scheduled_notifications import Sweeper
from lemely.web.tasks import CloudTasksEnqueuer, InlineEnqueuer, TaskEnqueuer
from lemely.web.turnstile import CloudflareTurnstile, TurnstileVerifier
from lemely.web.unsubscribe_token import unsubscribe_url_builder

if TYPE_CHECKING:
    from collections.abc import Callable

    from lemely.auth.cooldown import CooldownStoreProtocol
    from lemely.core.history import HistoryStoreProtocol
    from lemely.core.self_review import EvidenceJudge
    from lemely.core.team_permissions import TeamPermission
    from lemely.io.storage import CorpusStore

log = structlog.get_logger(__name__)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide :class:`Settings` singleton."""
    return load_settings()


@lru_cache(maxsize=1)
def get_history_store() -> HistoryStoreProtocol:
    """Return the process-wide Postgres-backed student-history store (D1.8/D1.9).

    The web/product surface persists history in the DB; the return type is the
    structural :class:`HistoryStoreProtocol` so tests can override this with an
    in-tmp JSON store double without touching Postgres.
    """
    return DbHistoryStore(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_catalogue_service() -> CatalogueService:
    """The syllabus catalogue reader, bound to the process sessionmaker."""
    return CatalogueService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_threshold_service() -> ThresholdService:
    """The grade-threshold reader, bound to the process sessionmaker.

    Derives `/api/reference`'s `targetGradeVocabularies` from the ingested
    `option_thresholds` rows (see `ThresholdService.target_vocabularies`).
    """
    return ThresholdService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_gemini_client() -> GeminiClient:
    """Return the process-wide :class:`GeminiClient` singleton.

    ``ledger=None`` (DS3): the web process enforces no USD ceiling and writes
    no ``gemini_spend.json`` — the shared Google Cloud billing budget is the
    only spend guard in production. The CLI/Gradio/eval path is untouched;
    it keeps the default file ledger.
    """
    return GeminiClient(get_settings(), ledger=None)


@lru_cache(maxsize=1)
def get_attempt_repo() -> AttemptRepository:
    """Return the process-wide :class:`AttemptRepository` singleton (P2.1).

    Persists the full self-mark :class:`AccuracyReport` (attempt + per-question
    results + weaknesses + review-queue rows). Tests override this with a repo
    bound to a throwaway Postgres database.
    """
    return AttemptRepository(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_student_upload_repo() -> StudentUploadRepository:
    """Return the process-wide :class:`StudentUploadRepository` singleton (P2.1).

    Owns the student :class:`Upload` rows that feed the self-mark flow. Tests
    override this with a repo bound to a throwaway Postgres database.
    """
    return StudentUploadRepository(get_sessionmaker(get_settings()))


def _teacher_stale_after(settings: Settings) -> timedelta:
    """How long a ``processing`` teacher paper may sit before a regrade reclaims it (spec §4.2).

    The one place the configured value becomes a duration: the ordinary claim
    (:func:`get_teacher_paper_repo`) and the missing-pages lease policy
    (:func:`get_lease_policy`) both read it, so the lease a feature run holds, the screen and an
    ordinary regrade cannot disagree about when a teacher run is lost.
    """
    return timedelta(seconds=settings.grading.stale_run_after_seconds)


@lru_cache(maxsize=1)
def get_teacher_paper_repo() -> TeacherPaperRepository:
    """Return the process-wide :class:`TeacherPaperRepository` singleton (spec §4.2)."""
    settings = get_settings()
    return TeacherPaperRepository(
        get_sessionmaker(settings), stale_after=_teacher_stale_after(settings)
    )


@lru_cache(maxsize=1)
def get_upload_batch_repo() -> UploadBatchRepository:
    """Return the process-wide :class:`UploadBatchRepository` singleton (cover linking)."""
    return UploadBatchRepository(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_lease_policy() -> LeasePolicy:
    """Return the process-wide missing-pages :class:`LeasePolicy` (claim and worker, v17 §4.1.1).

    The teacher main-lane clock is the configured ``grading.stale_run_after_seconds``; the lease
    length and the student clock keep their pinned values.
    """
    return LeasePolicy(teacher_main_stale_after=_teacher_stale_after(get_settings()))


@lru_cache(maxsize=1)
def get_scheme_corpus_repo() -> SchemeCorpusRepository:
    """Return the process-wide :class:`SchemeCorpusRepository` singleton (spec §4.3)."""
    return SchemeCorpusRepository(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_storage_backend() -> StorageBackend:
    """Return the process-wide :class:`StorageBackend` singleton.

    Selected on ``settings.storage.backend`` (DS7/DS12): ``gcs`` in staging and
    production, ``local`` everywhere else. There is no Supabase backend —
    DS7 removed it, and #220's ``provider = "supabase"`` path came off with it.
    Tests override this with the in-memory ``FakeStorageBackend``
    (``tests/storage_fakes.py``).

    Neither backend touches the network or resolves a credential in its
    constructor, so this getter stays safe to call on a machine with no
    Google Application Default Credentials — the failure, if any, surfaces at
    the first storage operation rather than at import or startup.
    """
    settings = get_settings()
    if settings.storage.backend == "gcs":
        return GcsStorageBackend(
            project=settings.storage.gcs_project,
            tutor_evidence_bucket=settings.storage.tutor_evidence_bucket,
            project_number=settings.storage.gcs_project_number,
        )
    return LocalFileStorageBackend(settings.paths.output_dir / "storage")


@lru_cache(maxsize=1)
def get_corpus_store() -> CorpusStore:
    """Return the process-wide :class:`CorpusStore` singleton; offline, like the backend above."""
    return build_corpus_store(get_settings())


@lru_cache(maxsize=1)
def get_device_registry() -> DeviceRegistry:
    """Return the process-wide device/session registry singleton (D1.11).

    Wraps the DB session factory; constructing it opens no connection (the engine
    is lazy), so injecting it into :func:`get_auth_context` keeps the hermetic
    auth-dependency suite offline — a DB read only happens for a token that
    actually carries a ``session_id`` claim.
    """
    return DeviceRegistry(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_auth_token_service() -> AuthTokenService:
    """Return the process-wide :class:`AuthTokenService` singleton (D7.7).

    Wraps the DB session factory only — a wall-clock default (the constructor's
    own ``datetime.now(UTC)``) is fine here because nothing in production needs
    to control time, only the token-repo's own expiry tests do (see that
    module's docstring). Every call site that mints a token
    (:class:`AuthService`) passes an explicit ``ttl_seconds`` per purpose, so
    this getter's constructor default is never actually read.
    """
    return AuthTokenService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_signup_and_reset_cooldown_store() -> CooldownStoreProtocol:
    """Return the process-wide per-email signup/password-reset cooldown (D7.12).

    Shared by ``POST /auth/signup`` and ``POST /auth/password-reset/request`` —
    see ``AuthSettings.signup_and_reset_cooldown_seconds`` for why one store
    serves both. Enforced in ``lemely.web.routers.auth``, not inside
    :class:`AuthService`: a cooldown is a router-level throttle on a caller's
    *request rate*, not a fact about an identity the service owns.

    Postgres-backed (spec §4.4) so the cooldown holds across Cloud Run
    instances, not just within one worker — the return type is the
    structural :class:`~lemely.auth.cooldown.CooldownStoreProtocol` so tests
    can override this with the in-memory
    :class:`~lemely.auth.cooldown.CooldownStore` without touching Postgres.
    """
    return DbCooldownStore(
        get_sessionmaker(get_settings()),
        clock=lambda: datetime.now(UTC),
        purpose="signup_and_reset",
        min_seconds=get_settings().auth.signup_and_reset_cooldown_seconds,
    )


@lru_cache(maxsize=1)
def get_resend_verification_cooldown_store() -> CooldownStoreProtocol:
    """Return the process-wide per-user verification-resend cooldown (D7.12).

    Backs ``POST /auth/verify-email/resend`` alone, keyed by the caller's own
    ``user_id`` (never an address) — see
    ``AuthSettings.resend_verification_cooldown_seconds``.

    Postgres-backed (spec §4.4), same reasoning as
    :func:`get_signup_and_reset_cooldown_store` — a distinct ``purpose`` so
    the two never contend over the same key (``test_purposes_do_not_interfere``).
    """
    return DbCooldownStore(
        get_sessionmaker(get_settings()),
        clock=lambda: datetime.now(UTC),
        purpose="resend_verification",
        min_seconds=get_settings().auth.resend_verification_cooldown_seconds,
    )


_REAUTH_COOLDOWN_SECONDS = 5


@lru_cache(maxsize=1)
def get_reauth_cooldown_store() -> CooldownStoreProtocol:
    """Return the process-wide per-user throttle on ``POST /auth/reauth`` password attempts.

    Keyed by the caller's ``user_id``. Postgres-backed under its own ``purpose``, for the same
    reason as :func:`get_signup_and_reset_cooldown_store`.
    """
    return DbCooldownStore(
        get_sessionmaker(get_settings()),
        clock=lambda: datetime.now(UTC),
        purpose="reauth",
        min_seconds=_REAUTH_COOLDOWN_SECONDS,
    )


@lru_cache(maxsize=1)
def get_auth_service() -> AuthService:
    """Return the process-wide :class:`AuthService` singleton.

    Wired with the real GoTrue HTTP backend, the DB-backed user mirror, the mock
    SMS provider, a Postgres-backed :class:`~lemely.db.otp_repo.DbOtpStore`
    (spec §4.4) using a wall-clock and the default RNG — so a code one Cloud
    Run instance issues can be verified by another — the device registry that
    enforces the 3-device limit (D1.11), the mock email provider (D7.6 —
    nothing in this deployment sends a real mail; see
    :mod:`lemely.auth.email`'s module docstring for the honesty rule that
    follows from wiring it unconditionally), and the Postgres-backed
    :class:`AuthTokenService` (D7.7) that mints and redeems verification/reset
    tokens. Tests override this dependency with a service built on the fake
    seams.
    """
    settings = get_settings()
    otp_store = DbOtpStore(
        get_sessionmaker(settings),
        clock=lambda: datetime.now(UTC),
        rng=random.SystemRandom(),
        ttl_seconds=settings.auth.otp_ttl_seconds,
        email_ttl_seconds=settings.auth.email_otp_ttl_seconds,
        max_attempts=settings.auth.otp_max_attempts,
        code_length=settings.auth.otp_length,
        min_resend_seconds=settings.auth.otp_min_resend_seconds,
    )
    return AuthService(
        gotrue=HttpGoTrueBackend(settings),
        mirror=DbUserMirror(settings),
        sms=MockSmsProvider(),
        otp_store=otp_store,
        settings=settings,
        device_registry=get_device_registry(),
        email=get_email_provider(),
        tokens=get_auth_token_service(),
    )


@lru_cache(maxsize=1)
def get_inline_enqueuer() -> InlineEnqueuer:
    """The process-wide thread-backed enqueuer, shared so its once-per-name memory is too."""
    return InlineEnqueuer()


@lru_cache(maxsize=1)
def get_task_enqueuer() -> TaskEnqueuer:
    """The process-wide background-task enqueuer (FastAPI dependency; override it in tests)."""
    settings = get_settings()
    if settings.tasks.backend == "cloud":
        return CloudTasksEnqueuer(settings.tasks)
    return get_inline_enqueuer()


def get_marking_enqueuer(
    settings: Annotated[Settings, Depends(get_settings)],
    enqueuer: Annotated[TaskEnqueuer, Depends(get_task_enqueuer)],
) -> TaskEnqueuer:
    """Where quiz marking runs: the worker queue only when ``tasks.marking_via_tasks`` is set.

    ``backend=cloud`` alone moves flashcards and the sweep, never marking, so marking can be
    cut back to a thread (today's behaviour) without turning the whole backend off. Any
    non-Cloud enqueuer (inline, a test fake) is used as given.
    """
    if isinstance(enqueuer, CloudTasksEnqueuer) and not settings.tasks.marking_via_tasks:
        return get_inline_enqueuer()
    return enqueuer


def get_student_marking_enqueuer(
    settings: Annotated[Settings, Depends(get_settings)],
    enqueuer: Annotated[TaskEnqueuer, Depends(get_task_enqueuer)],
) -> TaskEnqueuer:
    """Where student paper marking runs: the worker queue only with ``student_marking_via_tasks``.

    The student twin of :func:`get_marking_enqueuer`, on its own switch so student papers and
    quizzes can each be cut back alone. With the flag off a Cloud Tasks enqueuer is never
    handed out, so no student task can reach the queue. Any non-Cloud enqueuer (inline, a
    test fake) is used as given.
    """
    if isinstance(enqueuer, CloudTasksEnqueuer) and not settings.tasks.student_marking_via_tasks:
        return get_inline_enqueuer()
    return enqueuer


@lru_cache(maxsize=1)
def get_email_provider() -> EmailProvider:
    """Return the process-wide :class:`EmailProvider`, built once by :func:`_build_email_provider`.

    Shared by :func:`get_auth_service` and the anonymous contact route so both
    talk to one provider (and one HTTP client) rather than each building their own.
    """
    return _build_email_provider(get_settings())


def _build_email_provider(settings: Settings) -> EmailProvider:
    """Return the real email provider when one is configured, else the mock.

    The choice is made by the *presence of a credential*, never by an
    environment name — the same rule ``lemely.web.push`` applies to VAPID keys.
    A machine with no ``[email] api_key`` (every developer checkout, every CI
    run) gets :class:`~lemely.auth.email.MockEmailProvider`, which logs the link
    and reports ``delivers_out_of_band = False``, so the auth routes keep
    surfacing the dev link and signup still completes end to end offline.

    Configuring a key flips both halves of that at once: mail is really sent,
    and ``delivers_out_of_band = True`` stops the routes returning the live link
    through the API. That coupling is the point — the two must never disagree.
    """
    if settings.email.api_key is None:
        return MockEmailProvider()
    return ResendEmailProvider(settings.email)


class AuthServiceStudentCreator:
    """Real :class:`~lemely.db.seat_repo.StudentAccountCreator` over :class:`AuthService`.

    A seat invite admin-creates the student through the same GoTrue-backed signup
    path anonymous students use, pinned to :attr:`Role.student` (elevated roles are
    never mintable via a seat invite). Returns the mirrored ``public.users`` id so
    :class:`SeatService` can bind the seat to it.
    """

    def __init__(self, auth_service: AuthService) -> None:
        """Wrap an :class:`AuthService` used to create student identities."""
        self._auth = auth_service

    def create_student(
        self,
        email: str,
        password: str,
        display_name: str | None = None,
    ) -> uuid.UUID:
        """Create a student account and return its ``public.users`` id."""
        return self._auth.signup(email, password, Role.student, display_name=display_name).user_id


@lru_cache(maxsize=1)
def get_seat_service() -> SeatService:
    """Return the process-wide :class:`SeatService` singleton.

    Wired with the DB session factory and an :class:`AuthServiceStudentCreator`
    that provisions invited students through the real GoTrue signup path. Tests
    override this dependency with a service built on a fake account creator and a
    throwaway Postgres database.
    """
    return SeatService(
        get_sessionmaker(get_settings()),
        AuthServiceStudentCreator(get_auth_service()),
    )


@lru_cache(maxsize=1)
def get_platform_admin_service() -> PlatformAdminService:
    """Return the process-wide :class:`PlatformAdminService` singleton (P4.7).

    Session factory only — the platform console reads counted facts and decides
    activations, and needs no account-creation seam: it never creates identities
    (a ``platform_admin`` is provisioned out of band, not through a screen).
    """
    return PlatformAdminService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_boundary_store() -> GradeBoundaryStore:
    """Return the process-wide :class:`GradeBoundaryStore` singleton.

    Cached because construction queries every row of ``component_thresholds``,
    and X-03 reads only its two key counts. Other routers construct their own
    inline (``student.py``, ``parent.py``) because they resolve boundaries per
    request against per-request metadata; those call sites are deliberately
    left alone.
    """
    return GradeBoundaryStore()


class AuthServiceTeacherCreator:
    """Real :class:`~lemely.db.school_admin_repo.TeacherAccountCreator` over :class:`AuthService`.

    Sibling of :class:`AuthServiceStudentCreator`, pinned to :attr:`Role.teacher`.
    Two classes rather than one parameterised creator on purpose: the role each
    provisioning path may mint is the security property here, and a ``role``
    argument is a thing a future caller could pass ``platform_admin`` to.
    """

    def __init__(self, auth_service: AuthService) -> None:
        """Wrap an :class:`AuthService` used to create teacher identities."""
        self._auth = auth_service

    def create_teacher(
        self,
        email: str,
        password: str,
        display_name: str | None = None,
    ) -> uuid.UUID:
        """Create a teacher account and return its ``public.users`` id."""
        return self._auth.signup(email, password, Role.teacher, display_name=display_name).user_id


@lru_cache(maxsize=1)
def get_school_admin_service() -> SchoolAdminService:
    """Return the process-wide :class:`SchoolAdminService` singleton (P4.7).

    Wired with the DB session factory and an :class:`AuthServiceTeacherCreator`.
    Separate from :func:`get_seat_service` because the two services answer
    different questions about a school (seats vs staff and counts) and only one
    of them needs to create students.
    """
    return SchoolAdminService(
        get_sessionmaker(get_settings()),
        AuthServiceTeacherCreator(get_auth_service()),
    )


@lru_cache(maxsize=1)
def get_class_service() -> ClassService:
    """Return the process-wide :class:`ClassService` singleton (D3.1).

    Wired with the DB session factory alone — unlike :class:`SeatService`,
    class ownership/enrolment needs no account-creation seam, so there is no
    GoTrue dependency here at all. Tests override this dependency with a
    service built on a throwaway Postgres database.

    Teacher seats are enforced unless ``settings.team.enforce_teacher_seats`` is off
    (paymob billing Phase 03): a student's join of a school-less class with no free
    seat is a 409 ``no_free_seat``.
    """
    settings = get_settings()
    return ClassService(
        get_sessionmaker(settings),
        enforce_teacher_seats=settings.team.enforce_teacher_seats,
    )


@lru_cache(maxsize=1)
def get_teacher_team_store() -> TeacherTeamStore:
    """Return the process-wide :class:`TeacherTeamStore` (paymob billing Phase 03).

    One transaction per unit of team work, for the team router and the team guard.
    Tests override this dependency with a store built on a throwaway database.
    """
    return TeacherTeamStore(get_sessionmaker(get_settings()))


# Spec §7: invite redemption is rate-limited. 10 tries per user per 10 minutes is
# far above a real assistant typing one code, and far below guessing a 10-character
# code from a 32-letter alphabet.
_ASSISTANT_REDEEM_LIMIT = 10
_ASSISTANT_REDEEM_WINDOW_SECONDS = 600.0


@lru_cache(maxsize=1)
def get_assistant_redeem_limiter() -> SlidingWindowLimiter:
    """Return the per-user limiter on ``POST /api/teacher/team/assistants/redeem``."""
    return SlidingWindowLimiter(
        limit=_ASSISTANT_REDEEM_LIMIT,
        window_seconds=_ASSISTANT_REDEEM_WINDOW_SECONDS,
        clock=time.monotonic,
    )


@lru_cache(maxsize=1)
def get_class_exclusion_repository() -> ClassExclusionRepository:
    """Return the process-wide :class:`ClassExclusionRepository` singleton.

    Read-only in Task 12 (:class:`~lemely.db.class_history.ClassScopedHistoryStore`'s
    one caller); Task 13 adds the unshare/reshare writes onto the same table.
    Tests override this dependency with a repo bound to a throwaway Postgres
    database, never the ambient dev sessionmaker.
    """
    return ClassExclusionRepository(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_exam_cells_repo() -> ExamCellsRepository:
    """Return the process-wide :class:`ExamCellsRepository` singleton (redesign L8).

    Read-only per-question cells for the class exam screens. Tests override
    this with a repo bound to a throwaway Postgres database.
    """
    return ExamCellsRepository(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_review_service() -> ReviewService:
    """Return the process-wide :class:`ReviewService` singleton (P3.4).

    Wired with the DB session factory and the same :class:`ClassService`
    singleton the class routes use, so review-queue tenancy composes the
    identical ``list_classes``/``roster`` calls every other student-scoped
    teacher route relies on (D3.1) — never a second, independently-derived
    notion of "the caller's students". Tests override this dependency with a
    service built on a throwaway Postgres database.
    """
    return ReviewService(get_sessionmaker(get_settings()), get_class_service())


def build_self_review_judge(
    settings: Settings, gemini_client: GeminiClient
) -> EvidenceJudge | None:
    """The lenient judge, or ``None`` when its model's provider key is not configured.

    ``None`` is a first-class state for :class:`SelfReviewService`: every
    evidence-backed challenge becomes a ``student_evidence_unjudged`` queue
    row for a teacher. Constructing a client that would fail on first use
    instead would surface the same gap as a judge failure per call — noisier,
    and no more honest.
    """
    if not llm_key_configured(settings, "self_review_judge"):
        return None
    return GeminiEvidenceJudge(gemini_client)


@lru_cache(maxsize=1)
def get_self_review_service() -> SelfReviewService:
    """Return the process-wide :class:`SelfReviewService` singleton.

    The judge is :func:`build_self_review_judge` over the shared
    :func:`get_gemini_client` (``ledger=None``, DS3 — one call per challenged
    point is the only budget; the cloud billing budget is the guard).
    """
    settings = get_settings()
    return SelfReviewService(
        get_sessionmaker(settings),
        judge=build_self_review_judge(settings, get_gemini_client()),
    )


@lru_cache(maxsize=1)
def get_paper_result_service() -> PaperResultService:
    """Return the process-wide :class:`PaperResultService` singleton (lane L7, S1 result).

    Session factory only: visibility (owner student or linked parent) is decided
    inside the service against ``parent_child_links`` directly.
    """
    return PaperResultService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_paper_deletion_service() -> PaperDeletionService:
    """Return the process-wide :class:`PaperDeletionService` singleton."""
    return PaperDeletionService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_teacher_paper_deletion_service() -> TeacherPaperDeletionService:
    """Return the process-wide :class:`TeacherPaperDeletionService` singleton (R2)."""
    return TeacherPaperDeletionService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_question_bank_service() -> QuestionBankService:
    """Return the process-wide :class:`QuestionBankService` singleton (P3.5 chunk B).

    Wired with the DB session factory alone — the bank's visibility
    predicate takes caller/school ids as call arguments, so this service
    needs no per-request context injected here. Tests override this
    dependency with a service built on a throwaway Postgres database.
    """
    return QuestionBankService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_quiz_service() -> QuizService:
    """Return the process-wide :class:`QuizService` singleton (P3.5 chunk D).

    Wired with the DB session factory and the same :class:`ClassService`/
    :class:`QuestionBankService` singletons every other teacher-portal
    service composes, so quiz tenancy and bank visibility never diverge from
    what the rest of the teacher portal already enforces (D3.1/D3.6 §1.3).
    Tests override this dependency with a service built on a throwaway
    Postgres database.
    """
    return QuizService(
        get_sessionmaker(get_settings()), get_class_service(), get_question_bank_service()
    )


@lru_cache(maxsize=1)
def get_quiz_results_service() -> QuizResultsService:
    """Return the process-wide :class:`QuizResultsService` singleton (P3.5 chunk F2).

    Wired with the same :class:`QuizService` and :class:`ClassService`
    singletons every other teacher-portal route composes: T-10's ownership
    decision *is* :meth:`~lemely.db.quiz_repo.QuizService.get_quiz`'s and its
    roster *is* :meth:`~lemely.db.class_repo.ClassService.roster`'s, so a
    results view can never be reachable by a caller who could not already
    open the quiz and the class. Tests override this dependency with a
    service built on a throwaway Postgres database.
    """
    return QuizResultsService(
        get_sessionmaker(get_settings()), get_quiz_service(), get_class_service()
    )


@lru_cache(maxsize=1)
def get_quiz_taking_service() -> QuizTakingService:
    """Return the process-wide :class:`QuizTakingService` singleton (P3.5 chunk E).

    Wired with the DB session factory and the same :class:`ClassService`
    singleton every other portal service composes, so student quiz scoping
    uses the identical :meth:`~lemely.db.class_repo.ClassService.enrolled_class_ids`
    seam every other route would (D3.1-style discipline) — never a second,
    independently-derived notion of "which classes is this student in". The
    clock is left at its default (real UTC now); tests override this
    dependency with a service built on an injected fake clock and a
    throwaway Postgres database.
    """
    return QuizTakingService(get_sessionmaker(get_settings()), get_class_service())


@lru_cache(maxsize=1)
def get_quiz_marking_service() -> QuizMarkingService:
    """Return the process-wide :class:`QuizMarkingService` singleton (P3.5 chunk F1).

    Wired with the DB session factory, the same :class:`AttemptRepository`
    singleton the student self-mark route (``lemely.web.routers.student``)
    persists through — so a quiz mark and a past-paper mark share the exact
    same writer, ``docs/quiz-model.md`` §4.4 — and the process-wide
    :class:`~lemely.io.gemini.GeminiClient`. Tests override this dependency
    with a service built on a throwaway Postgres database and a stubbed
    Gemini client (never a live call — the budget is hard-capped).
    """
    settings = get_settings()
    return QuizMarkingService(
        get_sessionmaker(settings),
        get_attempt_repo(),
        get_gemini_client(),
        marking_options=settings.grading.marking_options(),
        # #259: the operator's [integrity], not QuizMarkingService's default.
        integrity_settings=settings.integrity,
    )


@lru_cache(maxsize=1)
def get_placement_service() -> PlacementService:
    """Return the process-wide :class:`PlacementService` singleton (P4.4 chunk B-4).

    Wired with the DB session factory alone: unlike :class:`QuizTakingService`,
    placement ownership needs no ``ClassService`` seam — a placement
    assignment is always direct-to-student (D4.6 §1). Tests override this
    dependency with a service built on a throwaway Postgres database.
    """
    return PlacementService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_practice_service() -> PracticeService:
    """Return the process-wide :class:`PracticeService` singleton (P4.5).

    Wired with the DB session factory alone, mirroring
    :func:`get_placement_service` — a practice assignment is always
    direct-to-student, so no ``ClassService`` seam is needed. Tests override
    this dependency with a service built on a throwaway Postgres database.
    """
    return PracticeService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_practice_run_service() -> PracticeRunService:
    """Return the process-wide :class:`PracticeRunService` singleton (redesign L3).

    Wired with the DB session factory alone: the service reads and stores the run,
    its flags and its summary, and calls no model. The set is marked once, at submit,
    by the quiz marking service. Tests override this with a throwaway-DB service.
    """
    return PracticeRunService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_study_plan_service() -> StudyPlanService:
    """Return the process-wide :class:`StudyPlanService` singleton (P4.7 chunk C).

    Wired with the DB session factory alone, mirroring
    :func:`get_placement_service`/:func:`get_practice_service` — every
    signal the service reads (weakness, placement, confidence, bank/deck
    availability) lives in the same database, and nothing on this path calls
    Gemini. Tests override this dependency with a service built on a
    throwaway Postgres database.
    """
    return StudyPlanService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_flashcard_service() -> FlashcardService:
    """Return the process-wide :class:`FlashcardService` singleton (P4.6 chunk C).

    Wired with the DB session factory **and** the process-wide
    :class:`~lemely.io.gemini.GeminiClient` via a
    :class:`~lemely.io.flashcard_generation.FlashcardGenerator` — unlike
    :func:`get_practice_service`, this service has one method
    (``generate_deck``) that calls the model. The generator is a constructor
    argument rather than something the service builds, so tests override this
    dependency with a throwaway Postgres database and a stubbed generator and
    never make a billed call (MISSION §8; D4.3's suite-wide guard would raise
    if they tried).
    """
    return FlashcardService(
        get_sessionmaker(get_settings()), FlashcardGenerator(get_gemini_client())
    )


@lru_cache(maxsize=1)
def get_user_zone_reader() -> UserZoneReader:
    """Return the process-wide :class:`UserZoneReader` singleton (push-delivery spec §3).

    One reader, shared by :func:`get_xp_service`, :func:`get_notification_service`
    and the at-risk seam, so every personal civil-date calculation in one
    process resolves a user's zone the same way and ``PUT /api/me/timezone``
    has exactly one memo to invalidate. Tests override this with a reader
    bound to a throwaway Postgres database.
    """
    return UserZoneReader(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_xp_service() -> XpService:
    """Return the process-wide :class:`XpService` singleton (P5.2 chunk B).

    Wired with the DB session factory alone, mirroring
    :func:`get_study_plan_service`/:func:`get_placement_service` — the clock
    is left at its default (real UTC now) and streak days are computed in each
    student's own zone through :func:`get_user_zone_reader`, falling back to
    ``Africa/Cairo``; tests override this dependency with a service built on
    an injected fake clock and a throwaway Postgres database. Composed with
    each of the four award call sites only through
    :func:`~lemely.web.xp_awards.award_xp_safely`, never called directly from
    a repo service (D5.1: awarding is a router-layer concern, not nested
    inside another service's own transaction).
    """
    return XpService(get_sessionmaker(get_settings()), zones=get_user_zone_reader())


@lru_cache(maxsize=1)
def get_leaderboard_service() -> LeaderboardService:
    """Return the process-wide :class:`LeaderboardService` singleton (P5.3 chunk B).

    Wired with the DB session factory alone, mirroring :func:`get_xp_service`
    — the clock and week-boundary zone are left at their defaults (real UTC
    now, ``Africa/Cairo``). Tests override this dependency with a service
    built on an injected fake clock and a throwaway Postgres database.
    """
    return LeaderboardService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_exam_calendar_service() -> ExamCalendarService:
    """Return the process-wide :class:`ExamCalendarService` singleton (P5.5 chunk C).

    Wired with the DB session factory alone, and with no clock — unlike its
    Phase-5 siblings this service compares nothing to "now" (see its module
    docstring). Tests override this dependency with a service built on a
    throwaway Postgres database.
    """
    return ExamCalendarService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_friend_service() -> FriendService:
    """Return the process-wide :class:`FriendService` singleton (P5.4 chunk B).

    Wired with the DB session factory alone, mirroring :func:`get_leaderboard_service`
    — the clock is left at its default (real UTC now). Tests override this
    dependency with a service built on an injected fake clock and a
    throwaway Postgres database.
    """
    return FriendService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_at_risk_ack_service() -> AtRiskAckService:
    """Return the process-wide :class:`AtRiskAckService` singleton (P3.4b/D3.5).

    Wired with the DB session factory and the same :class:`ClassService`
    singleton every other student-scoped teacher service uses, so
    acknowledgement tenancy composes the identical ``list_classes``/``roster``
    calls (D3.1) — never a second, independently-derived notion of "the
    caller's students". Tests override this dependency with a service built
    on a throwaway Postgres database.
    """
    return AtRiskAckService(get_sessionmaker(get_settings()), get_class_service())


@lru_cache(maxsize=1)
def get_parent_link_service() -> ParentLinkService:
    """Return the process-wide :class:`ParentLinkService` singleton (P3.6 chunk A).

    Wired with the DB session factory alone — mirrors :func:`get_class_service`:
    parent-link lookups need no account-creation seam or composed service.
    Tests override this dependency with a service built on a throwaway
    Postgres database.
    """
    return ParentLinkService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_child_topic_activity_reader() -> ChildTopicActivityReader:
    """Return the process-wide :class:`ChildTopicActivityReader` (lane L11).

    Read-only and keyed by a child id the parent router has already authorised
    through the parent link. Tests override this dependency.
    """
    return ChildTopicActivityReader(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_notification_prefs_service() -> NotificationPreferencesService:
    """Return the process-wide :class:`NotificationPreferencesService` singleton (P3.6 chunk B).

    Wired with the DB session factory alone — mirrors :func:`get_parent_link_service`:
    preference lookups need no account-creation seam or composed service.
    Tests override this dependency with a service built on a throwaway
    Postgres database.
    """
    return NotificationPreferencesService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_parent_weekly_email_service() -> ParentWeeklyEmailService:
    """Return the process-wide :class:`ParentWeeklyEmailService` (lane L11)."""
    return ParentWeeklyEmailService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_parent_instant_email_service() -> ParentInstantEmailService:
    """Return the process-wide :class:`ParentInstantEmailService` (lane L11)."""
    return ParentInstantEmailService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_notification_service() -> NotificationService:
    """Return the process-wide :class:`NotificationService` singleton (P5.6 chunk A).

    Composed with :func:`get_notification_prefs_service` rather than
    constructing its own preferences service, so the gate that decides whether
    a notification row is written and the endpoint that lets a user change
    that preference cannot disagree about what the user asked for (D5.9 §2).
    The clock is left at its default (real UTC now) and quiet hours are
    evaluated in the recipient's own zone through :func:`get_user_zone_reader`,
    falling back to ``Africa/Cairo``; tests override this dependency with a
    service built on an injected fake clock and a throwaway Postgres database.
    """
    return NotificationService(
        get_sessionmaker(get_settings()),
        get_notification_prefs_service(),
        zones=get_user_zone_reader(),
    )


@lru_cache(maxsize=1)
def get_push_transport() -> NotificationTransport:
    """Return the process-wide web-push transport singleton (P5.6 chunk B).

    Returns the **real** :class:`~lemely.web.push.VapidPushTransport` even
    when no VAPID keys are configured — that is not a degraded mode needing a
    different class, it is the transport honestly reporting
    ``available is False`` and answering every send with
    ``PushOutcome.unavailable`` (D5.9 §4). Substituting a double here when
    keys are absent would mean the code path this build actually runs is one
    no test ever exercises.

    Tests that need to assert *what would have been sent* override this
    dependency with :class:`~lemely.web.push.RecordingPushTransport` — the
    headless push mock MISSION §4's Phase-5 acceptance asks for.
    """
    return VapidPushTransport(get_settings().push)


@lru_cache(maxsize=1)
def get_sweeper() -> Sweeper:
    """Return the process-wide notification :class:`Sweeper` (push-delivery spec §4).

    Composed from the same singletons the routers use — announcements,
    notifications, the push transport, the session factory — so a scheduled
    announcement is delivered through exactly the code an immediate one is.
    Built even when ``settings.notifications.sweeper_enabled`` is false;
    ``create_app``'s lifespan decides whether to *run* it. Constructing it
    opens no connection (the engine is lazy), and neither does the storage
    backend it carries for the purge job.
    """
    from lemely.web.deps_billing import (
        get_auto_topup_job,
        get_billing_reconcile_job,
        get_extra_seat_renewal_job,
        get_subscription_deps,
        get_subscription_jobs,
    )

    settings = get_settings()
    return Sweeper(
        sessionmaker=get_sessionmaker(settings),
        announcements=get_announcement_service(),
        notifications=get_notification_service(),
        transport=get_push_transport(),
        settings=settings.notifications,
        storage=get_storage_backend(),
        bucket=settings.storage.bucket,
        email_provider=build_transactional_provider(settings),
        email_daily_cap=settings.tutoring.email_daily_cap,
        billing_reconcile=get_billing_reconcile_job(),
        billing_extra_seat_renewal=get_extra_seat_renewal_job(),
        billing_auto_topup=get_auto_topup_job(),
        paymob=settings.paymob,
        subscriptions=get_subscription_jobs(),
        expiry=get_subscription_deps(),
        seat_allowances=True,
        usage_metering=settings.usage.enforce,
        job_recorder=JobRunRecorder(get_sessionmaker(settings)),
        parent_instant_email_daily_cap=settings.tutoring.parent_instant_email_daily_cap,
        email_unsubscribe_url_for=unsubscribe_url_builder(settings),
    )


@lru_cache(maxsize=1)
def get_student_profile_service() -> StudentProfileService:
    """Return the process-wide :class:`StudentProfileService` singleton (P4.3 chunk B).

    Wired with the DB session factory alone — mirrors :func:`get_notification_prefs_service`:
    a student's profile has no cross-tenant ownership question (tenancy is
    just ``auth.user_id == row.user_id``, enforced at the router layer), so
    this service needs no composed service or account-creation seam. The
    clock is left at its default (real UTC now); tests override this
    dependency with a service built on an injected fake clock and a
    throwaway Postgres database.
    """
    return StudentProfileService(get_sessionmaker(get_settings()))


@lru_cache(maxsize=1)
def get_announcement_service() -> AnnouncementService:
    """Return the process-wide :class:`AnnouncementService` singleton (P3.8 chunk a).

    Wired with the DB session factory and the same :class:`ClassService`
    singleton every other class-scoped teacher service composes, so
    announcement tenancy (which classes/schools a caller may target) can
    never diverge from what the rest of the teacher portal already enforces
    (D3.1). Tests override this dependency with a service built on a
    throwaway Postgres database.
    """
    return AnnouncementService(get_sessionmaker(get_settings()), get_class_service())


@lru_cache(maxsize=1)
def get_user_mirror() -> UserMirror:
    """Return the process-wide :class:`UserMirror` singleton (P3.7 chunk B).

    Backs ``GET /api/me/profile``.

    The same :class:`DbUserMirror` :func:`get_auth_service` already wires into
    :class:`~lemely.auth.service.AuthService` — a standalone dependency here so
    a route that only needs a plain user lookup (real ``display_name``/
    ``email``/``role``, never a caller-supplied claim) doesn't have to pull in
    the whole auth service. Tests override this dependency with a mirror bound
    to a throwaway Postgres database.
    """
    return DbUserMirror(get_settings())


@dataclass(frozen=True, slots=True)
class AuthContext:
    """The authenticated caller, resolved from a validated bearer token.

    ``user_id`` is the token ``sub`` (the mirrored ``public.users`` id); ``role``
    is the platform role from ``app_metadata.role`` (one of :class:`Role`'s
    values). ``email`` / ``phone`` mirror the optional token claims.

    ``session_id`` is the ``devices`` row this token was minted against, and is
    ``None`` for the tokens that are exempt from the liveness check (hermetic
    tests, seat-invite signups — see :class:`~lemely.db.device_repo.DeviceRegistry`).
    G-11 uses it to mark which of the listed devices is the one asking.
    """

    user_id: str
    role: str
    email: str | None = None
    phone: str | None = None
    session_id: str | None = None


_bearer_scheme = HTTPBearer(auto_error=False, description="Supabase-compatible access token")
_ROLE_VALUES: frozenset[str] = frozenset(role.value for role in Role)


#: Security scope that exempts a route from the verified-email half of the access gate. Declared
#: as ``Security(get_auth_context, scopes=[ALLOW_UNVERIFIED_SCOPE])``. Only the two routes an
#: unverified allowed-domain account needs in order to *become* verified carry it
#: (``/api/auth/verify-email/code`` and ``/api/auth/verify-email/resend``); the domain check still
#: applies to them. ``tests/test_access_gate.py`` pins that list.
ALLOW_UNVERIFIED_SCOPE = "access:allow-unverified"


def access_restricted_detail(reason: str) -> dict[str, str]:
    """The ``detail`` of a 403 access refusal: a stable code plus why, never a domain."""
    return {"code": "access_restricted", "reason": reason}


def enforce_access(
    auth: AuthContext,
    settings: Settings,
    mirror: UserMirror,
    *,
    allow_unverified: bool,
) -> None:
    """Refuse a signed-in caller whose account is not let in by ``[access]``.

    A no-op when access is open. Otherwise the caller's **stored** email and verification state
    are read from ``public.users`` on every request (not the token's claims), so a session
    already open is cut off the moment the account stops qualifying. The address must be on the
    allow-list and, unless ``allow_unverified``, its inbox must have been proven
    (``users.email_verified_at``), because anyone can sign up as ``someone@allowed.com`` and only
    the verification link or code shows they own it. A missing row or a malformed ``sub`` is
    refused the same way.

    Raises:
        HTTPException: **403** ``{"code": "access_restricted", "reason": "domain" | "unverified"}``.
    """
    access = settings.access
    if not access.restricted:
        return
    try:
        user = mirror.get_by_id(uuid.UUID(auth.user_id))
    except ValueError:
        user = None
    if user is None or not is_allowed_email(user.email, access.allowed_email_domains):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=access_restricted_detail("domain")
        )
    if not allow_unverified and user.email_verified_at is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=access_restricted_detail("unverified")
        )


def get_auth_context(
    security_scopes: SecurityScopes,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
    devices: Annotated[DeviceRegistry, Depends(get_device_registry)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
) -> AuthContext:
    """Validate the ``Authorization: Bearer`` token and return the caller.

    **This is the one authentication dependency**: ``require_role`` and every route that wants
    "any signed-in role" go through it, and nothing else decodes a bearer token
    (``tests/test_access_gate.py`` walks the route table and the source to prove it). That is
    why the access gate (``[access] allowed_email_domains``, :func:`enforce_access`) lives here:
    a caller who is not let in is refused on every authenticated route at once, not route by
    route.

    Decodes the token (HS256, shared ``jwt_secret``) via
    :func:`~lemely.auth.tokens.decode_token`, then requires a recognised platform
    role in ``app_metadata.role``. Any failure — missing header, bad signature,
    expired, wrong audience, missing/unknown role — is a 401 so no route ever
    serves an unauthenticated or role-less caller.

    When the token carries a ``session_id`` claim (D1.11), a single indexed DB
    read confirms that device row is still live; an evicted or unknown session is
    a 401. Tokens without a ``session_id`` (hermetic tests, seat-invite signups)
    skip the check entirely, preserving the fully-offline validation path.

    Raises:
        HTTPException: 401 when the token is absent or fails validation, or when
            its session has been invalidated. 403 ``access_restricted`` when access is
            restricted and the account is not on the allow-list or is not verified.
    """
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = decode_token(credentials.credentials, settings)
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if claims.app_role is None or claims.app_role not in _ROLE_VALUES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token is missing a recognised role",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if claims.session_id is not None and not devices.is_session_live(claims.session_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This session has been signed out",
            headers={"WWW-Authenticate": "Bearer"},
        )
    auth = AuthContext(
        user_id=claims.sub,
        role=claims.app_role,
        email=claims.email,
        phone=claims.phone,
        session_id=claims.session_id,
    )
    enforce_access(
        auth, settings, mirror, allow_unverified=ALLOW_UNVERIFIED_SCOPE in security_scopes.scopes
    )
    return auth


def require_role(*allowed: Role) -> Callable[[AuthContext], AuthContext]:
    """Build a dependency that authenticates then role-gates the caller.

    The returned dependency runs :func:`get_auth_context` first (so an absent or
    invalid token is a 401), then rejects any authenticated caller whose platform
    role is not in ``allowed`` with a 403. On success it returns the
    :class:`AuthContext` unchanged so handlers still read ``auth.user_id`` — the
    row-level ownership key — from it.

    Least privilege: each portal's routes name exactly the roles allowed to reach
    them; there is no implicit super-role. Cross-tenant reads are prevented at the
    data layer by keying on ``auth.user_id`` (a student can only ever load their
    own bucket), not by trusting any caller-supplied id.
    """
    allowed_values = frozenset(role.value for role in allowed)

    def _guard(auth: Annotated[AuthContext, Depends(get_auth_context)]) -> AuthContext:
        if auth.role not in allowed_values:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your role is not permitted to access this resource",
            )
        return auth

    return _guard


def require_stored_platform_admin(
    auth: Annotated[AuthContext, Depends(require_role(Role.platform_admin))],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
) -> AuthContext:
    """A platform admin by token *and* by the row: a demoted admin's live token is refused."""
    try:
        user = mirror.get_by_id(uuid.UUID(auth.user_id))
    except ValueError:
        user = None
    if user is None or user.role is not Role.platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your role is not permitted to access this resource",
        )
    return auth


def require_reference_writes(
    auth: Annotated[AuthContext, Depends(require_stored_platform_admin)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    """A platform admin where reference data may be written; elsewhere **409** ``edit_in_staging``.

    Authentication and the role are judged first, so the answer never tells a stranger which
    environment this is.
    """
    if not reference_writable(settings, os.environ.get("K_SERVICE")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"code": "edit_in_staging"}
        )
    return auth


def require_release_writes(
    auth: Annotated[AuthContext, Depends(require_stored_platform_admin)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthContext:
    """A platform admin in the production service (R1); elsewhere **409** ``release_in_production``.

    Authentication and the role are judged first, as in :func:`require_reference_writes`.
    """
    if not release_writable(settings, os.environ.get("K_SERVICE")):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"code": "release_in_production"}
        )
    return auth


def require_elevated(
    auth: Annotated[AuthContext, Depends(require_stored_platform_admin)],
    settings: Annotated[Settings, Depends(get_settings)],
    elevated: Annotated[str | None, Header(alias="X-Lemely-Elevated")] = None,
) -> AuthContext:
    """A platform admin who re-entered their password in *this* session within ten minutes.

    The elevated token adds to the bearer and never replaces it: it must name the bearer's own
    user and session. A bearer without a session can match nothing.

    Raises:
        HTTPException: **403** ``{"code": "elevation_required"}`` for every refusal, whatever the
            cause.
    """
    refused = HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail={"code": "elevation_required"}
    )
    if auth.session_id is None or not elevated:
        raise refused
    try:
        claims = decode_elevated_token(elevated, settings)
    except TokenError as exc:
        raise refused from exc
    same_user = hmac.compare_digest(claims.sub.encode(), auth.user_id.encode())
    same_session = hmac.compare_digest(claims.session_id.encode(), auth.session_id.encode())
    if not (same_user and same_session):
        raise refused
    return auth


def require_release_commit(
    _writable: Annotated[AuthContext, Depends(require_release_writes)],
    auth: Annotated[AuthContext, Depends(require_elevated)],
) -> AuthContext:
    """:func:`require_release_writes`, then :func:`require_elevated`: the 409 comes first."""
    return auth


def require_verified_email(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
) -> AuthContext:
    """Gate a route behind a verified ``users.email_verified_at`` (D7.5).

    A **soft** gate, deliberately narrow: D7.5 protects exactly one thing, the
    Gemini spend behind ``POST /api/student/correct``, not the product as a
    whole. An unverified account can still sign in, onboard, browse and read
    — see that route's own docstring, and D7.5's explicit carve-out that
    ``POST /api/student/uploads`` must **never** carry this dependency, so a
    student who has already photographed a paper cannot lose the capture to a
    verification wall.

    Role-agnostic on purpose (unlike :func:`require_role`, this checks a fact
    about the account, not the caller's platform role) so any future gated
    route composes it the same way ``/student/correct`` does: as a *second*,
    independent ``Depends`` alongside whichever ``require_role(...)`` already
    guards that route — never a replacement for one. **Ordering matters and
    is the caller's responsibility**: a route that wants "this role, and
    verified" must declare its ``require_role(...)`` parameter *before* this
    one in its signature, so an unauthorized caller is rejected by the role
    guard first. FastAPI resolves a route's ``Depends`` in the order its
    parameters are declared, so this dependency only ever runs once the
    caller has already cleared whatever role check the route also carries
    (see ``lemely.web.routers.student.student_correct`` for the pattern).

    Raises:
        HTTPException: **403** with ``detail={"code": "email_unverified"}`` —
            a stable, machine-readable marker (never prose) the frontend's
            ``lib/authOutcome.ts``-family outcome modules match on (spec
            §4.6: no server ``detail`` is ever rendered as-is). Raised both
            when the mirrored row has no ``email_verified_at`` and when no
            mirrored row is found at all — the latter should be unreachable
            for a real token (verification always names a user
            :meth:`~lemely.auth.service.AuthService.signup` itself just
            mirrored), and this is not the place to invent a second failure
            mode for the token and the mirror having disagreed about who
            exists.
    """
    user = mirror.get_by_id(uuid.UUID(auth.user_id))
    if user is None or user.email_verified_at is None:
        raise HTTPException(status_code=403, detail={"code": "email_unverified"})
    return auth


ACTING_TEACHER_HEADER: Final = "X-Lemely-Acting-Teacher"
"""Request header naming the lead teacher an assistant acts for (paymob billing Phase 03)."""


@dataclass(frozen=True, slots=True)
class TeamActor:
    """Who is acting, and for which teacher (spec §2.3).

    ``actor_user_id`` is the caller. ``lead_teacher_user_id`` is the teacher whose
    resources the request touches: the caller themselves, or the lead teacher an
    active assistant acts for. ``member_id`` is that assistant's ``teacher_members``
    row (``None`` when acting as oneself); Phase 04 meters assistant usage by it.

    ``auth`` is what the handler passes to its services. For the caller acting as
    themselves it is their own :class:`AuthContext`. For an assistant it is an
    ``AuthContext`` for the lead teacher with role ``teacher``, so every existing
    ownership check (``classes.teacher_id == caller``, paper visibility, quiz
    ownership) applies unchanged to the lead teacher's resources. Anything an
    assistant does through such a route is therefore recorded against the lead.
    """

    actor_user_id: uuid.UUID
    lead_teacher_user_id: uuid.UUID
    member_id: uuid.UUID | None
    auth: AuthContext


def _team_permission_denied() -> HTTPException:
    """The one refusal for every way the acting-teacher header can fail.

    Malformed ids, unknown leads, strangers, removed assistants, missing permissions
    and non-teacher callers all answer identically, so the header cannot be used to
    probe whether an account exists or who assists whom.
    """
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "team_permission_denied",
            "message": "You do not have permission to do this for that teacher.",
        },
    )


def _team_lead_unavailable() -> HTTPException:
    """The refusal for a lead whose team assistants cannot reach (school data).

    Distinct from :func:`_team_permission_denied` so a client can say "this team is
    unavailable right now" instead of "you may not". It is raised only for a caller who
    holds an active assistant row under that lead (the lead is already someone they
    know), so it does not widen the header probe: a stranger, a removed assistant or an
    unknown id still get the uniform ``team_permission_denied``.
    """
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": "team_lead_unavailable",
            "message": "This teacher's team isn't available to assistants right now.",
        },
    )


def team_permission_denied_error() -> HTTPException:
    """Public name for the team guard's uniform 403 (:func:`_team_permission_denied`).

    Other layers (usage metering) raise it so their refusal is byte-identical to the guard's.
    """
    return _team_permission_denied()


def team_lead_unavailable_error() -> HTTPException:
    """Public name for the team guard's lead-unavailable 403 (:func:`_team_lead_unavailable`)."""
    return _team_lead_unavailable()


def require_team_permission(
    perm: TeamPermission, *roles: Role
) -> Callable[[AuthContext, TeacherTeamStore, list[str] | None], TeamActor]:
    """Build a dependency resolving the acting teacher for a route an assistant may use.

    ``roles`` are the platform roles the route already allows (default: teacher). They
    are enforced first, on the real caller, by :func:`require_role`, unchanged. Then:

    * no ``X-Lemely-Acting-Teacher`` header, or a header naming the caller: the caller
      acts as themselves, with their own :class:`AuthContext`;
    * a header naming another account: the caller must be a ``teacher`` with an
      active assistant row under that teacher whose effective permissions
      (:func:`~lemely.db.teacher_team_repo.assistant_has_permission`) include ``perm``.
      Anything else (malformed or repeated header, unknown or stranger lead, removed
      assistant, missing permission, non-teacher caller) is the same 403
      ``team_permission_denied``.
      A lead who belongs to a school or owns a school class is refused too, but with
      the distinct 403 ``team_lead_unavailable``, and only to a caller who holds an
      active assistant row under that lead (anyone else gets the uniform code above).
      The refusal is evaluated live on every request inside
      ``assistant_access``: school-scoped data (the shared question-bank tier,
      school rosters, analytics, invite codes) is out of the team spec's scope, so an
      assistant never reaches it, and a lead who joins a school mid-session loses the
      assistant path at once. The lead acting for themselves, a ``school_admin`` and a
      ``platform_admin`` never take this branch and are unaffected.

    Each successful assistant resolution emits one ``team_acting`` audit event
    (``actor_user_id``, ``lead_teacher_user_id``, ``member_id``, ``permission``; ids
    only, no emails or tokens) from here, because structlog context bound in a sync
    dependency does not reach the handler. The self path logs nothing.

    A student, parent or admin can never borrow a teacher's identity through the
    header: the role check has already run on them, and the assistant branch also
    insists on the ``teacher`` role.

    Billing, plan, seat, cap and assistant routes never use this dependency (spec
    §2.3, §7): they act only on the caller's own team.

    The inner function is named ``_team_guard``, not ``_guard``, so
    ``tests/test_authz_matrix_complete.py`` reads the role set from the wrapped
    :func:`require_role` closure (a sub-dependency) exactly as for a plain
    ``require_role`` route, and ``perm`` stays readable from this closure.
    """
    # ``require_role(...)`` builds a closure, and this module's annotations are strings
    # resolved against module globals, so the dependencies are bound as defaults (which
    # FastAPI reads as ``Depends``) rather than inside ``Annotated[...]`` strings.
    role_dependency = Depends(require_role(*(roles or (Role.teacher,))))
    store_dependency = Depends(get_teacher_team_store)

    def _team_guard(
        auth: AuthContext = role_dependency,
        store: TeacherTeamStore = store_dependency,
        acting_teacher: Annotated[list[str] | None, Header(alias=ACTING_TEACHER_HEADER)] = None,
    ) -> TeamActor:
        try:
            actor_id = uuid.UUID(auth.user_id)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid access token subject"
            ) from None
        as_self = TeamActor(
            actor_user_id=actor_id, lead_teacher_user_id=actor_id, member_id=None, auth=auth
        )
        if acting_teacher is None:
            return as_self
        if len(acting_teacher) != 1:
            raise _team_permission_denied()
        try:
            lead_id = uuid.UUID(acting_teacher[0].strip())
        except ValueError:
            raise _team_permission_denied() from None
        if lead_id == actor_id:
            return as_self
        if auth.role != Role.teacher.value:
            raise _team_permission_denied()
        with store.transaction() as team:
            access = team.assistant_access(actor_id, lead_id, perm)
            member_id = access.member.id if access.member is not None else None
        if access.lead_unavailable:
            raise _team_lead_unavailable()
        if member_id is None:
            raise _team_permission_denied()
        log.info(
            "team_acting",
            actor_user_id=str(actor_id),
            lead_teacher_user_id=str(lead_id),
            member_id=str(member_id),
            permission=str(perm),
        )
        return TeamActor(
            actor_user_id=actor_id,
            lead_teacher_user_id=lead_id,
            member_id=member_id,
            auth=AuthContext(user_id=str(lead_id), role=Role.teacher.value),
        )

    return _team_guard


class AuthServiceSchoolAdminCreator:
    """Real ``SchoolAdminAccountCreator`` (school_provisioning_repo) over :class:`AuthService`.

    Sibling of :class:`AuthServiceTeacherCreator`/:class:`AuthServiceStudentCreator`,
    pinned to :attr:`Role.school_admin`. This is the seam D7.8 and spec §1.1 are
    about: before it, the only caller in the codebase that ever minted a
    ``school_admin`` was ``lemely/db/seed.py``, calling ``AuthService.signup``
    directly. Reachable now only through the platform-admin schools router
    (``lemely/web/routers/admin.py``, gated to :attr:`Role.platform_admin`), which
    is exactly the authenticated-admin surface D1.7 reserves elevated-role
    creation for.
    """

    def __init__(self, auth_service: AuthService) -> None:
        """Wrap an :class:`AuthService` used to create school_admin identities."""
        self._auth = auth_service

    def create_school_admin(
        self,
        email: str,
        password: str,
        display_name: str | None = None,
    ) -> uuid.UUID:
        """Create a school_admin account and return its ``public.users`` id."""
        return self._auth.signup(
            email, password, Role.school_admin, display_name=display_name
        ).user_id


@lru_cache(maxsize=1)
def get_school_provisioning_service() -> SchoolProvisioningService:
    """Return the process-wide :class:`SchoolProvisioningService` singleton (D7.8).

    Wired with the DB session factory and an :class:`AuthServiceSchoolAdminCreator`
    that provisions a school's admin through the same GoTrue-backed signup path
    every other admin-created identity uses. This getter, and the router it feeds,
    are the account graph's missing first link (spec §1.1): before them, no
    production code path created a ``School`` row or a ``school_admin`` account,
    which made ``POST /api/school/teachers/invite`` — the only teacher-creation
    path D1.7 allows — unreachable in any real deployment. Tests override this
    dependency with a service built on a fake account creator and a throwaway
    Postgres database.
    """
    return SchoolProvisioningService(
        get_sessionmaker(get_settings()),
        AuthServiceSchoolAdminCreator(get_auth_service()),
    )


@lru_cache(maxsize=1)
def get_invite_service() -> InviteService:
    """Return the process-wide :class:`InviteService` singleton (D7.3, spec §1.2).

    Wired with the DB session factory and the same :class:`ClassService`
    singleton every other class-scoped service composes, so a class
    invite's redemption reuses the identical
    :meth:`~lemely.db.class_repo.ClassService.join_by_code` every
    self-enrolling student already goes through (D3.1) — never a second,
    independently-derived enrolment path. Unlike :func:`get_seat_service`,
    this needs no account-creation seam: redemption always attaches an
    *existing* account (its route is authenticated), never creates one.
    It is also wired with the same :class:`~lemely.db.parent_repo.ParentLinkService`
    singleton :func:`get_parent_link_service` returns, since a parent
    invite's redemption links an existing parent account to a child rather
    than creating either one. Tests override this dependency with a service
    built on a throwaway Postgres database.
    """
    return InviteService(
        get_sessionmaker(get_settings()), get_class_service(), get_parent_link_service()
    )


@dataclass(frozen=True, slots=True)
class ClientErrorLimiters:
    """The two :class:`SlidingWindowLimiter` instances guarding ``POST /api/client-errors``.

    That route is anonymous (see its own module docstring for why): ``per_client``
    throttles a single caller, keyed by IP, and ``global_`` caps the endpoint's
    aggregate volume regardless of caller.

    **``per_client`` only binds a caller that arrived through the Cloudflare
    Worker.** ``docs/ci-cd.md`` ("Known gaps this setup doesn't close")
    records, as a known live gap, that the Cloud Run service behind this app
    is reachable directly (``--allow-unauthenticated``), bypassing the
    Worker that would otherwise stamp a trustworthy ``X-Forwarded-For``. A
    caller hitting the ``*.run.app`` URL directly can send a fresh,
    unverified ``X-Forwarded-For`` on every request and get a fresh
    ``per_client`` bucket each time — for that caller, ``global_`` is the
    only thing that binds anything: at most 300 accepted reports per minute,
    each at most about 19 000 characters. Making ``per_client`` honest against a
    direct caller needs the shared-secret header ``docs/ci-cd.md`` proposes
    there (the Worker stamps it, a small FastAPI middleware checks it) —
    infrastructure work out of scope for this PR. See
    ``lemely.web.routers.client_errors``'s own module docstring for the full
    reasoning.
    """

    per_client: SlidingWindowLimiter
    global_: SlidingWindowLimiter


# Client-error reports (PR 1 chunk C): 10 per caller per minute, 300 across
# every caller per minute. Both numbers are a first cut, sized to comfortably
# absorb a genuine crash storm (one bad deploy tripping the same
# `ErrorBoundary` for every visitor at once) while still bounding the log
# volume — and Cloud Logging bill — an anonymous, unauthenticated caller can
# generate. See `lemely.web.routers.client_errors`'s module docstring for the
# full reasoning.
_CLIENT_ERROR_PER_CLIENT_LIMIT = 10
_CLIENT_ERROR_PER_CLIENT_WINDOW_SECONDS = 60.0
_CLIENT_ERROR_GLOBAL_LIMIT = 300
_CLIENT_ERROR_GLOBAL_WINDOW_SECONDS = 60.0


@lru_cache(maxsize=1)
def get_client_error_limiters() -> ClientErrorLimiters:
    """Return the process-wide rate limiters guarding ``POST /api/client-errors``.

    Wired with the real monotonic clock (``time.monotonic`` — immune to a
    system clock adjustment, and fine here since nothing compares this clock's
    value across a process restart, unlike the cooldown stores' wall-clock
    ``datetime.now(UTC)``). Tests override this dependency with limiters built
    on an injected fake clock, so no test sleeps out a 60-second window.
    """
    return ClientErrorLimiters(
        per_client=SlidingWindowLimiter(
            limit=_CLIENT_ERROR_PER_CLIENT_LIMIT,
            window_seconds=_CLIENT_ERROR_PER_CLIENT_WINDOW_SECONDS,
            clock=time.monotonic,
        ),
        global_=SlidingWindowLimiter(
            limit=_CLIENT_ERROR_GLOBAL_LIMIT,
            window_seconds=_CLIENT_ERROR_GLOBAL_WINDOW_SECONDS,
            clock=time.monotonic,
        ),
    )


@dataclass(frozen=True, slots=True)
class ContactLimiters:
    """The two :class:`SlidingWindowLimiter` instances guarding ``POST /api/contact``.

    ``per_client`` (keyed by IP) stops one visitor mailing the team repeatedly;
    ``global_`` caps the route's daily volume below Resend's free tier. The same
    caveat as :class:`ClientErrorLimiters` applies: ``per_client`` only binds a
    caller that arrived through the Cloudflare Worker.
    """

    per_client: SlidingWindowLimiter
    global_: SlidingWindowLimiter


# 3 messages per caller per 10 minutes; 60 across every caller per day (Resend's
# free tier is 100 mails/day, shared with verification and reset mail).
_CONTACT_PER_CLIENT_LIMIT = 3
_CONTACT_PER_CLIENT_WINDOW_SECONDS = 600.0
_CONTACT_GLOBAL_LIMIT = 60
_CONTACT_GLOBAL_WINDOW_SECONDS = 86400.0


@lru_cache(maxsize=1)
def get_contact_limiters() -> ContactLimiters:
    """Return the process-wide rate limiters guarding ``POST /api/contact``."""
    return ContactLimiters(
        per_client=SlidingWindowLimiter(
            limit=_CONTACT_PER_CLIENT_LIMIT,
            window_seconds=_CONTACT_PER_CLIENT_WINDOW_SECONDS,
            clock=time.monotonic,
        ),
        global_=SlidingWindowLimiter(
            limit=_CONTACT_GLOBAL_LIMIT,
            window_seconds=_CONTACT_GLOBAL_WINDOW_SECONDS,
            clock=time.monotonic,
        ),
    )


@dataclass(frozen=True, slots=True)
class WaitlistLimiters:
    """The two :class:`SlidingWindowLimiter` instances guarding the public waitlist routes.

    Shared by ``POST`` and ``PATCH /api/waitlist``: one applicant makes two calls. Nothing is
    mailed, so the caps guard the table and enumeration probing rather than a mail quota.
    ``per_client`` only binds callers that arrived through the Cloudflare Worker (see
    :class:`ClientErrorLimiters`).
    """

    per_client: SlidingWindowLimiter
    global_: SlidingWindowLimiter


# 10 calls per caller per 10 minutes (two per applicant, and a family or classroom may share
# one address); 3000 across every caller per day.
_WAITLIST_PER_CLIENT_LIMIT = 10
_WAITLIST_PER_CLIENT_WINDOW_SECONDS = 600.0
_WAITLIST_GLOBAL_LIMIT = 3000
_WAITLIST_GLOBAL_WINDOW_SECONDS = 86400.0


@lru_cache(maxsize=1)
def get_waitlist_limiters() -> WaitlistLimiters:
    """Return the process-wide rate limiters guarding the public waitlist routes."""
    return WaitlistLimiters(
        per_client=SlidingWindowLimiter(
            limit=_WAITLIST_PER_CLIENT_LIMIT,
            window_seconds=_WAITLIST_PER_CLIENT_WINDOW_SECONDS,
            clock=time.monotonic,
        ),
        global_=SlidingWindowLimiter(
            limit=_WAITLIST_GLOBAL_LIMIT,
            window_seconds=_WAITLIST_GLOBAL_WINDOW_SECONDS,
            clock=time.monotonic,
        ),
    )


@lru_cache(maxsize=1)
def get_turnstile_verifier() -> TurnstileVerifier | None:
    """The Turnstile verifier, or ``None`` when no secret key is configured (check skipped)."""
    secret = get_settings().waitlist.turnstile_secret_key
    return CloudflareTurnstile(secret.get_secret_value()) if secret is not None else None


def reset_singletons() -> None:
    """Clear all cached singletons. Intended for tests that swap settings."""
    get_settings.cache_clear()
    get_boundary_store.cache_clear()
    get_history_store.cache_clear()
    get_catalogue_service.cache_clear()
    get_threshold_service.cache_clear()
    get_gemini_client.cache_clear()
    get_attempt_repo.cache_clear()
    get_student_upload_repo.cache_clear()
    get_teacher_paper_repo.cache_clear()
    get_lease_policy.cache_clear()
    get_scheme_corpus_repo.cache_clear()
    get_storage_backend.cache_clear()
    get_corpus_store.cache_clear()
    default_corpus_store.cache_clear()
    get_device_registry.cache_clear()
    get_auth_service.cache_clear()
    get_seat_service.cache_clear()
    get_class_service.cache_clear()
    get_exam_cells_repo.cache_clear()
    get_parent_link_service.cache_clear()
    get_child_topic_activity_reader.cache_clear()
    get_notification_prefs_service.cache_clear()
    get_parent_weekly_email_service.cache_clear()
    get_parent_instant_email_service.cache_clear()
    get_user_mirror.cache_clear()
    get_review_service.cache_clear()
    get_self_review_service.cache_clear()
    get_paper_result_service.cache_clear()
    get_at_risk_ack_service.cache_clear()
    get_question_bank_service.cache_clear()
    get_quiz_service.cache_clear()
    get_quiz_taking_service.cache_clear()
    get_quiz_marking_service.cache_clear()
    get_practice_run_service.cache_clear()
    get_announcement_service.cache_clear()
    get_student_profile_service.cache_clear()
    get_xp_service.cache_clear()
    get_user_zone_reader.cache_clear()
    get_leaderboard_service.cache_clear()
    get_friend_service.cache_clear()
    get_exam_calendar_service.cache_clear()
    get_notification_service.cache_clear()
    get_push_transport.cache_clear()
    get_sweeper.cache_clear()
    # The three admin-surface singletons. `get_platform_admin_service` and
    # `get_school_admin_service` were absent here before issue #10 — an
    # omission, not a policy: this function's docstring promises to clear
    # *all* cached singletons, and a test that swapped settings silently kept
    # whichever of these it had already built. Added together so the promise
    # is true rather than nearly true.
    get_platform_admin_service.cache_clear()
    get_school_admin_service.cache_clear()
    get_school_provisioning_service.cache_clear()
    get_invite_service.cache_clear()
    # Paymob billing Phase 03: the teacher-team store and the assistant-redeem limiter.
    get_teacher_team_store.cache_clear()
    get_assistant_redeem_limiter.cache_clear()
    # Issue #10 / D7.7 / D7.12: the token service and the two cooldown stores
    # `get_auth_service` now wires. Added for the same reason the comment
    # above this one records — the promise is *all* cached singletons.
    get_auth_token_service.cache_clear()
    get_signup_and_reset_cooldown_store.cache_clear()
    get_resend_verification_cooldown_store.cache_clear()
    get_reauth_cooldown_store.cache_clear()
    # PR 1 chunk C: the client-error rate limiters — same reasoning as the two
    # comments above, the promise is *all* cached singletons.
    get_client_error_limiters.cache_clear()
    get_email_provider.cache_clear()
    get_contact_limiters.cache_clear()
    get_waitlist_limiters.cache_clear()
    get_turnstile_verifier.cache_clear()
    # Tutoring marketplace providers live in their own module (T06 onward); the
    # promise above is *all* cached singletons.
    from lemely.web.deps_tutoring import reset_tutoring_singletons

    reset_tutoring_singletons()
    # Billing providers (Paymob client, reconcile job) likewise; this also closes the
    # cached client's HTTP pool.
    from lemely.web.deps_billing import reset_billing_singletons

    reset_billing_singletons()
    # The public invite-preview limiters likewise.
    from lemely.web.deps_invites import reset_invite_singletons

    reset_invite_singletons()
