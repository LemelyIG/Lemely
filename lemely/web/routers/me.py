"""``/api/me`` endpoints — settings shared by every authenticated role.

Notification preferences (G-12, P3.6 chunk B) and the generic profile GET
are reachable by **any** authenticated role — that work is identical
whichever role the caller has. The student-onboarding routes added in P4.3
chunk B (D4.5) live in this same router, rather than a new file, because
they are still ``/api/me/*`` settings — but they are gated
``require_role(Role.student)`` since onboarding is a student-only concept
(a teacher/parent has no ``student_profiles`` row to view or edit).
"""

from __future__ import annotations

import uuid
from io import BytesIO
from typing import TYPE_CHECKING, Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from PIL import Image

from lemely.auth.mirror import UserMirror
from lemely.core.history import HistoryStoreProtocol
from lemely.core.phone import normalise_phone
from lemely.db.class_repo import ClassService
from lemely.db.device_repo import MAX_DEVICES, DeviceRegistry
from lemely.db.models.enums import Role, SessionMonth
from lemely.db.models.users import User
from lemely.db.notification_prefs_repo import (
    UNSET,
    NotificationPreferencesRow,
    NotificationPreferencesService,
    _UnsetType,
)
from lemely.db.parent_instant_email_repo import (
    DEFAULT_INSTANT_ENABLED,
    INSTANT_KINDS,
    ParentInstantEmailService,
)
from lemely.db.parent_repo import ParentLinkService
from lemely.db.parent_weekly_email_repo import ParentWeeklyEmailService
from lemely.db.student_profile_repo import (
    ConfidenceRatingRow,
    StudentProfileNotFoundError,
    StudentProfileRow,
    StudentProfileService,
    StudentProfileValidationError,
    SubjectEnrolmentRow,
)
from lemely.db.xp_repo import UserZoneReader
from lemely.io.storage import StorageBackend
from lemely.runtime.config import Settings
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_class_service,
    get_device_registry,
    get_history_store,
    get_notification_prefs_service,
    get_parent_instant_email_service,
    get_parent_link_service,
    get_parent_weekly_email_service,
    get_settings,
    get_storage_backend,
    get_student_profile_service,
    get_user_mirror,
    get_user_zone_reader,
    require_role,
)
from lemely.web.devices import to_device_dto
from lemely.web.phone_http import require_valid_phone
from lemely.web.schemas_devices import (
    DeviceListDTO,
    DeviceRevokedDTO,
)
from lemely.web.schemas_me import (
    InstantEmailDTO,
    InstantEmailUpdateDTO,
    NotificationPreferencesDTO,
    NotificationPreferencesUpdateDTO,
    PhoneDTO,
    PhoneUpdateDTO,
    ProfileDTO,
    TimezoneDTO,
    TimezoneUpdateDTO,
    WeeklySummaryDTO,
    WeeklySummaryUpdateDTO,
)
from lemely.web.schemas_student_profile import (
    ConfidenceRatingDTO,
    ConfidenceRatingsUpdateDTO,
    EnrolmentListRequestDTO,
    StudentProfileDTO,
    StudentProfileUpdateDTO,
    StudentProfileWithEnrolmentsDTO,
    SubjectEnrolmentDTO,
)
from lemely.web.upload_utils import check_upload_cap
from lemely.web.weekly_summaries import validate_weekly_updates, weekly_summary_dtos

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

router = APIRouter(prefix="/api/me")
log = structlog.get_logger(__name__)

# Avatar content types this build accepts, mapped to the extension the stored
# object path carries — derived from the *sniffed* content type, never the
# caller-supplied filename (mirrors ``lemely.web.upload_utils.safe_upload_name``'s
# refusal to trust client-controlled names for anything but display).
_AVATAR_CONTENT_TYPES: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
}

# The Pillow-reported format each declared content type must actually sniff
# as — a mismatch (e.g. real GIF bytes declared ``image/png``) is rejected
# even though it decodes cleanly: it would otherwise be stored under an
# extension that lies about what the bytes are.
_AVATAR_PIL_FORMATS: dict[str, str] = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WEBP",
}

# G-12: "teacher/at-risk alerts (teacher and parent only)". Every other role's
# GET has the field forced to null, and a PUT that supplies it (true or
# false) is rejected outright rather than silently ignored.
_AT_RISK_ALERT_ROLES = frozenset({Role.teacher.value, Role.parent.value})

# Task 17, R10: review_withdrawn fires only for a teacher (Task 9's
# `_notify_withdrawn_reviewers` never targets any other role), so it gets the
# same null-on-GET / 422-on-disallowed-PUT treatment as atRiskAlert above,
# narrowed to the one role it actually applies to.
_REVIEW_WITHDRAWN_ROLES = frozenset({Role.teacher.value})

