"""``/api/me`` DTOs — notification preferences (G-12, P3.6 chunk B).

Wire format for ``GET``/``PUT /api/me/notification-preferences``
(``lemely.web.routers.me``), available to every authenticated role. Field
names mirror :class:`~lemely.db.notification_prefs_repo.NotificationPreferencesRow`
one-for-one, camelCased.
"""

from __future__ import annotations

from datetime import time

from pydantic import Field

from lemely.web.schemas import ApiModel


class WeeklySummaryDTO(ApiModel):
    """One weekly summary email switch: a linked child's subject (lane L11)."""

    childId: str
    childName: str
    subjectCode: str
    subjectName: str
    enabled: bool


class WeeklySummaryUpdateDTO(ApiModel):
    """One weekly summary flip in a ``PUT``. The child must be linked to the caller."""

    childId: str
    subjectCode: str = Field(pattern=r"^\d{4}$")
    enabled: bool


class InstantEmailDTO(ApiModel):
    """One instant email switch for a parent (lane L11)."""

    kind: str
    label: str
    enabled: bool


class InstantEmailUpdateDTO(ApiModel):
    """One instant email flip in a ``PUT``. ``kind`` is validated by the router."""

    kind: str = Field(max_length=24)
    enabled: bool


class NotificationPreferencesDTO(ApiModel):
    """Full notification-preferences state — the ``GET`` response and ``PUT`` echo.

    One field per :class:`~lemely.db.models.enums.NotificationType` member,
    plus the quiet-hours pair. ``atRiskAlert`` is ``null`` for every role
    except teacher/parent (UI spec §G-12: "teacher/at-risk alerts (teacher
    and parent only)"); ``reviewWithdrawn`` is ``null`` for every role but
    teacher (Task 17, R10) — it fires only for a teacher whose review item a
    student's own deletion withdrew (Task 9's ``_notify_withdrawn_reviewers``
    never targets any other role). The eight tutoring toggles
    (``bookingRequest`` .. ``tutoringReport``) follow the same pattern, each
    non-null only for the roles SPEC ``docs/tutoring/SPEC.md`` §a.1 lists for
    it. ``lemely.web.routers.me`` decides the filtering for all of them; this
    DTO just carries the optional values. ``weeklySummaries`` and ``instantEmails`` are
    ``null`` for every role but parent (lane L11).
    """

    gradeReady: bool
    announcement: bool
    streakWarning: bool
    studyPlanReminder: bool
    atRiskAlert: bool | None = None
    reviewWithdrawn: bool | None = None
    bookingRequest: bool | None = None
    bookingUpdate: bool | None = None
    bookingNote: bool | None = None
    tutorAccess: bool | None = None
    tutorReview: bool | None = None
    tutorListing: bool | None = None
    parentLink: bool | None = None
    tutoringReport: bool | None = None
    quietHoursStart: time | None = None
    quietHoursEnd: time | None = None
    weeklySummaries: list[WeeklySummaryDTO] | None = None
    instantEmails: list[InstantEmailDTO] | None = None


class ProfileDTO(ApiModel):
    """Response for ``GET /api/me/profile`` (P3.7 chunk B).

    Backs the teacher-portal sidebar identity block, which previously
    hardcoded a name and department no field anywhere supplies. Every field
    is real: ``displayName``/``email`` mirror :class:`~lemely.db.models.users.User`
    one-for-one (never a token claim, which may be stale or absent);
    ``role`` is the platform role the caller's token already carries.
    ``displayName`` is nullable — :attr:`User.display_name` is nullable in
    the schema (a user who never set one) — and the caller must render that
    absence honestly (e.g. the email's local part, or the role), never a
    fabricated name.

    ``emailVerified`` is ``users.email_verified_at is not None`` and nothing
    more. D7.5's soft gate (:func:`~lemely.web.deps.require_verified_email`)
    reads that column to refuse ``POST /api/student/correct``, and until this
    field existed no route and no token claim published the fact, so the app
    could only discover it by being refused. A boolean rather than the
    timestamp on purpose: the client only ever asks the yes/no question, and
    publishing the date would invite a screen to render it as a user-facing
    fact that then has to be maintained as one.

    ``avatarUrl`` is a freshly-signed, time-limited URL derived from
    ``users.avatar_path`` (never the stored path itself, and never cached
    beyond the response TTL) — ``null`` when no avatar is set, and also
    ``null`` (never a 500) when storage cannot be reached to sign one: the
    sidebar this DTO backs must render *something* even when object storage is
    down, per :func:`~lemely.web.routers.me._avatar_url_for`.

    ``timezone``/``timezoneIsExplicit`` mirror ``users.timezone`` and
    ``users.timezone_is_explicit`` (push-delivery spec §3). ``timezone`` is
    ``null`` when never set; the client renders that as "follow this device"
    and never invents a name for the server-side default.

    ``phone`` / ``phoneMissing`` (UD-11): ``phone`` is the stored number in E.164, or ``null``
    when none is on file *or* the stored value does not validate (an older free-text entry);
    ``phoneMissing`` is exactly ``phone is None``. Every role is asked for one, and a payer
    without one cannot check out (422 ``phone_required``), so the client prompts on
    ``phoneMissing`` and saves with ``PUT /api/me/phone``.
    """

    displayName: str | None = None
    email: str
    role: str
    emailVerified: bool
    avatarUrl: str | None = None
    timezone: str | None = None
    timezoneIsExplicit: bool = False
    phone: str | None = None
    phoneMissing: bool = False


