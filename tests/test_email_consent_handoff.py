"""A parent's last-second opt-out or unlink stops a mail up to the provider handoff (lane L11).

The sweeper decides a row (consent, parent link) and then sends it. A decision made before the
daily-cap lock, or one a concurrent writer can still change while the provider is being called,
mails someone who has just said no. Two properties are pinned here against a real Postgres:

* the final consent and link decision is made **after** the cap lock and the recipient's consent
  lock are held, so a change committed in between is seen (``test_a_change_*``);
* a preference, instant-email flag or link change **waits** until the send has been marked, so it
  cannot slip in during the provider call (``test_a_writer_waits_*``).
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.db.models.enums import EmailOutboxStatus, Role
from lemely.db.models.tutoring import EmailOutbox
from lemely.db.models.users import User
from lemely.db.notification_prefs_repo import NotificationPreferencesService
from lemely.db.parent_instant_email_repo import ParentInstantEmailService
from lemely.db.parent_repo import ParentLinkService
from lemely.web import tutoring_email
from lemely.web.tutoring_email import deliver_tutoring_email
from tests.test_parent_instant_emails import _family, _p, _run
from tests.test_web_parent import (  # noqa: F401
    _link,
    _paper,
    _seed_user,
    history_store,
    pg_sessionmaker,
    settings,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sqlalchemy.orm import Session, sessionmaker

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
WAIT = 10.0
BLOCKED_FOR = 0.8


class _Provider:
    """An out-of-band provider that can hold the handoff open."""

    delivers_out_of_band = True

    def __init__(self, *, hold: bool = False) -> None:
        self.calls: list[str] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        if not hold:
            self.release.set()

    def send(
        self,
        to: str,
        template: str,
        context: Mapping[str, object],
        *,
        outbox_id: uuid.UUID | None = None,
        **extra: object,
    ) -> None:
        self.calls.append(template)
        self.entered.set()
        assert self.release.wait(WAIT), "the test never released the provider"


def _verify(sm: sessionmaker[Session], user: uuid.UUID) -> None:
    with sm.begin() as session:
        session.execute(sa.update(User).where(User.id == user).values(email_verified_at=NOW))


def _instant_family(sm: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    """A verified, opted-in, linked parent with one ``child_paper_marked`` row queued."""
    parent, child = _family(sm, "paper_marked")
    _verify(sm, parent)
    assert _run(sm, child, _p(child, 70)) == 1
    return parent, child


def _linked_template_parent(sm: sessionmaker[Session]) -> uuid.UUID:
    """A verified parent with one ``parent_linked`` row queued (gated by a default-on pref)."""
    parent = _seed_user(sm, Role.parent)
    _verify(sm, parent)
    with sm.begin() as session:
        session.add(
            EmailOutbox(
                recipient_user_id=parent,
                template="parent_linked",
                context={"event_id": str(uuid.uuid4())},
                dedupe_key=f"handoff:{parent}",
            )
        )
    return parent


def _row(sm: sessionmaker[Session], parent: uuid.UUID) -> EmailOutbox:
    with sm() as session:
        return session.scalars(
            sa.select(EmailOutbox).where(EmailOutbox.recipient_user_id == parent)
        ).first()  # type: ignore[return-value]


def _deliver(sm: sessionmaker[Session], provider: _Provider) -> int:
    return deliver_tutoring_email(
        sessionmaker=sm, provider=provider, daily_cap=60, now=lambda: NOW, batch=1
    )


def _after_cap_lock(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    """Run ``action`` (a writer, in its own transaction) right after the cap lock is taken."""
    real = tutoring_email.lock_daily_cap_in_session

    def lock_then_act(session: Session) -> None:
        real(session)
        action()

    monkeypatch.setattr(tutoring_email, "lock_daily_cap_in_session", lock_then_act)


# -- the decision is final only after the locks ------------------------------------------------


def test_a_change_an_instant_opt_out_committed_after_the_cap_lock_stops_the_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, _child = _instant_family(pg_sessionmaker)
    _after_cap_lock(
        monkeypatch,
        lambda: ParentInstantEmailService(pg_sessionmaker).set_flag(parent, "paper_marked", False),
    )
    provider = _Provider()

    _deliver(pg_sessionmaker, provider)

    row = _row(pg_sessionmaker, parent)
    assert (row.status, row.last_error) == (EmailOutboxStatus.skipped, "preference_off")
    assert provider.calls == []


def test_a_change_an_unlink_committed_after_the_cap_lock_stops_the_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, child = _instant_family(pg_sessionmaker)
    _after_cap_lock(
        monkeypatch,
        lambda: ParentLinkService(pg_sessionmaker).unlink_with_event(child, parent),
    )
    provider = _Provider()

    _deliver(pg_sessionmaker, provider)

    # Claim order is oldest first: the instant row was queued before the unlink notice.
    with pg_sessionmaker() as session:
        row = session.scalars(
            sa.select(EmailOutbox).where(
                EmailOutbox.recipient_user_id == parent,
                EmailOutbox.template == "child_paper_marked",
            )
        ).one()
    assert (row.status, row.last_error) == (EmailOutboxStatus.skipped, "unlinked")
    assert provider.calls == []


def test_a_change_a_default_on_preference_switched_off_after_the_cap_lock_stops_the_mail(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The preference row does not exist yet: the writer inserts it, so there is no row to lock."""
    parent = _linked_template_parent(pg_sessionmaker)
    _after_cap_lock(
        monkeypatch,
        lambda: NotificationPreferencesService(pg_sessionmaker).set(parent, parent_link=False),
    )
    provider = _Provider()

    _deliver(pg_sessionmaker, provider)

    row = _row(pg_sessionmaker, parent)
    assert (row.status, row.last_error) == (EmailOutboxStatus.skipped, "preference_off")
    assert provider.calls == []


