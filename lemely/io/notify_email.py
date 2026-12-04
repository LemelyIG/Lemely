"""Transactional email for the tutoring marketplace: templates, schemas and providers.

SPEC ``docs/tutoring/SPEC.md`` §b.4 (email delivery), THREAT-MODEL SC-6 (an honest mock) and
SC-25 (hardened content). Three rules shape everything here.

* **Templates are fixed and the context is typed.** Each template is an :class:`EmailContext`
  subclass whose fields are the only values that can reach a mail: ids, a tutor's public name,
  a subject name, a start instant and a mode. ``extra="forbid"`` means a note, a meeting link,
  a place, a reason or an address cannot be smuggled in; there is no field for them to land in.
  The same schema validates the context when a row is written to the outbox and again when it
  is rendered.
* **Links are built, never passed.** Every URL is ``urljoin(app_base_url, fixed_path(ids))``;
  nothing in the context is ever a URL.
* **Nothing prints an address.** The Resend provider's own error text and
  :func:`scrub_error` both drop the recipient, because the existing auth provider's
  ``ExternalServiceError`` messages carry it (EM-5) and the delivery job stores the message in
  ``email_outbox.last_error``.

The mock provider never pretends: it reports ``delivers_out_of_band = False`` and the delivery
job records its rows as ``skipped`` with ``last_error='mock_provider'``, never ``sent`` (SC-6).
"""

from __future__ import annotations

import abc
import html
import re
import unicodedata
import uuid  # noqa: TC003  (pydantic resolves the field annotations at runtime)
from datetime import UTC
from typing import TYPE_CHECKING, ClassVar, Final, Literal, Protocol
from urllib.parse import urljoin
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import structlog
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from lemely.core.tutor_directory import (
    InvalidPublicNameError,
    public_name,
    validate_public_name,
    zone_label,
)
from lemely.db.models.enums import NotificationType
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from lemely.runtime.config import EmailSettings, Settings

log = structlog.get_logger(__name__)

#: ``email_outbox.last_error`` is varchar(500).
LAST_ERROR_MAX: Final = 500

DEFAULT_TUTOR_ZONE: Final = "Africa/Cairo"

_ADDRESS_RE: Final = re.compile(r"[^\s@<>\"',;()\[\]]+@[^\s@<>\"',;()\[\]]+")
_SUBJECT_FORBIDDEN: Final = frozenset("/@:\\<>")
_MODE_TEXT: Final = {
    "virtual": "online",
    "in_person": "in person",
    "other": "arranged in the session notes",
}
_NOTICE: Final = "Open Lemely to see the details."
_UNSUBSCRIBE_LINE: Final = "Don\u2019t want these emails? Turn this one off."


class InvalidEmailContext(ValueError):
    """A template name is unknown or its context fails the template's schema."""


# ---------------------------------------------------------------------------
# Context schemas, one per template
# ---------------------------------------------------------------------------


class EmailContext(BaseModel, abc.ABC):
    """Base of every template: the typed context plus the fixed copy and the link."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    template: ClassVar[str]
    notification_type: ClassVar[NotificationType]
    subject: ClassVar[str]
    button: ClassVar[str]
    context_fields: ClassVar[frozenset[str]] = frozenset()
    #: The parent instant-email kind that gates this template, or ``None``. A template with a
    #: kind is gated by that opt-in flag alone, and its mail ends with an unsubscribe line.
    instant_kind: ClassVar[str | None] = None
    #: The closing line before the unsubscribe footer: where to look, and what is there.
    closing: ClassVar[str] = _NOTICE

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: object) -> None:
        """Record the schema's field names (the allow-list tests read)."""
        super().__pydantic_init_subclass__(**kwargs)
        cls.context_fields = frozenset(cls.model_fields)

    @abc.abstractmethod
    def lead(self) -> str:
        """The first paragraph: fixed words plus validated values."""

    @abc.abstractmethod
    def detail(self) -> str | None:
        """An optional second line, or ``None``."""

    @abc.abstractmethod
    def path(self) -> str:
        """The root-relative path of the screen to open, built from ids only."""


class _TutorNamed(EmailContext, abc.ABC):
    """Mixin for contexts that name a tutor by public first name and last initial."""

    tutor_first_name: str
    tutor_last_initial: str | None = None

    @model_validator(mode="after")
    def _check_public_name(self) -> _TutorNamed:
        try:
            validate_public_name(self.tutor_first_name, self.tutor_last_initial)
        except InvalidPublicNameError as exc:
            raise ValueError(str(exc)) from exc
        return self

    def tutor(self) -> str:
        return public_name(self.tutor_first_name, self.tutor_last_initial)