# The eight tutoring toggles (SPEC docs/tutoring/SPEC.md §a.1 role table, PLAN
# rev 2 P4) get the same null-on-GET / 422-on-disallowed-PUT treatment. Each
# set is exactly the roles SPEC §b.4 sends that notification type to; gating is
# by role, not by owning a tutor profile, so every teacher sees the teacher
# toggles. school_admin gets none of the eight.
_BOOKING_REQUEST_ROLES = frozenset({Role.teacher.value})
_BOOKING_UPDATE_ROLES = frozenset({Role.student.value, Role.parent.value, Role.teacher.value})
_BOOKING_NOTE_ROLES = frozenset({Role.student.value, Role.parent.value, Role.teacher.value})
_TUTOR_ACCESS_ROLES = frozenset({Role.student.value, Role.parent.value, Role.teacher.value})
_TUTOR_REVIEW_ROLES = frozenset({Role.student.value, Role.teacher.value})
_TUTOR_LISTING_ROLES = frozenset({Role.teacher.value})
_PARENT_LINK_ROLES = frozenset({Role.parent.value})
_TUTORING_REPORT_ROLES = frozenset({Role.platform_admin.value})

# DTO field -> the roles that may see and set it, for the PUT refusal loop.
_TUTORING_TOGGLE_ROLES: tuple[tuple[str, frozenset[str]], ...] = (
    ("bookingRequest", _BOOKING_REQUEST_ROLES),
    ("bookingUpdate", _BOOKING_UPDATE_ROLES),
    ("bookingNote", _BOOKING_NOTE_ROLES),
    ("tutorAccess", _TUTOR_ACCESS_ROLES),
    ("tutorReview", _TUTOR_REVIEW_ROLES),
    ("tutorListing", _TUTOR_LISTING_ROLES),
    ("parentLink", _PARENT_LINK_ROLES),
    ("tutoringReport", _TUTORING_REPORT_ROLES),
)

# Lane L11: weekly summary emails belong to the parent alone. Every other
# role's GET has the field null, and a PUT that supplies it is a 422.
_WEEKLY_SUMMARY_ROLES = frozenset({Role.parent.value})


class _WeeklyDeps:
    """The services the weekly-summary helpers need, resolved once per request."""

    def __init__(
        self,
        links: Annotated[ParentLinkService, Depends(get_parent_link_service)],
        classes: Annotated[ClassService, Depends(get_class_service)],
        profiles: Annotated[StudentProfileService, Depends(get_student_profile_service)],
        history: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
        flags: Annotated[ParentWeeklyEmailService, Depends(get_parent_weekly_email_service)],
    ) -> None:
        self._links = links
        self._classes = classes
        self._profiles = profiles
        self._history = history
        self._flags = flags

    def rows(self, parent_id: str) -> list[WeeklySummaryDTO]:
        return weekly_summary_dtos(
            parent_id,
            links=self._links,
            classes=self._classes,
            profiles=self._profiles,
            history=self._history,
            flags=self._flags,
        )

    def validate(
        self, parent_id: str, updates: list[WeeklySummaryUpdateDTO]
    ) -> list[tuple[uuid.UUID, str, bool]]:
        """Check the updates (422/403) without writing anything."""
        return validate_weekly_updates(
            parent_id,
            updates,
            links=self._links,
            classes=self._classes,
            profiles=self._profiles,
            history=self._history,
        )

    def store(
        self,
        parent_id: str,
        checked: list[tuple[uuid.UUID, str, bool]],
        *,
        session: Session,
    ) -> None:
        self._flags.set_flags(parent_id, checked, session=session)


_INSTANT_EMAIL_ROLES = frozenset({Role.parent.value})
_INSTANT_LABELS = {
    "paper_marked": "A new paper is marked",
    "teacher_message": "A message from a teacher",
    "look_at": "Something to look at",
}


def _instant_rows(parent_id: str, flags: ParentInstantEmailService) -> list[InstantEmailDTO]:
    stored = flags.flags_for(parent_id)
    return [
        InstantEmailDTO(
            kind=kind,
            label=_INSTANT_LABELS[kind],
            enabled=stored.get(kind, DEFAULT_INSTANT_ENABLED),
        )
        for kind in INSTANT_KINDS
    ]


def _checked_instant(updates: list[InstantEmailUpdateDTO]) -> list[tuple[str, bool]]:
    """Validate every kind before any write; an unknown kind is a 422."""
    for item in updates:
        if item.kind not in INSTANT_KINDS:
            raise HTTPException(status_code=422, detail=f"Unknown instant email kind: {item.kind}.")
    return [(item.kind, item.enabled) for item in updates]


def _with_weekly(
    dto: NotificationPreferencesDTO,
    auth: AuthContext,
    deps: _WeeklyDeps,
    instant: ParentInstantEmailService,
) -> NotificationPreferencesDTO:
    """Fill the parent-only fields; every other role keeps ``null``."""
    if auth.role not in _WEEKLY_SUMMARY_ROLES:
        return dto
    return dto.model_copy(
        update={
            "weeklySummaries": deps.rows(auth.user_id),
            "instantEmails": _instant_rows(auth.user_id, instant),
        }
    )