def test_control_without_a_change_the_mail_is_sent(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """Non-vacuity for the three tests above: with no writer in between, the row is sent."""
    parent, _child = _instant_family(pg_sessionmaker)
    provider = _Provider()

    _deliver(pg_sessionmaker, provider)

    assert _row(pg_sessionmaker, parent).status is EmailOutboxStatus.sent
    assert provider.calls == ["child_paper_marked"]


# -- a change waits for the handoff ------------------------------------------------------------


def _writers(
    sm: sessionmaker[Session], parent: uuid.UUID, child: uuid.UUID | None
) -> dict[str, Callable[[], object]]:
    return {
        "instant_flag": lambda: ParentInstantEmailService(sm).set_flag(
            parent, "paper_marked", False
        ),
        "unlink": lambda: ParentLinkService(sm).unlink_with_event(child, parent),
        "default_on_preference": lambda: NotificationPreferencesService(sm).set(
            parent, parent_link=False
        ),
    }


@pytest.mark.parametrize("writer", ["instant_flag", "unlink", "default_on_preference"])
def test_a_writer_waits_for_the_provider_handoff_to_finish(
    writer: str,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    if writer == "default_on_preference":
        parent, child = _linked_template_parent(pg_sessionmaker), None
    else:
        parent, child = _instant_family(pg_sessionmaker)
    provider = _Provider(hold=True)
    errors: list[BaseException] = []
    writer_done = threading.Event()

    def sweep() -> None:
        try:
            _deliver(pg_sessionmaker, provider)
        except BaseException as exc:
            errors.append(exc)

    def write() -> None:
        try:
            _writers(pg_sessionmaker, parent, child)[writer]()
        except BaseException as exc:
            errors.append(exc)
        finally:
            writer_done.set()

    sender = threading.Thread(target=sweep, daemon=True)
    sender.start()
    try:
        assert provider.entered.wait(WAIT), "the provider was never called"
        changer = threading.Thread(target=write, daemon=True)
        changer.start()
        # The change must still be waiting while the provider call is open.
        assert not writer_done.wait(BLOCKED_FOR), "the change committed during the handoff"
    finally:
        provider.release.set()
    sender.join(WAIT)
    assert writer_done.wait(WAIT), "the change never finished after the handoff"
    changer.join(WAIT)

    assert errors == []
    assert _row_for_template(pg_sessionmaker, parent).status is EmailOutboxStatus.sent


def _row_for_template(sm: sessionmaker[Session], parent: uuid.UUID) -> EmailOutbox:
    with sm() as session:
        return session.scalars(
            sa.select(EmailOutbox)
            .where(EmailOutbox.recipient_user_id == parent)
            .order_by(EmailOutbox.created_at, EmailOutbox.id)
        ).first()  # type: ignore[return-value]


def test_two_senders_and_two_writers_never_deadlock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The lock order (cap, then recipient; writers take only the recipient lock) has no cycle."""
    first, _ = _instant_family(pg_sessionmaker)
    second, _ = _instant_family(pg_sessionmaker)
    errors: list[BaseException] = []

    def run(action: Callable[[], object]) -> None:
        try:
            for _ in range(5):
                action()
        except BaseException as exc:
            errors.append(exc)

    actions: list[Callable[[], object]] = [
        lambda: _deliver(pg_sessionmaker, _Provider()),
        lambda: _deliver(pg_sessionmaker, _Provider()),
        lambda: ParentInstantEmailService(pg_sessionmaker).set_flag(first, "paper_marked", True),
        lambda: ParentInstantEmailService(pg_sessionmaker).set_flag(second, "paper_marked", True),
    ]
    threads = [threading.Thread(target=run, args=(a,), daemon=True) for a in actions]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT * 3)
    assert not any(t.is_alive() for t in threads), "a thread is still blocked"
    assert errors == []