class _Booking(_TutorNamed, abc.ABC):
    """A booking mail: who it is for decides the link."""

    booking_id: uuid.UUID
    audience: Literal["tutor", "student", "parent"]
    child_id: uuid.UUID | None = None
    subject_name: str
    starts_at: AwareDatetime
    tutor_zone: str = DEFAULT_TUTOR_ZONE
    mode: Literal["virtual", "in_person", "other"]

    allowed_audiences: ClassVar[frozenset[str]] = frozenset({"tutor", "student", "parent"})

    @field_validator("subject_name")
    @classmethod
    def _check_subject(cls, value: str) -> str:
        if not 1 <= len(value) <= 80 or value != value.strip():
            raise ValueError("subject name must be 1 to 80 characters without outer spaces")
        for char in value:
            if unicodedata.category(char)[0] == "C" or char in _SUBJECT_FORBIDDEN:
                raise ValueError("subject name contains a character mail must not carry")
        return value

    @field_validator("starts_at")
    @classmethod
    def _to_utc(cls, value: AwareDatetime) -> AwareDatetime:
        return value.astimezone(UTC)

    @field_validator("tutor_zone")
    @classmethod
    def _check_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("unknown time zone") from exc
        return value

    @model_validator(mode="after")
    def _check_audience(self) -> _Booking:
        if self.audience not in self.allowed_audiences:
            raise ValueError(f"{self.template} is not sent to the {self.audience} audience")
        if (self.audience == "parent") != (self.child_id is not None):
            raise ValueError("a child id is required for, and only for, the parent audience")
        return self

    def when(self) -> str:
        local = self.starts_at.astimezone(ZoneInfo(self.tutor_zone))
        return f"{local.strftime('%a %d %b, %H:%M')} {zone_label(self.tutor_zone)}"

    def detail(self) -> str | None:
        return f"Format: {_MODE_TEXT[self.mode]}."

    def path(self) -> str:
        if self.audience == "tutor":
            return f"/teacher/tutoring/sessions/{self.booking_id}"
        if self.audience == "student":
            return f"/student/sessions/{self.booking_id}"
        return f"/parent/children/{self.child_id}/sessions/{self.booking_id}"


class BookingRequested(_Booking):
    template: ClassVar[str] = "booking_requested"
    notification_type: ClassVar[NotificationType] = NotificationType.booking_request
    subject: ClassVar[str] = "New session request"
    button: ClassVar[str] = "Open request"
    allowed_audiences: ClassVar[frozenset[str]] = frozenset({"tutor"})

    def lead(self) -> str:
        return f"You have a new session request for {self.subject_name} on {self.when()}."


class BookingRequestedFamily(_Booking):
    template: ClassVar[str] = "booking_requested_family"
    notification_type: ClassVar[NotificationType] = NotificationType.booking_update
    subject: ClassVar[str] = "A session was requested"
    button: ClassVar[str] = "Open session"
    allowed_audiences: ClassVar[frozenset[str]] = frozenset({"parent"})

    def lead(self) -> str:
        return (
            f"A session with {self.tutor()} for {self.subject_name} on {self.when()} was requested."
        )


class BookingAccepted(_Booking):
    template: ClassVar[str] = "booking_accepted"
    notification_type: ClassVar[NotificationType] = NotificationType.booking_update
    subject: ClassVar[str] = "Session accepted"
    button: ClassVar[str] = "Open session"
    allowed_audiences: ClassVar[frozenset[str]] = frozenset({"student", "parent"})

    def lead(self) -> str:
        return f"{self.tutor()} accepted the session for {self.subject_name} on {self.when()}."


class BookingDeclined(_Booking):
    template: ClassVar[str] = "booking_declined"
    notification_type: ClassVar[NotificationType] = NotificationType.booking_update
    subject: ClassVar[str] = "Session declined"
    button: ClassVar[str] = "Open session"
    allowed_audiences: ClassVar[frozenset[str]] = frozenset({"student", "parent"})

    def lead(self) -> str:
        return (
            f"{self.tutor()} declined the session request for {self.subject_name} on {self.when()}."
        )


class BookingCancelled(_Booking):
    """A cancellation. There is deliberately no field for a reason (row 18, SC-9)."""

    template: ClassVar[str] = "booking_cancelled"
    notification_type: ClassVar[NotificationType] = NotificationType.booking_update
    subject: ClassVar[str] = "Session cancelled"
    button: ClassVar[str] = "Open session"

    def lead(self) -> str:
        return f"The session for {self.subject_name} on {self.when()} was cancelled."