def _to_dto(row: NotificationPreferencesRow, *, role: str) -> NotificationPreferencesDTO:
    """Convert a preferences row to its DTO, nulling every role-gated toggle by role."""
    return NotificationPreferencesDTO(
        gradeReady=row.grade_ready,
        announcement=row.announcement,
        streakWarning=row.streak_warning,
        studyPlanReminder=row.study_plan_reminder,
        atRiskAlert=row.at_risk_alert if role in _AT_RISK_ALERT_ROLES else None,
        reviewWithdrawn=row.review_withdrawn if role in _REVIEW_WITHDRAWN_ROLES else None,
        bookingRequest=row.booking_request if role in _BOOKING_REQUEST_ROLES else None,
        bookingUpdate=row.booking_update if role in _BOOKING_UPDATE_ROLES else None,
        bookingNote=row.booking_note if role in _BOOKING_NOTE_ROLES else None,
        tutorAccess=row.tutor_access if role in _TUTOR_ACCESS_ROLES else None,
        tutorReview=row.tutor_review if role in _TUTOR_REVIEW_ROLES else None,
        tutorListing=row.tutor_listing if role in _TUTOR_LISTING_ROLES else None,
        parentLink=row.parent_link if role in _PARENT_LINK_ROLES else None,
        tutoringReport=row.tutoring_report if role in _TUTORING_REPORT_ROLES else None,
        quietHoursStart=row.quiet_hours_start,
        quietHoursEnd=row.quiet_hours_end,
    )


@router.get("/notification-preferences", response_model=NotificationPreferencesDTO)
def get_notification_preferences(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    service: Annotated[NotificationPreferencesService, Depends(get_notification_prefs_service)],
    weekly: Annotated[_WeeklyDeps, Depends()],
    instant: Annotated[ParentInstantEmailService, Depends(get_parent_instant_email_service)],
) -> NotificationPreferencesDTO:
    """Return the authenticated caller's notification preferences.

    Gated only by ``get_auth_context`` (any authenticated role) rather than
    ``require_role`` — the read is identical for every role, only
    ``atRiskAlert``'s visibility differs. Identity is always ``auth.user_id``,
    never a caller-supplied id (D1.6). A caller with no stored row reads as
    all-defaults; this never creates one.
    """
    row = service.get(auth.user_id)
    return _with_weekly(_to_dto(row, role=auth.role), auth, weekly, instant)


def _required_bool(value: bool | None, *, field: str) -> bool:
    """Narrow an optional DTO bool to a concrete ``bool``.

    The DTO field type is ``bool | None`` only so ``model_fields_set`` can
    tell "omitted" apart from "sent"; once a field is known to have been
    sent, an explicit ``null`` is invalid input (every toggle column is
    ``NOT NULL``), not a "clear this field" instruction — unlike the
    quiet-hours pair, which legitimately clears via ``null``.
    """
    if value is None:
        raise HTTPException(status_code=422, detail=f"{field} cannot be null.")
    return value