class NotificationPreferencesUpdateDTO(ApiModel):
    """Body for ``PUT /api/me/notification-preferences``. Every field is optional.

    A genuine partial update: a field omitted from the request body is left
    untouched server-side, which the router distinguishes from "explicitly
    supplied" via pydantic's ``model_fields_set``. This matters for
    ``atRiskAlert`` and the other role-gated toggles (omission is never an
    error, explicit provision by a disallowed role is) and for the quiet-hours
    pair (an explicit ``null`` clears that bound; omission leaves it as-is).
    """

    gradeReady: bool | None = None
    announcement: bool | None = None
    streakWarning: bool | None = None
    studyPlanReminder: bool | None = None
    atRiskAlert: bool | None = None
    reviewWithdrawn: bool | None = None
    bookingRequest: bool | None = None
    bookingUpdate: bool | None = None
    bookingNote: bool | None = None
    tutorAccess: bool | None = None
    tutorReview: bool | None = None
    tutorListing: bool | None = None
    parentLink: bool | None = None
    tutoringReport: bool | None = None
    quietHoursStart: time | None = None
    quietHoursEnd: time | None = None
    weeklySummaries: list[WeeklySummaryUpdateDTO] | None = Field(default=None, max_length=50)
    instantEmails: list[InstantEmailUpdateDTO] | None = Field(default=None, max_length=3)


class TimezoneUpdateDTO(ApiModel):
    """Body for ``PUT /api/me/timezone`` (push-delivery spec §3).

    ``timezone`` is an IANA name or ``null``; ``max_length=64`` matches the
    column. ``explicit`` says whether the *user* chose it: the settings picker
    sends ``true``, the app-boot auto-detect sends ``false``, and
    ``{"timezone": null, "explicit": false}`` is "follow this device" — the
    one body that clears an earlier choice. See the route for the full table.
    """

    timezone: str | None = Field(default=None, max_length=64)
    explicit: bool


class PhoneUpdateDTO(ApiModel):
    """Body for ``PUT /api/me/phone`` (UD-11).

    ``phone`` is typed ``str | None`` so a missing field is a 422 ``phone_required`` with the
    stable code rather than a pydantic "field required"; the route validates it (format only,
    no OTP) and stores E.164. Any international number is accepted; a number with no ``+``
    is read as Egyptian.
    """

    phone: str | None = None


class PhoneDTO(ApiModel):
    """Response for ``PUT /api/me/phone``: the stored number, in E.164."""

    phone: str
    phoneMissing: bool = False


class TimezoneDTO(ApiModel):
    """Response for ``PUT /api/me/timezone``: the stored state after the write.

    Echoes what is *stored*, not what was sent — a non-explicit write against
    a chosen zone changes nothing, and the response says so.
    """

    timezone: str | None
    timezoneIsExplicit: bool


__all__ = [
    "InstantEmailDTO",
    "InstantEmailUpdateDTO",
    "NotificationPreferencesDTO",
    "NotificationPreferencesUpdateDTO",
    "PhoneDTO",
    "PhoneUpdateDTO",
    "ProfileDTO",
    "TimezoneDTO",
    "TimezoneUpdateDTO",
    "WeeklySummaryDTO",
    "WeeklySummaryUpdateDTO",
]