class TutorAccessGranted(_TutorNamed):
    template: ClassVar[str] = "tutor_access_granted"
    notification_type: ClassVar[NotificationType] = NotificationType.tutor_access
    subject: ClassVar[str] = "Progress sharing started"
    button: ClassVar[str] = "See who has access"

    grant_id: uuid.UUID
    child_id: uuid.UUID

    def lead(self) -> str:
        return _stop(
            f"A child linked to your Lemely account shared their progress with {self.tutor()}"
        )

    def detail(self) -> str | None:
        return None

    def path(self) -> str:
        return f"/parent/children/{self.child_id}/tutor-access"


class TutorListingDecision(EmailContext):
    template: ClassVar[str] = "tutor_listing_decision"
    notification_type: ClassVar[NotificationType] = NotificationType.tutor_listing
    subject: ClassVar[str] = "Your tutor profile"
    button: ClassVar[str] = "Open your profile"

    approval_event_id: uuid.UUID
    decision: Literal["approved", "rejected", "suspended", "reinstated", "closed"]
    #: Whether the profile is listed once the decision has applied (SPEC §b.4). Only a
    #: reinstatement can end either way; it picks that decision's copy.
    listed: bool

    _LEADS: ClassVar[dict[tuple[str, bool], str]] = {
        ("approved", True): "Your tutor profile was approved and is now listed.",
        ("rejected", False): (
            "Your tutor profile was not approved. Open it to see the note from Lemely."
        ),
        ("suspended", False): (
            "Your tutor profile has been suspended. Open it to see the note from Lemely."
        ),
        ("reinstated", True): "Your tutor profile is listed again.",
        ("reinstated", False): (
            "Your tutor profile is back in review. Lemely will check it before it is listed."
        ),
        ("closed", False): "Your tutor profile has been closed.",
    }

    @model_validator(mode="after")
    def _check_listed(self) -> TutorListingDecision:
        """Refuse a pair that cannot happen: its copy would be false (T10 review)."""
        if (self.decision, self.listed) not in self._LEADS:
            raise ValueError("listed does not fit the decision")
        return self

    def lead(self) -> str:
        return self._LEADS[(self.decision, self.listed)]

    def detail(self) -> str | None:
        return None

    def path(self) -> str:
        return "/teacher/tutoring/profile"


class ParentUnlinked(EmailContext):
    template: ClassVar[str] = "parent_unlinked"
    notification_type: ClassVar[NotificationType] = NotificationType.parent_link
    subject: ClassVar[str] = "A child was unlinked from your account"
    button: ClassVar[str] = "Open Lemely"

    event_id: uuid.UUID

    def lead(self) -> str:
        return "Your Lemely account was unlinked from a child's account."

    def detail(self) -> str | None:
        return "If you did not expect this, sign in to review the children linked to you."

    def path(self) -> str:
        return "/parent"


class ParentLinked(EmailContext):
    template: ClassVar[str] = "parent_linked"
    notification_type: ClassVar[NotificationType] = NotificationType.parent_link
    subject: ClassVar[str] = "Another parent was linked to a child"
    button: ClassVar[str] = "Open Lemely"

    event_id: uuid.UUID

    def lead(self) -> str:
        return "Another parent account was linked to a child on your Lemely account."

    def detail(self) -> str | None:
        return "If you did not expect this, sign in to review who is linked."

    def path(self) -> str:
        return "/parent"


class ClassJoinedTutor(_TutorNamed):
    template: ClassVar[str] = "class_joined_tutor"
    notification_type: ClassVar[NotificationType] = NotificationType.tutor_access
    subject: ClassVar[str] = "A child joined a tutor's class"
    button: ClassVar[str] = "Open tutoring"

    enrollment_id: uuid.UUID
    child_id: uuid.UUID

    def lead(self) -> str:
        return (
            "A child linked to your Lemely account joined a class taught by "
            f"{self.tutor()}, who also offers tutoring on Lemely."
        )

    def detail(self) -> str | None:
        return None

    def path(self) -> str:
        return f"/parent/children/{self.child_id}/tutoring"


class SubscriptionNotice(EmailContext):
    """A subscription event the payer must hear about (Paymob billing spec §2.6, §5.2).

    No amount, plan name, card detail or other person's name travels in the mail: the screen
    behind the link shows them to a signed-in payer. The date is the UTC date of
    ``effective_at`` and carries no time of day.
    """

    template: ClassVar[str] = "subscription_notice"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "Your Lemely plan"
    button: ClassVar[str] = "Open billing"

    subscription_id: uuid.UUID
    notice: Literal["renewed", "payment_failed", "expired", "cancelled", "credited"]
    effective_at: AwareDatetime

    _LEADS: ClassVar[dict[str, str]] = {
        "renewed": "Your Lemely plan renewed. The new period ends on {date}.",
        "payment_failed": "We could not take your plan payment. Your plan stays on until {date}.",
        "expired": (
            "Your Lemely plan ended on {date} because the renewal payment did not go through."
        ),
        "cancelled": "Your Lemely plan was cancelled and ended on {date}.",
        "credited": (
            "Your payment on {date} was added to your credits because you already have an"
            " active plan."
        ),
    }

    def lead(self) -> str:
        date = self.effective_at.astimezone(UTC).strftime("%d %b %Y")
        return self._LEADS[self.notice].format(date=date)

    def detail(self) -> str | None:
        return None

    def path(self) -> str:
        return "/billing"


