"""The per-recipient lock that orders an email handoff against a consent or link change (lane L11).

The sweeper decides whether a row may be mailed (the recipient's opt-in, and for a parent's
instant mail the parent link) and then calls the provider. A parent who switches the mail off, or
is unlinked, while that call is open must not be mailed after they said no. Postgres cannot lock a
row that does not exist (a default-on preference has none until the first change), so both sides
take a transaction-scoped advisory lock keyed on the recipient instead.

**Lock order, the one rule that keeps this deadlock-free:**

* the sweeper takes the daily-cap lock, then this lock, then re-reads consent and link and sends;
  both are released when its transaction ends, after the row is marked;
* every writer (:meth:`NotificationPreferencesService.set`,
  :meth:`ParentInstantEmailService.set_flag`, :meth:`ParentLinkService.unlink_with_event`) takes
  this lock **first** in its transaction and never the cap lock, so no writer waits on something
  a sender holds while that sender waits on the writer.

Re-entrant within one session, so a writer that touches several of these in one transaction
(the preferences PUT) takes it once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import sqlalchemy as sa

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

#: Prefix of the recipient advisory-lock key, so it cannot collide with another site's key.
CONSENT_LOCK_NAMESPACE: Final = "email_consent:"


def lock_recipient_consent_in_session(session: Session, user_id: uuid.UUID | str) -> None:
    """Take the transaction-scoped consent lock for ``user_id``; it ends with the transaction."""
    session.execute(
        sa.select(
            sa.func.pg_advisory_xact_lock(
                sa.func.hashtextextended(CONSENT_LOCK_NAMESPACE + str(user_id), 2)
            )
        )
    )


__all__ = ["CONSENT_LOCK_NAMESPACE", "lock_recipient_consent_in_session"]
