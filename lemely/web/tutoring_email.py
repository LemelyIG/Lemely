"""The sweeper job that delivers ``email_outbox`` rows, and the mock-mode reporting (SPEC §b.4).

There is no request-time send and no ``BackgroundTask``: on Cloud Run, CPU is throttled outside
requests, so post-response work may never run. Delivery is instead one more job on the existing
60-second sweeper (:class:`~lemely.web.scheduled_notifications.Sweeper`), which only runs it when
it was built with an email provider.

Per tick, at most ``batch`` rows are handled, **each in its own transaction**:

1. ``SELECT ... WHERE status = 'pending' ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED``
   (safe across replicas);
2. decide: a template this release does not know is ``failed`` (``unknown_template``); a
   placeholder address, an unverified recipient, or a recipient who has since switched
   the template's notification type off is ``skipped``; the mock provider is
   ``skipped`` with ``last_error='mock_provider'`` and never ``sent`` (SC-6); a 24 h sent count at
   or above ``[tutoring] email_daily_cap`` is ``skipped`` (counted under an advisory lock, so
   replicas cannot overshoot); billing notices are exempt from the cap and out of its count (UD-9).
   A parent instant mail counts against its own
   ``[tutoring] parent_instant_email_daily_cap``, and only instant rows are counted for it, so
   neither budget can use up the other's; an instant mail also needs its parent still linked to
   the child (``skipped``, ``unlinked``);
3. for a real provider, hold the daily-cap lock and then the recipient's consent lock
   (:mod:`lemely.db.consent_lock`) until the transaction ends, and decide consent and link
   **again** under them, so an opt-out or unlink committed up to that moment is honoured and one
   attempted during the send waits for it;
4. send, and mark ``sent`` or ``failed`` with ``attempts = 1``. A ``skipped`` row keeps
   ``attempts = 0``: it was never handed to the provider.

Any unexpected exception while one claimed row is handled marks **that row** ``failed``
(``error:<exception class>``, no message, so no address) and the loop goes on: one bad row can
never stop the rows behind it, which include the parent link and unlink safety mails.

**First attempt only: a ``failed`` row is never retried** (decision log row 12); nothing selects
anything but ``pending``. The send happens inside the transaction, so a crash between send and
commit rolls the row back to ``pending`` and a rare duplicate is possible; a row can also stay
``pending`` while no instance is serving traffic (both documented in DELIVERY §5.7).
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import TYPE_CHECKING, Final, Literal

import structlog

from lemely.db.consent_lock import lock_recipient_consent_in_session
from lemely.db.email_outbox_repo import (
    PLACEHOLDER_EMAIL_DOMAIN,
    claim_next_pending_in_session,
    count_sent_since_in_session,
    first_linked_child_in_session,
    lock_daily_cap_in_session,
    mark_in_session,
    recipient_in_session,
    template_enabled_in_session,
)
from lemely.db.models.enums import EmailOutboxStatus
from lemely.io.notify_email import (
    BILLING_EMAIL_TEMPLATES,
    EMAIL_TEMPLATES,
    InvalidEmailContext,
    scrub_error,
    validate_context,
)
from lemely.web.parent_instant_emails import child_display_name

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.email_outbox_repo import OutboxRow
    from lemely.io.notify_email import EmailContext, TransactionalEmailProvider
    from lemely.runtime.config import Settings

log = structlog.get_logger(__name__)

MOCK_WARNING: Final = (
    "Tutoring email delivery is in mock mode: no email will be sent, and queued mails are "
    "recorded as skipped. Set [email] api_key (LEMELY_EMAIL__API_KEY) to deliver them."
)

#: The rolling window the daily cap counts over.
CAP_WINDOW: Final = timedelta(hours=24)


def email_delivery_mode(settings: Settings) -> Literal["provider", "mock"]:
    """``"mock"`` exactly when ``[email] api_key`` is unset, the condition that selects the mock."""
    return "mock" if settings.email.api_key is None else "provider"


def doctor_lines(settings: Settings) -> list[str]:
    """The lines ``lemely doctor`` prints for tutoring email. Never includes the key."""
    if email_delivery_mode(settings) == "mock":
        return [f"WARNING: {MOCK_WARNING}"]
    return [
        "Tutoring email delivery: provider configured "
        f"(daily caps: tutoring {settings.tutoring.email_daily_cap}, "
        f"parents' instant {settings.tutoring.parent_instant_email_daily_cap})"
    ]


def _deliver_one(
    session: Session,
    *,
    provider: TransactionalEmailProvider,
    daily_cap: int,
    moment: datetime,
    instant_daily_cap: int = 35,
    unsubscribe_url_for: Callable[[uuid.UUID, str], str] | None = None,
) -> EmailOutboxStatus | None:
    """Claim and finish one row in the caller's transaction. ``None`` when nothing is pending.

    Whatever goes wrong while the claimed row is decided and sent is that row's failure, never
    the job's: the work runs in a savepoint, so after an unexpected exception (a database error
    included) the savepoint is rolled back and the row, still locked, is marked ``failed`` with
    ``last_error='error:<exception class>'``. The class name only, because the message may carry
    the address. Without this, the oldest bad row would be claimed first on every tick and block
    every row behind it. Only a failure to claim or to mark propagates.
    """
    row = claim_next_pending_in_session(session)
    if row is None:
        return None
    try:
        with session.begin_nested():
            return _decide_and_send(
                session,
                row,
                provider=provider,
                daily_cap=daily_cap,
                moment=moment,
                instant_daily_cap=instant_daily_cap,
                unsubscribe_url_for=unsubscribe_url_for,
            )
    except Exception as exc:
        reason = f"error:{type(exc).__name__}"
        log.warning("tutoring_email_row_failed", outbox_id=str(row.id), reason=reason)
        mark_in_session(
            session, row.id, status=EmailOutboxStatus.failed, last_error=reason, sent_at=None
        )
        return EmailOutboxStatus.failed


def _consent_decision(
    session: Session, row: OutboxRow, template_class: type[EmailContext]
) -> tuple[str | None, Mapping[str, object]]:
    """Why ``row`` must not be mailed (``None`` when it may be) and the context to mail it with.

    Read fresh on every call: the recipient may have switched the type off (R2), or a parent may
    have been unlinked, since the row was written or since the last call.
    """
    if not template_enabled_in_session(session, row.recipient_user_id, row.template):
        # Switched off since the row was written (R2): the user asked not to be told.
        return "preference_off", row.context
    if template_class.instant_kind is None:
        return None, row.context
    # The mail names a child, so that child must still be one this parent sees. A message to a
    # class reaches a parent once for all their children in it: if the named one has been
    # unlinked, the mail names another that is still linked, and is skipped only when none is.
    named = row.context.get("child_id")
    audience = row.context.get("audience_child_ids")
    candidates = [named, *(audience if isinstance(audience, list) else [])]
    child = first_linked_child_in_session(session, row.recipient_user_id, candidates)
    if child is None:
        return "unlinked", row.context
    if str(child) == str(named):
        return None, row.context
    return None, {
        **row.context,
        "child_id": str(child),
        "child_name": child_display_name(session, child),
    }


def _decide_and_send(
    session: Session,
    row: OutboxRow,
    *,
    provider: TransactionalEmailProvider,
    daily_cap: int,
    moment: datetime,
    instant_daily_cap: int = 35,
    unsubscribe_url_for: Callable[[uuid.UUID, str], str] | None = None,
) -> EmailOutboxStatus:
    """Decide the claimed ``row``'s outcome, send it if it is due, and mark it."""

    def finish(status: EmailOutboxStatus, error: str | None = None) -> EmailOutboxStatus:
        mark_in_session(
            session,
            row.id,
            status=status,
            last_error=error,
            sent_at=moment if status is EmailOutboxStatus.sent else None,
        )
        return status

    template_class = EMAIL_TEMPLATES.get(row.template)
    if template_class is None:
        # A row a later release wrote before a rollback, or a manual insert: nothing here can
        # render it or knows which preference gates it, and it must not block the queue.
        return finish(EmailOutboxStatus.failed, "unknown_template")

    recipient = recipient_in_session(session, row.recipient_user_id)
    if recipient is None:
        return finish(EmailOutboxStatus.skipped, "recipient_missing")
    address = recipient.email
    if address.lower().endswith(PLACEHOLDER_EMAIL_DOMAIN):
        return finish(EmailOutboxStatus.skipped, "placeholder_address")
    if not recipient.email_verified:
        return finish(EmailOutboxStatus.skipped, "unverified_recipient")
    # A first, lock-free decision: a row that is already off or unlinked never waits for a lock.
    skip, mail_context = _consent_decision(session, row, template_class)
    if skip is not None:
        return finish(EmailOutboxStatus.skipped, skip)

    # Only an instant (parent opt-in) mail carries an unsubscribe link, so a provider that has not
    # learned the argument keeps working for every other template.
    extra: dict[str, str] = {}
    if template_class.instant_kind is not None and unsubscribe_url_for is not None:
        extra["unsubscribe_url"] = unsubscribe_url_for(
            row.recipient_user_id, template_class.instant_kind
        )

    if not provider.delivers_out_of_band:
        # Nothing leaves the building, so say so (SC-6). The provider only logs id and template.
        try:
            provider.send(address, row.template, mail_context, outbox_id=row.id, **extra)
        except Exception as exc:
            return finish(
                EmailOutboxStatus.failed,
                scrub_error(f"{type(exc).__name__}: {exc}", address=address),
            )
        return finish(EmailOutboxStatus.skipped, "mock_provider")

    # Billing notices are exempt from the daily cap (UD-9): not skipped by it, and not counted
    # toward it (``count_sent_since_in_session`` leaves them out), so they take no cap lock.
    capped = row.template not in BILLING_EMAIL_TEMPLATES
    if capped:
        # Held until this transaction ends, i.e. until the send below is marked and so counted (R3).
        lock_daily_cap_in_session(session)
    # Then the recipient's consent lock, held to the same end: a preference, opt-in flag or link
    # change waits for the handoff instead of landing during it. The decision above was made
    # without it, so it is made again now that no change can slip in before the send.
    lock_recipient_consent_in_session(session, row.recipient_user_id)
    skip, mail_context = _consent_decision(session, row, template_class)
    if skip is not None:
        return finish(EmailOutboxStatus.skipped, skip)
    if capped:
        is_instant = template_class.instant_kind is not None
        cap = instant_daily_cap if is_instant else daily_cap
        if count_sent_since_in_session(session, moment - CAP_WINDOW, instant=is_instant) >= cap:
            return finish(EmailOutboxStatus.skipped, "daily_cap")
    try:
        context = validate_context(row.template, mail_context)
    except InvalidEmailContext:
        return finish(EmailOutboxStatus.failed, "invalid_context")
    try:
        provider.send(address, row.template, context, outbox_id=row.id, **extra)
    except Exception as exc:
        return finish(
            EmailOutboxStatus.failed,
            scrub_error(f"{type(exc).__name__}: {exc}", address=address),
        )
    return finish(EmailOutboxStatus.sent)