class AutoTopupFailed(EmailContext):
    """An auto top-up charge was declined, so auto top-up is switched off (Phase 06).

    No amount, card detail or processor name travels in the mail: the billing screen shows what
    the payer needs. The context holds the payment id only.
    """

    template: ClassVar[str] = "auto_topup_failed"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "Auto top-up could not charge your card"
    button: ClassVar[str] = "Open billing"

    payment_id: uuid.UUID

    def lead(self) -> str:
        return (
            "We could not charge your saved card for an auto top-up, so auto top-up is turned off."
        )

    def detail(self) -> str | None:
        return "You can check your card and turn auto top-up back on in billing settings."

    def path(self) -> str:
        return "/billing"


class AutoTopupCardMissing(EmailContext):
    """Auto top-up was switched off because the payer's saved card was removed (Phase 06 T8).

    No charge was attempted, so the mail must not say one failed. No amount, card detail or
    processor name travels in it. The context holds the setting id only.
    """

    template: ClassVar[str] = "auto_topup_card_missing"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "Auto top-up is off: your saved card was removed"
    button: ClassVar[str] = "Open billing"

    setting_id: uuid.UUID

    def lead(self) -> str:
        return "Auto top-up is turned off because your saved card was removed."

    def detail(self) -> str | None:
        return "Add a card and turn auto top-up back on in billing settings."

    def path(self) -> str:
        return "/billing"


class AutoTopupPhoneRequired(EmailContext):
    """Auto top-up was switched off because the payer has no usable mobile number (Phase 06 T8).

    The processor needs one for every background charge, so none was attempted. The mail says what
    to fix and carries no amount, card detail or processor name. The context holds the setting id.
    """

    template: ClassVar[str] = "auto_topup_phone_required"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "Auto top-up is off: add a mobile number"
    button: ClassVar[str] = "Open billing"

    setting_id: uuid.UUID

    def lead(self) -> str:
        return "Auto top-up is turned off because there is no mobile number on your account."

    def detail(self) -> str | None:
        return (
            "Add a mobile number to your account, then turn auto top-up back on in "
            "billing settings."
        )

    def path(self) -> str:
        return "/billing"


class ExtraSeatsChargeFailed(EmailContext):
    """The fallback charge for extra student seats was declined (Phase 06).

    The mail states the grace window and what follows it, and carries no amount, plan name,
    card detail or student name. The context holds the subscription id and the grace length.
    """

    template: ClassVar[str] = "extra_seats_charge_failed"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "Your extra seats payment failed"
    button: ClassVar[str] = "Open billing"

    subscription_id: uuid.UUID
    #: The grace the failure started (``billing_settings.grace_days``); rows queued before the
    #: field existed were all 3-day graces.
    grace_days: int = Field(default=3, ge=1, le=7)

    def lead(self) -> str:
        head = "We could not charge your card for your extra student seats. "
        if self.grace_days == 1:
            return head + "If no payment succeeds within 1 day, the extra seats are removed."
        return (
            head + "We will try again each day; if no payment succeeds within "
            f"{self.grace_days} days, the extra seats are removed."
        )

    def detail(self) -> str | None:
        return (
            "Students beyond your plan's included seats then keep their seat until the end "
            "of the month."
        )

    def path(self) -> str:
        return "/billing"


def _terms_date(instant: AwareDatetime) -> str:
    return instant.astimezone(UTC).strftime("%d %b %Y")