@router.put("/notification-preferences", response_model=NotificationPreferencesDTO)
def put_notification_preferences(
    payload: NotificationPreferencesUpdateDTO,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    service: Annotated[NotificationPreferencesService, Depends(get_notification_prefs_service)],
    weekly: Annotated[_WeeklyDeps, Depends()],
    instant: Annotated[ParentInstantEmailService, Depends(get_parent_instant_email_service)],
) -> NotificationPreferencesDTO:
    """Partially update the authenticated caller's notification preferences.

    Only fields present in the request body are changed — an omitted field is
    left as-is; an explicit ``null`` on the quiet-hours pair clears that
    bound (``payload.model_fields_set`` is how "omitted" and "explicitly
    sent" are told apart). ``atRiskAlert`` is teacher/parent only (G-12),
    ``reviewWithdrawn`` is teacher only (R10), and each tutoring toggle is
    limited to its SPEC §a.1 roles: a role supplying a field it may not set at
    all — ``true`` or ``false`` — is a 422, never silently dropped. Setting
    exactly one of the quiet-hours pair is also a 422 (enforced by the
    service). ``weeklySummaries`` (parent only, lane L11) is validated in full
    before any write and stored only once the toggle row is accepted.
    """
    provided = payload.model_fields_set
    if "atRiskAlert" in provided and auth.role not in _AT_RISK_ALERT_ROLES:
        raise HTTPException(
            status_code=422,
            detail="atRiskAlert is only settable for the teacher and parent roles.",
        )
    if "reviewWithdrawn" in provided and auth.role not in _REVIEW_WITHDRAWN_ROLES:
        raise HTTPException(
            status_code=422,
            detail="reviewWithdrawn is only settable for the teacher role.",
        )
    for field, roles in _TUTORING_TOGGLE_ROLES:
        if field in provided and auth.role not in roles:
            raise HTTPException(
                status_code=422,
                detail=f"{field} is not settable for the {auth.role} role.",
            )
    if "weeklySummaries" in provided and auth.role not in _WEEKLY_SUMMARY_ROLES:
        raise HTTPException(
            status_code=422,
            detail="weeklySummaries is only settable for the parent role.",
        )
    if "instantEmails" in provided and auth.role not in _INSTANT_EMAIL_ROLES:
        raise HTTPException(
            status_code=422,
            detail="instantEmails is only settable for the parent role.",
        )
    checked_instant = (
        _checked_instant(payload.instantEmails or []) if "instantEmails" in provided else None
    )
    # Atomic: every flag is validated before any write, and the preference row, the weekly flags
    # and the instant flags are written in ONE transaction, so a 422 from ``service.set`` or a
    # failure in any later write leaves nothing behind.
    checked_weekly = (
        weekly.validate(auth.user_id, payload.weeklySummaries or [])
        if "weeklySummaries" in provided
        else None
    )

    with service.transaction() as session:
        try:
            row = service.set(
                auth.user_id,
                grade_ready=(
                    _required_bool(payload.gradeReady, field="gradeReady")
                    if "gradeReady" in provided
                    else UNSET
                ),
                announcement=(
                    _required_bool(payload.announcement, field="announcement")
                    if "announcement" in provided
                    else UNSET
                ),
                streak_warning=(
                    _required_bool(payload.streakWarning, field="streakWarning")
                    if "streakWarning" in provided
                    else UNSET
                ),
                study_plan_reminder=(
                    _required_bool(payload.studyPlanReminder, field="studyPlanReminder")
                    if "studyPlanReminder" in provided
                    else UNSET
                ),
                at_risk_alert=(
                    _required_bool(payload.atRiskAlert, field="atRiskAlert")
                    if "atRiskAlert" in provided
                    else UNSET
                ),
                review_withdrawn=(
                    _required_bool(payload.reviewWithdrawn, field="reviewWithdrawn")
                    if "reviewWithdrawn" in provided
                    else UNSET
                ),
                booking_request=(
                    _required_bool(payload.bookingRequest, field="bookingRequest")
                    if "bookingRequest" in provided
                    else UNSET
                ),
                booking_update=(
                    _required_bool(payload.bookingUpdate, field="bookingUpdate")
                    if "bookingUpdate" in provided
                    else UNSET
                ),
                booking_note=(
                    _required_bool(payload.bookingNote, field="bookingNote")
                    if "bookingNote" in provided
                    else UNSET
                ),
                tutor_access=(
                    _required_bool(payload.tutorAccess, field="tutorAccess")
                    if "tutorAccess" in provided
                    else UNSET
                ),
                tutor_review=(
                    _required_bool(payload.tutorReview, field="tutorReview")
                    if "tutorReview" in provided
                    else UNSET
                ),
                tutor_listing=(
                    _required_bool(payload.tutorListing, field="tutorListing")
                    if "tutorListing" in provided
                    else UNSET
                ),
                parent_link=(
                    _required_bool(payload.parentLink, field="parentLink")
                    if "parentLink" in provided
                    else UNSET
                ),
                tutoring_report=(
                    _required_bool(payload.tutoringReport, field="tutoringReport")
                    if "tutoringReport" in provided
                    else UNSET
                ),
                quiet_hours_start=payload.quietHoursStart
                if "quietHoursStart" in provided
                else UNSET,
                quiet_hours_end=payload.quietHoursEnd if "quietHoursEnd" in provided else UNSET,
                session=session,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if checked_weekly is not None:
            weekly.store(auth.user_id, checked_weekly, session=session)
        for kind, enabled in checked_instant or []:
            instant.set_flag(auth.user_id, kind, enabled, session=session)
    return _with_weekly(_to_dto(row, role=auth.role), auth, weekly, instant)


def _require_user_id(auth: AuthContext) -> uuid.UUID:
    """Parse ``auth.user_id`` (the token ``sub``) as a UUID, or raise 422.

    Shared by every ``/api/me/profile`` and ``/api/me/avatar`` route — should
    not occur against a real token, but the mirror lookup requires a real
    :class:`uuid.UUID`, not the bare string :class:`AuthContext` carries.
    """
    try:
        return uuid.UUID(auth.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Malformed user id.") from exc


def _avatar_url_for(user: User, settings: Settings, storage: StorageBackend) -> str | None:
    """Sign a fresh, time-limited URL for ``user``'s avatar, or ``None``.

    ``None`` both when no avatar is set (``avatar_path is None``) and when
    storage cannot be reached to sign one — the profile read (and the sidebar
    it backs) must never 500 just because object storage is unavailable.

    Catches ``Exception`` broadly rather than just
    :class:`~lemely.runtime.errors.ExternalServiceError`: a misconfigured
    Supabase service-role key raises :class:`~lemely.runtime.errors.AuthError`,
    and a misconfigured GCS credential can raise a plain google-auth error —
    neither is this helper's caller's problem, since its whole contract is
    "never fail the profile read".
    """
    if user.avatar_path is None:
        return None
    try:
        return storage.create_signed_url(
            settings.storage.avatar_bucket,
            user.avatar_path,
            settings.storage.signed_url_ttl_seconds,
        )
    except Exception as exc:  # this helper's contract is "never fail the profile read".
        log.warning("avatar_signed_url_failed", user_id=str(user.id), error=str(exc))
        return None


def _delete_avatar_object(storage: StorageBackend, settings: Settings, object_path: str) -> None:
    """Best-effort removal of one avatar object; never raises.

    The user-visible contract of ``DELETE /api/me/avatar`` is that the profile
    picture is gone, and that is decided by the ``users.avatar_path`` pointer,
    which is cleared in the database whether or not the object store answers.
    So a storage failure here is logged and swallowed rather than 500ing a
    delete that already succeeded from the caller's point of view — the worst
    case is one orphaned object nothing references.

    Catches ``Exception`` for the same reason :func:`_avatar_url_for` does: as
    well as :class:`~lemely.runtime.errors.ExternalServiceError`, a missing
    Supabase service-role key raises
    :class:`~lemely.runtime.errors.AuthError` and a misconfigured GCS
    credential raises a plain google-auth error.
    :class:`~lemely.io.storage.StorageObjectNotFoundError` is included
    deliberately: an already-absent object is the desired end state.
    """
    try:
        storage.delete(settings.storage.avatar_bucket, object_path)
    except Exception as exc:  # a delete that already succeeded must not 500.
        log.warning("avatar_object_delete_failed", object_path=object_path, error=str(exc))


def _profile_dto(user: User, settings: Settings, storage: StorageBackend) -> ProfileDTO:
    """Build the ``ProfileDTO`` every ``/api/me/profile``-family route returns."""
    phone = normalise_phone(user.phone)
    return ProfileDTO(
        displayName=user.display_name,
        email=user.email,
        role=user.role.value,
        emailVerified=user.email_verified_at is not None,
        avatarUrl=_avatar_url_for(user, settings, storage),
        timezone=user.timezone,
        timezoneIsExplicit=user.timezone_is_explicit,
        phone=phone,
        phoneMissing=phone is None,
    )


@router.get("/profile", response_model=ProfileDTO)
def get_profile(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    settings: Annotated[Settings, Depends(get_settings)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> ProfileDTO:
    """Return the authenticated caller's real identity (P3.7 chunk B).

    Backs the teacher-portal sidebar, which previously hardcoded a name and
    department ("Mr H. Sabry / Physics dept · CAIE") with no data source at
    all. Gated only by ``get_auth_context`` (any authenticated role), same as
    ``get_notification_preferences`` — the lookup is identical whichever role
    the caller has. Identity is always ``auth.user_id`` (the token ``sub``),
    never a caller-supplied id (D1.6).

    ``displayName`` is read from the mirrored ``public.users`` row, not the
    token's ``email`` claim — the token claim can be stale or absent, and a
    display name has no token claim at all. It is returned exactly as stored,
    including ``None`` (:attr:`~lemely.db.models.users.User.display_name` is
    nullable): the caller renders that absence honestly rather than the route
    inventing a fallback name.

    A malformed (non-UUID) ``user_id`` is a clean 422 — should not occur
    against a real token, but the mirror lookup requires a real
    :class:`uuid.UUID`, not the bare string ``AuthContext.user_id`` carries.
    A user id that decodes but matches no mirrored row (should not occur for
    a token that validated against the same mirror) is a 404 rather than a
    500 or a fabricated profile.
    """
    user_id = _require_user_id(auth)
    user = mirror.get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No profile found for this account.")
    return _profile_dto(user, settings, storage)


# ---------------------------------------------------------------------------
# Avatar (profile picture): any authenticated role.
# ---------------------------------------------------------------------------


@router.post("/avatar", response_model=ProfileDTO)
async def upload_avatar(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    settings: Annotated[Settings, Depends(get_settings)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    image: Annotated[UploadFile, File()],
) -> ProfileDTO:
    """Set the authenticated caller's profile picture (every role, like ``get_profile``).

    Accepts only ``image/png``, ``image/jpeg``, or ``image/webp`` by the
    upload's declared content type (415 otherwise), caps the body at
    ``settings.storage.avatar_max_bytes`` (413 over), and confirms the bytes
    actually decode as an image with Pillow (422 on failure) — a client that
    lies about the content type does not get to write an arbitrary blob into
    the avatars bucket under an image content type. An image that decodes
    cleanly but sniffs as a *different* format than the declared content type
    (e.g. real GIF bytes declared ``image/png``) is also rejected (415),
    rather than stored under an extension that lies about the bytes. An
    image whose declared dimensions are absurdly large for its byte size —
    Pillow's decompression-bomb guard — is a 422, not an unhandled 500: unlike
    a plain corrupt/truncated file (``OSError``/``ValueError``), Pillow raises
    :class:`PIL.Image.DecompressionBombError` for that case, which subclasses
    ``Exception`` directly rather than either of those. The object path is
    server-generated (``{user_id}/{uuid4().hex}.{ext}``, inside the avatars
    bucket), never derived from the client's filename, and namespaced by the
    caller's own id so one account can never overwrite another's avatar.

    Returns the same :class:`ProfileDTO` shape as ``GET /api/me/profile`` so
    the client can replace its cached profile with the response body directly.
    """
    content_type = image.content_type or ""
    ext = _AVATAR_CONTENT_TYPES.get(content_type)
    if ext is None:
        raise HTTPException(
            status_code=415,
            detail="Only PNG, JPEG, or WEBP images are accepted.",
        )

    data = await image.read()
    check_upload_cap(data, max_bytes=settings.storage.avatar_max_bytes, content_type=content_type)

    try:
        with Image.open(BytesIO(data)) as img:
            sniffed_format = img.format
            img.verify()
    except Image.DecompressionBombError as exc:
        raise HTTPException(status_code=422, detail="Image dimensions are too large.") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Upload is not a valid image.") from exc

    if sniffed_format != _AVATAR_PIL_FORMATS[content_type]:
        raise HTTPException(
            status_code=415,
            detail="Image content does not match its declared content type.",
        )

    user_id = _require_user_id(auth)
    object_path = f"{user_id}/{uuid.uuid4().hex}.{ext}"
    storage.upload(settings.storage.avatar_bucket, object_path, data, image.content_type)
    mirror.set_avatar_path(user_id, object_path)

    user = mirror.get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No profile found for this account.")
    return _profile_dto(user, settings, storage)


@router.delete("/avatar", response_model=ProfileDTO)
def delete_avatar(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    settings: Annotated[Settings, Depends(get_settings)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> ProfileDTO:
    """Clear the authenticated caller's profile picture, object included.

    Clears the ``users.avatar_path`` pointer **and** removes the object from
    the avatars bucket. Earlier builds only cleared the pointer, because
    :class:`~lemely.io.storage.StorageBackend` had no delete operation — which
    left every deleted avatar sitting in the bucket forever, paid for and
    never referenced again. The pointer is cleared first and the object
    removed after, via :func:`_delete_avatar_object`: that order means a
    storage outage can only ever leave an orphaned object, never a profile
    still pointing at an object that is already gone.
    """
    user_id = _require_user_id(auth)
    previous = mirror.get_by_id(user_id)
    if previous is None:
        raise HTTPException(status_code=404, detail="No profile found for this account.")
    previous_path = previous.avatar_path

    mirror.set_avatar_path(user_id, None)
    if previous_path is not None:
        _delete_avatar_object(storage, settings, previous_path)

    # Re-read rather than reusing `previous`: that instance still carries the
    # pre-delete `avatar_path`, so the DTO built from it would sign a URL for
    # the object this route just removed.
    user = mirror.get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No profile found for this account.")
    return _profile_dto(user, settings, storage)


# ---------------------------------------------------------------------------
# Time zone: any authenticated role (push-delivery spec §3).
# ---------------------------------------------------------------------------


def _validate_zone_name(name: str) -> None:
    """422 unless ``name`` resolves through :class:`ZoneInfo`.

    An unvalidated string would be stored once and then degrade to the launch
    zone on every read forever (``resolve_zone`` never raises), which looks
    exactly like the feature silently not working. Length is the DTO's job.
    """
    if not name.strip():
        raise HTTPException(status_code=422, detail="timezone must be an IANA zone name.")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise HTTPException(
            status_code=422, detail=f"Unknown time zone: {name!r}. Use an IANA name."
        ) from exc


@router.put("/timezone", response_model=TimezoneDTO)
def put_timezone(
    payload: TimezoneUpdateDTO,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
    zones: Annotated[UserZoneReader, Depends(get_user_zone_reader)],
) -> TimezoneDTO:
    """Set the caller's civil-time zone, or let the device decide it.

    On the ``me`` router rather than ``student-profile`` because a zone
    applies to every role: a teacher and a parent both receive
    ``at_risk_alert`` and both have quiet hours.

    Three bodies mean three things:

    * ``{"timezone": "Z", "explicit": true}`` — the settings picker. Stored,
      and marked as the user's choice.
    * ``{"timezone": "Z", "explicit": false}`` — the app-boot auto-detect.
      Stored **only while no choice is on record**; otherwise ignored, so
      opening the app on a plane never undoes a deliberate choice.
    * ``{"timezone": null, "explicit": false}`` — "follow this device".
      Clears the choice; the client then sends its device zone, which the
      second rule now accepts.

    ``{"timezone": null, "explicit": true}`` is a 422 (nothing to choose), as
    is any name ``ZoneInfo`` cannot resolve or one over 64 characters. The
    response is the *stored* state, which for an ignored auto-detect write is
    the earlier choice, unchanged.

    The zone reader's memo for this user is dropped after the write so the
    next award or notification reads the new zone rather than a stale one.
    """
    if payload.timezone is None and payload.explicit:
        raise HTTPException(status_code=422, detail="An explicit time zone cannot be null.")
    if payload.timezone is not None:
        _validate_zone_name(payload.timezone)

    user_id = _require_user_id(auth)
    mirror.set_timezone(user_id, payload.timezone, explicit=payload.explicit)
    zones.forget(user_id)

    user = mirror.get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="No profile found for this account.")
    return TimezoneDTO(timezone=user.timezone, timezoneIsExplicit=user.timezone_is_explicit)


# ---------------------------------------------------------------------------
# Phone: any authenticated role (UD-11).
# ---------------------------------------------------------------------------


@router.put("/phone", response_model=PhoneDTO)
def put_phone(
    payload: PhoneUpdateDTO,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
) -> PhoneDTO:
    """Add or change the caller's phone number (every role, UD-11).

    Sign-up now requires a phone, but accounts made before that, and the ones an admin
    provisions (seat invites, school admins), have none: ``GET /api/me/profile`` reports
    ``phoneMissing`` for them and the client prompts, saving here. The same route changes a
    number later.

    The value goes through :func:`lemely.core.phone.validate_phone`, the one validator
    sign-up and checkout use: format only, no OTP, international numbers accepted, a number
    without ``+`` read as Egyptian, stored as E.164. A missing or malformed value is a **422**
    ``{"code": "phone_required" | "phone_invalid", "message": ...}``. Identity is always the
    token ``sub``. The response is the stored number.
    """
    phone = require_valid_phone(payload.phone)
    user_id = _require_user_id(auth)
    if mirror.get_by_id(user_id) is None:
        raise HTTPException(status_code=404, detail="No profile found for this account.")
    mirror.set_phone(user_id, phone)
    return PhoneDTO(phone=phone)


# ---------------------------------------------------------------------------
# Student onboarding profile (P4.3 chunk B, D4.5)
# ---------------------------------------------------------------------------


def _profile_to_dto(row: StudentProfileRow) -> StudentProfileDTO:
    return StudentProfileDTO(
        qualificationLevel=row.qualification_level.value if row.qualification_level else None,
        gradeLevel=row.grade_level,
        schoolName=row.school_name,
        hasExternalLessons=row.has_external_lessons,
        weeklyStudyHours=row.weekly_study_hours,
        examLocation=row.exam_location,
        examZone=row.exam_zone,
        onboardingCompletedAt=row.onboarding_completed_at,
        leaderboardOptOut=row.leaderboard_opt_out,
    )


def _rating_to_dto(row: ConfidenceRatingRow) -> ConfidenceRatingDTO:
    return ConfidenceRatingDTO(topic=row.topic, rating=row.rating)


def _enrolment_to_dto(
    row: SubjectEnrolmentRow, ratings: list[ConfidenceRatingRow]
) -> SubjectEnrolmentDTO:
    return SubjectEnrolmentDTO(
        subjectCode=row.subject_code,
        qualificationLevel=row.qualification_level.value if row.qualification_level else None,
        targetGrade=row.target_grade,
        sessionMonth=row.session_month.value if row.session_month else None,
        sessionYear=row.session_year,
        papers=list(row.papers),
        confidenceRatings=[_rating_to_dto(r) for r in ratings],
    )


def _session_month_from_dto(value: str | None) -> SessionMonth | None:
    if value is None:
        return None
    try:
        return SessionMonth(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Unknown session month: {value!r}") from exc


@router.get("/student-profile", response_model=StudentProfileWithEnrolmentsDTO)
def get_student_profile(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> StudentProfileWithEnrolmentsDTO:
    """Return the caller's onboarding profile plus every subject enrolment.

    Deliberately uses :meth:`~StudentProfileService.get_or_create_profile`
    (a write on a GET) rather than a read-only variant: unlike
    ``get_notification_preferences`` (an absent row reads honestly as "every
    type enabled"), an onboarding profile screen needs a real row to PATCH
    against and to attach enrolments to — there is no meaningful
    "all-defaults" onboarding state to render instead. Identity is always
    ``auth.user_id``, never a caller-supplied id — there is no student-id
    path parameter on this router, so cross-student access is structurally
    impossible, not just permission-checked.
    """
    profile = service.get_or_create_profile(auth.user_id)
    enrolments = service.list_enrolments(auth.user_id)
    dtos = [
        _enrolment_to_dto(
            enrolment, service.list_confidence_ratings(auth.user_id, enrolment.subject_code)
        )
        for enrolment in enrolments
    ]
    return StudentProfileWithEnrolmentsDTO(profile=_profile_to_dto(profile), enrolments=dtos)


@router.patch("/student-profile", response_model=StudentProfileDTO)
def patch_student_profile(
    payload: StudentProfileUpdateDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> StudentProfileDTO:
    """Partially update the caller's onboarding profile scalar fields.

    Only fields present in the request body are changed (``payload.model_fields_set``,
    the same mechanism ``put_notification_preferences`` uses); an omitted
    field is left as-is, an explicit ``null`` clears it (every field here is
    skippable per S-02) -- except ``leaderboardOptOut``, which is not
    nullable on the model (D5.1 §9): an explicit ``null`` for it is a 422,
    not a silent no-op or a coerced ``False``. ``examLocation`` is the same:
    never null, and an unknown location is a 422. It sets the zone too;
    ``examZone`` is derived and is not accepted as input.
    """
    provided = payload.model_fields_set
    leaderboard_opt_out: bool | _UnsetType = UNSET
    if "leaderboardOptOut" in provided:
        if payload.leaderboardOptOut is None:
            raise HTTPException(
                status_code=422,
                detail="leaderboardOptOut cannot be null; omit it to leave unchanged",
            )
        leaderboard_opt_out = payload.leaderboardOptOut
    exam_location: str | _UnsetType = UNSET
    if "examLocation" in provided:
        if payload.examLocation is None:
            raise HTTPException(
                status_code=422,
                detail="examLocation cannot be null; omit it to leave unchanged",
            )
        exam_location = payload.examLocation
    try:
        row = service.update_profile(
            auth.user_id,
            qualification_level=(
                payload.qualificationLevel if "qualificationLevel" in provided else UNSET
            ),
            grade_level=payload.gradeLevel if "gradeLevel" in provided else UNSET,
            school_name=payload.schoolName if "schoolName" in provided else UNSET,
            has_external_lessons=(
                payload.hasExternalLessons if "hasExternalLessons" in provided else UNSET
            ),
            weekly_study_hours=(
                payload.weeklyStudyHours if "weeklyStudyHours" in provided else UNSET
            ),
            leaderboard_opt_out=leaderboard_opt_out,
            exam_location=exam_location,
        )
    except StudentProfileValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _profile_to_dto(row)


@router.put("/student-profile/enrolments", response_model=list[SubjectEnrolmentDTO])
def put_student_profile_enrolments(
    payload: EnrolmentListRequestDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> list[SubjectEnrolmentDTO]:
    """Upsert every enrolment in the request body. Enrolments not mentioned are untouched.

    This is an upsert-each-item operation, not a full-replace-the-set
    operation: the UI spec's onboarding screen submits whichever subjects
    the student is editing, and a full-replace semantic would silently
    delete any subject's enrolment (and, cascading, its confidence ratings)
    the moment a client's payload merely omitted it — the exact failure mode
    ``delete_enrolment`` requires an explicit, separate call for. Within one
    enrolment object, every field is the full desired state for that
    subject (not a patch) — an explicit ``null`` on ``qualificationLevel``/
    ``targetGrade``/``sessionMonth``/``sessionYear`` clears it.
    """
    results: list[SubjectEnrolmentDTO] = []
    try:
        for item in payload.enrolments:
            enrolment = service.upsert_enrolment(
                auth.user_id,
                item.subjectCode,
                target_grade=item.targetGrade,
                session_month=_session_month_from_dto(item.sessionMonth),
                session_year=item.sessionYear,
                qualification_level=item.qualificationLevel,
            )
            enrolment = service.set_enrolment_papers(
                auth.user_id, item.subjectCode, item.papers or []
            )
            ratings = service.list_confidence_ratings(auth.user_id, item.subjectCode)
            results.append(_enrolment_to_dto(enrolment, ratings))
    except StudentProfileValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return results


@router.put(
    "/student-profile/enrolments/{subject_code}/confidence-ratings",
    response_model=list[ConfidenceRatingDTO],
)
def put_student_profile_confidence_ratings(
    subject_code: str,
    payload: ConfidenceRatingsUpdateDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> list[ConfidenceRatingDTO]:
    """Full-replace the topic->rating map for one subject's enrolment.

    404 if the caller has no enrolment for ``subject_code`` — ratings hang
    off an enrolment by FK, so there is nothing to rate until the subject is
    enrolled.
    """
    try:
        rows = service.set_confidence_ratings(auth.user_id, subject_code, payload.ratings)
    except StudentProfileValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StudentProfileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return [_rating_to_dto(r) for r in rows]


@router.post("/student-profile/complete-onboarding", response_model=StudentProfileDTO)
def post_complete_onboarding(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> StudentProfileDTO:
    """Mark the caller's onboarding as complete (``onboarding_completed_at = now``)."""
    row = service.mark_onboarding_complete(auth.user_id)
    return _profile_to_dto(row)


# -- Devices (G-11) --------------------------------------------------------
#
# Role-agnostic, like the notification preferences above: every role signs in on
# a device and every role is subject to the same 3-device limit (D1.11). The
# caller's own id is always the token's ``sub`` — no route here takes a user id,
# so one account cannot read or revoke another's sessions.


@router.get("/devices", response_model=DeviceListDTO)
def list_devices(
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    devices: Annotated[DeviceRegistry, Depends(get_device_registry)],
) -> DeviceListDTO:
    """List the caller's signed-in devices, most recently active first."""
    rows = devices.active_devices(auth.user_id)
    return DeviceListDTO(
        devices=[to_device_dto(row, current_session_id=auth.session_id) for row in rows],
        maxDevices=MAX_DEVICES,
    )


@router.delete("/devices/{device_id}", response_model=DeviceRevokedDTO)
def revoke_device(
    device_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    devices: Annotated[DeviceRegistry, Depends(get_device_registry)],
) -> DeviceRevokedDTO:
    """Sign one of the caller's devices out (idempotent).

    A device id that does not exist, is already revoked, or belongs to another
    account all answer ``removed: false`` rather than a 404 — otherwise the route
    would report whether an id exists on somebody else's account. A malformed id
    is the same answer for the same reason. Revoking the caller's **own** device
    is allowed and is simply "sign out this browser": the liveness check in
    :func:`~lemely.web.deps.get_auth_context` turns the very next request into a
    401 with no special case here, and ``wasCurrent`` tells the client to stop
    using the token now instead of discovering it then.
    """
    was_current = auth.session_id is not None and device_id == auth.session_id
    try:
        removed = devices.revoke(auth.user_id, device_id)
    except ValueError:
        removed = False
    return DeviceRevokedDTO(removed=removed, wasCurrent=was_current and removed)


__all__ = ["router"]