def deliver_tutoring_email(
    *,
    sessionmaker: sessionmaker[Session],
    provider: TransactionalEmailProvider,
    daily_cap: int,
    now: Callable[[], datetime],
    batch: int = 20,
    instant_daily_cap: int = 35,
    unsubscribe_url_for: Callable[[uuid.UUID, str], str] | None = None,
) -> int:
    """Deliver up to ``batch`` pending rows, one transaction each. Returns rows handled.

    "Handled" counts every terminal outcome (``sent``, ``failed``, ``skipped``). The loop ends
    early when no unlocked pending row is left. ``unsubscribe_url_for`` builds the opt-out link a
    parent instant mail ends with; it is given to the provider for those templates only.
    """
    outcomes: Counter[str] = Counter()
    for _ in range(batch):
        with sessionmaker() as session, session.begin():
            status = _deliver_one(
                session,
                provider=provider,
                daily_cap=daily_cap,
                moment=now(),
                instant_daily_cap=instant_daily_cap,
                unsubscribe_url_for=unsubscribe_url_for,
            )
        if status is None:
            break
        outcomes[status.value] += 1
    handled = sum(outcomes.values())
    if handled:
        log.info("tutoring_email_delivered", handled=handled, **outcomes)
    return handled


__all__ = [
    "CAP_WINDOW",
    "MOCK_WARNING",
    "deliver_tutoring_email",
    "doctor_lines",
    "email_delivery_mode",
]