class PlanTermsChange(EmailContext):
    """The plan's price or terms change at the renewal on ``applies_at`` (UD13-A).

    UD13-E: no amount, plan name or card detail travels in the mail. It says that the price or
    what the plan includes changes, and when; the billing screen behind the link shows the figures
    to a signed-in payer. A teacher holding more student seats than the new plan covers is told
    how many to remove or add, which is a count of seats, not money.
    """

    template: ClassVar[str] = "plan_terms_change"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "The terms of your Lemely plan are changing"
    button: ClassVar[str] = "Open billing"

    subscription_id: uuid.UUID
    applies_at: AwareDatetime
    price_changes: bool
    entitlements_change: bool
    seats_over: int = Field(default=0, ge=0, le=100_000)

    def lead(self) -> str:
        return f"The terms of your Lemely plan change from {_terms_date(self.applies_at)}."

    def detail(self) -> str | None:
        date = _terms_date(self.applies_at)
        parts: list[str] = []
        if self.price_changes:
            parts.append("The price of your plan changes.")
        if self.entitlements_change:
            parts.append("What your plan includes changes too.")
        if self.seats_over > 0:
            n = self.seats_over
            parts.append(
                f"You hold {n} more student seat{'s' if n != 1 else ''} than the new plan covers: "
                f"remove {n} student{'s' if n != 1 else ''} or add {n} seat{'s' if n != 1 else ''} "
                f"before {date}."
            )
        parts.append(f"You can cancel your plan in billing before {date}.")
        return " ".join(parts)

    def path(self) -> str:
        return "/billing"


class PlanTermsEnds(EmailContext):
    """The plan ends at ``ends_at`` instead of renewing at a new price (UD-P4 fixed-amount path).

    Paymob cannot change the amount of this subscription, so the new price cannot be charged to it.
    The mail says the plan ends and to subscribe again; it carries no amount.
    """

    template: ClassVar[str] = "plan_terms_ends"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "Your Lemely plan ends because its price is changing"
    button: ClassVar[str] = "Open billing"

    subscription_id: uuid.UUID
    ends_at: AwareDatetime

    def lead(self) -> str:
        return (
            f"Your Lemely plan ends on {_terms_date(self.ends_at)} because its price is changing."
        )

    def detail(self) -> str | None:
        return (
            "To keep learning with Lemely, open billing once your plan has ended and subscribe "
            "again at the new price. You keep full access until then."
        )

    def path(self) -> str:
        return "/billing"


class PlanTermsCancelled(EmailContext):
    """A plan change announced earlier has been cancelled (the admin reverted the edit).

    The copy promises no price. The risk it names is the ANNOUNCED amount: the payment processor
    may still hold it until it is corrected, so a renewal taken at it before then is refunded
    afterwards. ``plan_continues`` is the variant for a plan the payer had been told would end
    (the fixed-amount path): the cancel is withdrawn, so the plan now renews and charges the card.
    No amount, plan name or card detail travels in the mail (UD13-E).
    """

    template: ClassVar[str] = "plan_terms_cancelled"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "The change to your Lemely plan has been cancelled"
    button: ClassVar[str] = "Open billing"

    subscription_id: uuid.UUID
    plan_continues: bool = False

    def lead(self) -> str:
        if self.plan_continues:
            return (
                "The change to your Lemely plan has been cancelled, so your plan will not end. "
                "It will renew at the end of the period and your card will be charged."
            )
        return "The change to your Lemely plan that we told you about has been cancelled."

    def detail(self) -> str | None:
        rest = (
            "If a payment is taken at the amount we announced before our systems catch up, we "
            "will refund the difference."
        )
        if self.plan_continues:
            return (
                "To stop it, cancel your plan in billing before the period ends. "
                f"Your plan stays on its current terms. {rest}"
            )
        return f"Your plan stays on its current terms. {rest}"

    def path(self) -> str:
        return "/billing"


class ChargeAfterPlanEnd(EmailContext):
    """A renewal payment arrived after the plan was set to end, so it will be refunded.

    The platform cancelled the plan for a price change and the payment processor charged before
    the cancel reached it. No period was granted. The mail carries no amount, plan name or card
    detail (UD13-E); the context holds the payment id only.
    """

    template: ClassVar[str] = "charge_after_plan_end"
    notification_type: ClassVar[NotificationType] = NotificationType.billing
    subject: ClassVar[str] = "A payment on your Lemely plan will be refunded"
    button: ClassVar[str] = "Open billing"

    payment_id: uuid.UUID
    #: The plan had already ended when the payment arrived (not only been set to end).
    plan_ended: bool = False

    def lead(self) -> str:
        if self.plan_ended:
            return "We received a payment for your Lemely plan after it had ended."
        return "We received a payment for your Lemely plan after it was set to end."

    def detail(self) -> str | None:
        if self.plan_ended:
            return "We will refund it, so you do not need to do anything."
        return (
            "We will refund it, so you do not need to do anything. Your plan still ends on the "
            "date we told you."
        )

    def path(self) -> str:
        return "/billing"


#: A child's name in an instant mail: a display name, never an address or markup. Anything the
#: allow-list refuses is replaced by :data:`CHILD_NAME_FALLBACK` before a row is written.
CHILD_NAME_FALLBACK: Final = "your child"


def clean_name(value: str, *, max_length: int = 80) -> bool:
    """Whether ``value`` is a name mail may carry (no control chars, address or URL shape)."""
    if not 1 <= len(value) <= max_length or value != value.strip():
        return False
    return not any(unicodedata.category(c)[0] == "C" or c in _SUBJECT_FORBIDDEN for c in value)


class _ParentInstant(EmailContext, abc.ABC):
    """An instant mail to a parent. The copy says there is something to see, never what it is."""

    child_id: uuid.UUID
    child_name: str

    @field_validator("child_name")
    @classmethod
    def _check_child_name(cls, value: str) -> str:
        if not clean_name(value):
            raise ValueError("child name contains a character mail must not carry")
        return value

    def detail(self) -> str | None:
        return None


class _ParentInstantSubject(_ParentInstant, abc.ABC):
    """The instant mails that also name the subject."""

    subject_name: str

    @field_validator("subject_name")
    @classmethod
    def _check_subject(cls, value: str) -> str:
        if not clean_name(value):
            raise ValueError("subject name contains a character mail must not carry")
        return value

    def detail(self) -> str | None:
        return f"It is {_possessive(self.child_name)} {self.subject_name} paper."

    def path(self) -> str:
        return f"/parent/children/{self.child_id}"


def _possessive(name: str) -> str:
    return f"{name}\u2019" if name.endswith("s") else f"{name}\u2019s"


class ChildPaperMarked(_ParentInstantSubject):
    template: ClassVar[str] = "child_paper_marked"
    notification_type: ClassVar[NotificationType] = NotificationType.grade_ready
    subject: ClassVar[str] = "A new marked paper"
    button: ClassVar[str] = "Open Lemely"
    instant_kind: ClassVar[str | None] = "paper_marked"

    def lead(self) -> str:
        return "There is a new marked paper to see."


class ChildNeedsAttention(_ParentInstantSubject):
    template: ClassVar[str] = "child_needs_attention"
    notification_type: ClassVar[NotificationType] = NotificationType.grade_ready
    subject: ClassVar[str] = "Something to look at"
    button: ClassVar[str] = "Open Lemely"
    instant_kind: ClassVar[str | None] = "look_at"

    def lead(self) -> str:
        return "There is something to look at."


class TeacherMessageForChild(_ParentInstant):
    template: ClassVar[str] = "teacher_message_for_child"
    notification_type: ClassVar[NotificationType] = NotificationType.announcement
    subject: ClassVar[str] = "A message from a teacher"
    button: ClassVar[str] = "Open Lemely"
    instant_kind: ClassVar[str | None] = "teacher_message"

    #: The parent's inbox shows the title of the post and nothing else, so the closing line says
    #: that, rather than promising the message itself.
    closing: ClassVar[str] = "Open Lemely to see the title of the post."

    #: Where the post went. A post to a class or a school is not about one child, so the mail
    #: says only that it reached the child's class or school.
    audience: Literal["class", "school"] = "class"
    #: Every child of this parent in the audience (ids only, ``child_id`` first). The send-time
    #: link check passes while any of them is still linked, and names the first that is.
    audience_child_ids: tuple[uuid.UUID, ...] = ()

    def lead(self) -> str:
        return "There is a message from a teacher."

    def detail(self) -> str | None:
        return f"It went to {_possessive(self.child_name)} {self.audience}."

    def path(self) -> str:
        return "/parent/notifications"


_TEMPLATE_CLASSES: Final[tuple[type[EmailContext], ...]] = (
    BookingRequested,
    BookingRequestedFamily,
    BookingAccepted,
    BookingDeclined,
    BookingCancelled,
    TutorAccessGranted,
    TutorListingDecision,
    ParentUnlinked,
    ParentLinked,
    ClassJoinedTutor,
    SubscriptionNotice,
    AutoTopupFailed,
    AutoTopupCardMissing,
    AutoTopupPhoneRequired,
    ExtraSeatsChargeFailed,
    PlanTermsChange,
    PlanTermsEnds,
    PlanTermsCancelled,
    ChargeAfterPlanEnd,
    ChildPaperMarked,
    TeacherMessageForChild,
    ChildNeedsAttention,
)

#: Every template, keyed by the name stored in ``email_outbox.template``.
EMAIL_TEMPLATES: Final[Mapping[str, type[EmailContext]]] = {
    cls.template: cls for cls in _TEMPLATE_CLASSES
}

#: Templates outside the tutoring spec's §b.4 table (Paymob billing).
BILLING_EMAIL_TEMPLATES: Final[frozenset[str]] = frozenset(
    {
        SubscriptionNotice.template,
        AutoTopupFailed.template,
        AutoTopupCardMissing.template,
        AutoTopupPhoneRequired.template,
        ExtraSeatsChargeFailed.template,
        PlanTermsChange.template,
        PlanTermsEnds.template,
        PlanTermsCancelled.template,
        ChargeAfterPlanEnd.template,
    }
)


def _stop(sentence: str) -> str:
    """End ``sentence`` with one full stop (a public name such as "Sara M." already has one)."""
    return sentence if sentence.endswith(".") else f"{sentence}."


def _parse(template: str, context: Mapping[str, object]) -> EmailContext:
    cls = EMAIL_TEMPLATES.get(template)
    if cls is None:
        raise InvalidEmailContext(f"unknown email template {template!r}")
    try:
        return cls.model_validate(dict(context))
    except ValidationError as exc:
        # Field names and error kinds only: the input values may be the very thing refused.
        problems = sorted(
            {".".join(str(p) for p in e["loc"]) + ":" + e["type"] for e in exc.errors()}
        )
        raise InvalidEmailContext(f"{template} context refused ({', '.join(problems)})") from exc


def validate_context(template: str, context: Mapping[str, object]) -> dict[str, object]:
    """Validate ``context`` against ``template``'s schema and return its JSON-safe form.

    Raises:
        InvalidEmailContext: the template is unknown, a key is missing or extra, or a value
            is outside its allow-list.
    """
    return dict(_parse(template, context).model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_email(
    template: str,
    context: Mapping[str, object],
    *,
    app_base_url: str,
    unsubscribe_url: str | None = None,
) -> tuple[str, str, str]:
    """Return ``(subject, html_body, text_body)``; every value is HTML-escaped in the HTML part.

    ``unsubscribe_url`` is appended as one footer line to a template that has an
    ``instant_kind``; every other template ignores it.
    """
    parsed = _parse(template, context)
    if parsed.instant_kind is None or unsubscribe_url is None:
        unsubscribe_url = None
    link = urljoin(app_base_url, parsed.path())
    subject = parsed.subject
    lead = parsed.lead()
    detail = parsed.detail()
    safe_link = html.escape(link, quote=True)
    detail_html = (
        ""
        if detail is None
        else (
            f'<p style="margin:0 0 16px;font-size:15px;line-height:1.55;">{html.escape(detail)}</p>'
        )
    )
    unsubscribe_html = (
        ""
        if unsubscribe_url is None
        else (
            '<p style="margin:16px 0 0;font-size:13px;line-height:1.5;color:#52606d;">'
            f'<a href="{html.escape(unsubscribe_url, quote=True)}" style="color:#52606d;">'
            f"{html.escape(_UNSUBSCRIBE_LINE)}</a></p>"
        )
    )
    html_body = (
        '<!doctype html><html lang="en"><body style="margin:0;padding:24px;'
        "background:#f6f7f9;font-family:-apple-system,BlinkMacSystemFont,"
        "'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1f2933;\">"
        '<div style="max-width:480px;margin:0 auto;background:#ffffff;'
        'border-radius:12px;padding:32px;">'
        f'<h1 style="margin:0 0 16px;font-size:20px;line-height:1.3;">{html.escape(subject)}</h1>'
        f'<p style="margin:0 0 16px;font-size:15px;line-height:1.55;">{html.escape(lead)}</p>'
        f"{detail_html}"
        f'<p style="margin:0 0 24px;"><a href="{safe_link}" '
        'style="display:inline-block;background:#1f2933;color:#ffffff;'
        "text-decoration:none;padding:12px 20px;border-radius:8px;"
        f'font-size:15px;font-weight:600;">{html.escape(parsed.button)}</a></p>'
        '<p style="margin:0 0 8px;font-size:13px;line-height:1.5;color:#52606d;">'
        "If the button does not work, copy this link into your browser:</p>"
        '<p style="margin:0 0 24px;font-size:13px;line-height:1.5;word-break:break-all;">'
        f'<a href="{safe_link}" style="color:#2563eb;">{safe_link}</a></p>'
        '<p style="margin:0;font-size:13px;line-height:1.5;color:#52606d;">'
        f"{html.escape(parsed.closing)}</p>"
        f"{unsubscribe_html}"
        "</div></body></html>"
    )
    detail_text = "" if detail is None else f"{detail}\n\n"
    unsubscribe_text = (
        "" if unsubscribe_url is None else f"\n{_UNSUBSCRIBE_LINE}\n{unsubscribe_url}\n"
    )
    text_body = (
        f"{subject}\n\n{lead}\n\n{detail_text}{link}\n\n{parsed.closing}\n{unsubscribe_text}"
    )
    return subject, html_body, text_body


def scrub_error(message: str, *, address: str | None) -> str:
    """Remove every email address from ``message`` and cap it at the column width.

    The recipient is removed by exact (case-insensitive) match first, then any other address-
    shaped text is replaced as well, because a provider may echo a normalised or a second one.
    """
    cleaned = message
    if address:
        cleaned = re.sub(re.escape(address), "[address]", cleaned, flags=re.IGNORECASE)
    cleaned = _ADDRESS_RE.sub("[address]", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:LAST_ERROR_MAX]


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


class TransactionalEmailProvider(Protocol):
    """Sends one rendered template to one address."""

    delivers_out_of_band: bool
    """True only when the mail really leaves for an inbox. The delivery job records a row as
    ``sent`` only for a provider that sets this, and as ``skipped`` otherwise (SC-6)."""

    def send(
        self,
        to: str,
        template: str,
        context: Mapping[str, object],
        *,
        outbox_id: uuid.UUID | None = None,
        unsubscribe_url: str | None = None,
    ) -> None:
        """Send, raising on failure. ``outbox_id`` is for logs only.

        ``unsubscribe_url`` is passed only for a template with an ``instant_kind``.
        """
        ...


class MockTransactionalEmailProvider:
    """Offline provider: sends nothing and says so (SC-6)."""

    delivers_out_of_band = False

    def send(
        self,
        to: str,
        template: str,
        context: Mapping[str, object],
        *,
        outbox_id: uuid.UUID | None = None,
        unsubscribe_url: str | None = None,
    ) -> None:
        """Log the outbox id and template. Never the address and never the context."""
        log.info(
            "tutoring_email_not_sent_mock_provider",
            outbox_id=None if outbox_id is None else str(outbox_id),
            template=template,
        )


class ResendTransactionalEmailProvider:
    """Sends over Resend's REST API with the same ``[email]`` settings as the auth mails."""

    delivers_out_of_band = True

    def __init__(self, settings: EmailSettings, client: httpx.Client | None = None) -> None:
        """Build from ``[email]`` settings, optionally with a test client.

        Raises:
            ValueError: ``settings.api_key`` is unset (callers pick the mock in that case).
        """
        if settings.api_key is None:
            raise ValueError(
                "ResendTransactionalEmailProvider requires [email] api_key; "
                "use MockTransactionalEmailProvider when no key is configured."
            )
        self._settings = settings
        self._api_key = settings.api_key.get_secret_value()
        self._client = client or httpx.Client(timeout=settings.timeout_seconds)

    def send(
        self,
        to: str,
        template: str,
        context: Mapping[str, object],
        *,
        outbox_id: uuid.UUID | None = None,
        unsubscribe_url: str | None = None,
    ) -> None:
        """Validate, render and POST one mail. Error text never contains ``to``."""
        subject, html_body, text_body = render_email(
            template,
            context,
            app_base_url=self._settings.app_base_url,
            unsubscribe_url=unsubscribe_url,
        )
        payload: dict[str, object] = {
            "from": f"{self._settings.from_name} <{self._settings.from_address}>",
            "to": [to],
            "subject": subject,
            "html": html_body,
            "text": text_body,
        }
        if self._settings.reply_to is not None:
            payload["reply_to"] = self._settings.reply_to
        url = f"{self._settings.api_base_url.rstrip('/')}/emails"
        try:
            response = self._client.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self._settings.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"Email delivery failed ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            raise ExternalServiceError(
                f"Email delivery was rejected (HTTP {response.status_code}): "
                f"{scrub_error(response.text[:300], address=to)}"
            )
        log.info(
            "tutoring_email_sent",
            outbox_id=None if outbox_id is None else str(outbox_id),
            template=template,
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()


def build_transactional_provider(settings: Settings) -> TransactionalEmailProvider:
    """The real provider when ``[email] api_key`` is set, otherwise the honest mock."""
    if settings.email.api_key is None:
        return MockTransactionalEmailProvider()
    return ResendTransactionalEmailProvider(settings.email)


__all__ = [
    "BILLING_EMAIL_TEMPLATES",
    "EMAIL_TEMPLATES",
    "AutoTopupCardMissing",
    "AutoTopupFailed",
    "AutoTopupPhoneRequired",
    "ChargeAfterPlanEnd",
    "EmailContext",
    "ExtraSeatsChargeFailed",
    "InvalidEmailContext",
    "MockTransactionalEmailProvider",
    "PlanTermsCancelled",
    "PlanTermsChange",
    "PlanTermsEnds",
    "ResendTransactionalEmailProvider",
    "SubscriptionNotice",
    "TransactionalEmailProvider",
    "build_transactional_provider",
    "render_email",
    "scrub_error",
    "validate_context",
]
