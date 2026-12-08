"""Alert storage and delivery against the migrated throwaway Postgres fixture."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
import structlog

from lemely.auth.email import MockEmailProvider
from lemely.db.models.reference_automation import AdminAlert, AdminAlertEmail
from lemely.reference_admin.alerts import (
    raise_alert,
    resolve_alert_by_id,
    resolve_alert_by_key,
    send_due,
)
from tests.auth_fakes import FakeEmailProvider
from tests.reference_admin_db import make_admin

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

    SM = sessionmaker[Session]

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _raise(
    session: Session, key: str, *, severity: str = "high", title: str = "Source check failed"
) -> uuid.UUID:
    return raise_alert(
        session,
        dedupe_key=key,
        kind="test_alert",
        severity=severity,
        title=title,
        body="Private row value: 4183",
        link="/reference?private_row_value=4183",
    )


def _add(
    sm: SM,
    key: str,
    *,
    severity: str = "high",
    at: datetime = NOW,
    title: str = "Source check failed",
) -> uuid.UUID:
    with sm.begin() as session:
        alert_id = _raise(session, key, severity=severity, title=title)
        row = session.get_one(AdminAlert, alert_id)
        row.created_at = row.last_seen_at = at
    return alert_id


def _row(sm: SM, alert_id: uuid.UUID) -> AdminAlert:
    with sm() as session:
        row = session.get_one(AdminAlert, alert_id)
        session.expunge(row)
        return row


@dataclass
class ResendLikeProvider(FakeEmailProvider):
    """Delivers each idempotency key once, as Resend does for 24 hours.

    ``timeouts`` accepted sends then raise, as a client timeout after acceptance does.
    """

    delivers_out_of_band: bool = True
    timeouts: int = 0
    attempts: list[str] = field(default_factory=list)

    def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
        self.attempts.append(idempotency_key)
        if idempotency_key not in {key for _, _, key in self.sent_admin_alerts}:
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)
        if self.timeouts:
            self.timeouts -= 1
            raise TimeoutError("simulated timeout after acceptance")


def _fill(sm: SM, provider: FakeEmailProvider, emails: int, *, severity: str = "high") -> None:
    """Send ``emails`` one-alert emails today, one minute apart, before NOW."""
    for minute in range(emails):
        at = NOW - timedelta(minutes=30 - minute)
        _add(sm, f"fill-{severity}-{minute}", severity=severity, at=at - HOUR)
        assert send_due(sm, provider, now=at) == 1


# --- storage ---------------------------------------------------------------


def test_repeat_updates_one_alert(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    first = _add(sm, "source")
    with sm.begin() as session:
        repeated = _raise(session, "source")
    assert repeated == first
    with sm() as session:
        row = session.scalars(sa.select(AdminAlert)).one()
        assert row.times == 2
        assert row.created_at == NOW
        assert row.last_seen_at > NOW


def test_repeat_escalates_normal_to_high_never_down(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "source", severity="normal")
    with sm.begin() as session:
        _raise(session, "source", severity="normal")
    assert _row(sm, alert_id).severity == "normal"
    with sm.begin() as session:
        _raise(session, "source", severity="high")
    assert _row(sm, alert_id).severity == "high"
    with sm.begin() as session:
        _raise(session, "source", severity="normal")
    assert _row(sm, alert_id).severity == "high"


# --- resolution ------------------------------------------------------------


def test_job_recovery_resolves_only_the_open_alert(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    old = _add(sm, "source")
    with sm.begin() as session:
        resolved = resolve_alert_by_key(session, "source")
        assert resolved is not None
        assert resolved.id == old
        assert resolved.resolved_by is None
        session.get_one(AdminAlert, old).resolved_at = NOW
    provider = FakeEmailProvider(delivers_out_of_band=True)
    assert send_due(sm, provider, now=NOW) == 0

    reopened = _add(sm, "source")
    assert reopened != old
    with sm.begin() as session:
        again = resolve_alert_by_key(session, "source")
        assert again is not None
        assert again.id == reopened
        assert resolve_alert_by_key(session, "source") is None
    assert _row(sm, old).resolved_at == NOW
    assert _row(sm, reopened).resolved_at is not None


def test_admin_resolution_records_one_audit(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "source")
    admin_id = make_admin(sm, "alerts-admin@example.com")
    for note in ("Reviewed the source", "Second click"):
        with sm.begin() as session:
            row = resolve_alert_by_id(session, alert_id, admin_id=admin_id, note=note)
            assert row is not None
            assert row.resolved_by == admin_id
            assert row.note == "Reviewed the source"
    with sm() as session:
        audit = session.execute(
            sa.text(
                "SELECT action, target_kind, admin_user_id, reason, after FROM admin_audit_log"
                " WHERE target_id = :id"
            ),
            {"id": alert_id},
        ).one()
    assert audit == (
        "admin.alert_resolve",
        "admin_alert",
        admin_id,
        "Reviewed the source",
        {"kind": "test_alert", "severity": "high", "times": 1},
    )


@pytest.mark.parametrize("note", [None, "  "])
def test_admin_resolution_without_note_has_default_reason(
    migrated_sessionmaker: SM, note: str | None
) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "source")
    admin_id = make_admin(sm, "alerts-admin@example.com")
    with sm.begin() as session:
        assert resolve_alert_by_id(session, alert_id, admin_id=admin_id, note=note) is not None
    with sm() as session:
        reason = session.execute(
            sa.text("SELECT reason FROM admin_audit_log WHERE target_id = :id"), {"id": alert_id}
        ).scalar_one()
    assert reason == "Resolved alert"


def test_resolving_an_unknown_id_returns_none(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "source")
    admin_id = make_admin(sm, "alerts-admin@example.com")
    with sm.begin() as session:
        assert resolve_alert_by_id(session, admin_id, admin_id=admin_id, note=None) is None
    assert _row(sm, alert_id).resolved_at is None


# --- delivery ----------------------------------------------------------------


def test_naive_now_is_rejected(migrated_sessionmaker: SM) -> None:
    provider = FakeEmailProvider(delivers_out_of_band=True)
    with pytest.raises(ValueError, match="timezone"):
        send_due(migrated_sessionmaker, provider, now=NOW.replace(tzinfo=None))


def test_two_ticks_send_once(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _add(sm, "first")
    _add(sm, "second")
    other_provider = FakeEmailProvider(delivers_out_of_band=True)

    class OverlappingProvider(FakeEmailProvider):
        def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
            assert send_due(sm, other_provider, now=NOW) == 0
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)

    provider = OverlappingProvider(delivers_out_of_band=True)
    assert send_due(sm, provider, now=NOW) == 2
    assert len(provider.sent_admin_alerts) == 1
    assert not other_provider.sent_admin_alerts
    with sm.begin() as session:
        _raise(session, "first")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=1)) == 0
    assert len(provider.sent_admin_alerts) == 1


def test_emailed_batch_is_not_retried(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _add(sm, "source")
    provider = FakeEmailProvider(delivers_out_of_band=True)
    assert send_due(sm, provider, now=NOW) == 1
    assert send_due(sm, provider, now=NOW + timedelta(minutes=11)) == 0
    assert len(provider.sent_admin_alerts) == 1


def test_second_batch_at_the_same_instant_waits(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _add(sm, "first")
    assert send_due(sm, provider, now=NOW) == 1
    _add(sm, "second")
    assert send_due(sm, provider, now=NOW) == 0
    assert send_due(sm, provider, now=NOW + timedelta(microseconds=1)) == 1


def test_send_failure_retries_and_never_fails_the_tick(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "source")
    provider = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)

    assert send_due(sm, provider, now=NOW) == 0
    row = _row(sm, alert_id)
    assert row.emailed_at is None
    assert row.email_claimed_at == NOW

    provider.raise_on_send = False
    assert send_due(sm, provider, now=NOW + timedelta(minutes=9, seconds=59)) == 0
    assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 1
    assert _row(sm, alert_id).emailed_at == NOW + timedelta(minutes=10)


def test_accepted_then_timeout_sends_one_email(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    first = _add(sm, "first")
    provider = ResendLikeProvider(timeouts=1)
    assert send_due(sm, provider, now=NOW) == 0

    late = _add(sm, "late", at=NOW + timedelta(minutes=5))
    assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 1
    assert len(provider.sent_admin_alerts) == 1
    assert provider.attempts[0] == provider.attempts[1]
    assert _row(sm, first).emailed_at == NOW + timedelta(minutes=10)
    assert _row(sm, late).emailed_at is None

    assert send_due(sm, provider, now=NOW + timedelta(minutes=11)) == 1
    assert len(provider.sent_admin_alerts) == 2
    assert provider.attempts[2] != provider.attempts[0]


def test_retry_keeps_the_key_when_a_member_was_resolved(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _add(sm, "kept", title="Kept alert")
    _add(sm, "gone", title="Gone alert")
    provider = ResendLikeProvider(raise_on_send=True)
    assert send_due(sm, provider, now=NOW) == 0
    with sm.begin() as session:
        assert resolve_alert_by_key(session, "gone") is not None
    provider.raise_on_send = False
    assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 2
    assert provider.attempts[0] == provider.attempts[1]
    _, body, _ = provider.sent_admin_alerts[0]
    assert "Kept alert" in body
    assert "Gone alert" not in body


def test_a_failed_batch_resolved_in_full_does_not_hold_up_new_alerts(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    _add(sm, "gone")
    provider = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    assert send_due(sm, provider, now=NOW) == 0
    with sm.begin() as session:
        assert resolve_alert_by_key(session, "gone") is not None
    fresh = _add(sm, "fresh")
    provider.raise_on_send = False
    assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 1
    assert _row(sm, fresh).emailed_at is not None


def test_resolved_alert_is_never_claimed(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    gone = _add(sm, "gone")
    with sm.begin() as session:
        assert resolve_alert_by_key(session, "gone") is not None
    _add(sm, "open")
    assert send_due(sm, FakeEmailProvider(delivers_out_of_band=True), now=NOW) == 1
    assert _row(sm, gone).email_claimed_at is None


def test_twelve_hours_of_post_acceptance_timeouts_is_one_email(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _add(sm, "source")
    provider = ResendLikeProvider(timeouts=10**6)
    for step in range(72):
        assert send_due(sm, provider, now=NOW + step * timedelta(minutes=10)) == 0
    assert len(provider.sent_admin_alerts) == 1
    assert len(set(provider.attempts)) == 1
    assert len(provider.attempts) == 72


def test_slow_send_overtaken_by_a_retry_is_marked_once(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "source")
    retry_at = NOW + timedelta(minutes=10)
    inner = FakeEmailProvider(delivers_out_of_band=True)

    class SlowProvider(FakeEmailProvider):
        def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
            assert send_due(sm, inner, now=retry_at) == 1
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)

    slow = SlowProvider(delivers_out_of_band=True)
    assert send_due(sm, slow, now=NOW) == 0
    assert _row(sm, alert_id).emailed_at == retry_at
    assert slow.sent_admin_alerts[0][2] == inner.sent_admin_alerts[0][2]


def test_high_is_immediate_normal_waits_an_hour(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    high = _add(sm, "high")
    normal = _add(sm, "normal", severity="normal")
    provider = FakeEmailProvider(delivers_out_of_band=True)

    assert send_due(sm, provider, now=NOW) == 1
    assert _row(sm, high).emailed_at == NOW
    assert _row(sm, normal).emailed_at is None
    assert send_due(sm, provider, now=NOW + timedelta(minutes=59, seconds=59)) == 0
    assert send_due(sm, provider, now=NOW + HOUR) == 1


def test_body_has_no_row_values_and_lists_high_first(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _add(sm, "private-dedupe-key", severity="normal", at=NOW - HOUR, title="Beta normal")
    with sm.begin() as session:
        _raise(session, "private-dedupe-key", severity="normal", title="Beta normal")
    _add(sm, "zeta", title="Zeta\n- forged line")
    _add(sm, "alpha", title="Alpha")
    provider = FakeEmailProvider(delivers_out_of_band=True)
    assert send_due(sm, provider, now=NOW) == 3
    subject, body, _ = provider.sent_admin_alerts[0]
    assert subject == "Lemely admin: 3 alerts need attention"
    assert body.splitlines()[2:5] == [
        "- Alpha (1 occurrence)",
        "- Zeta - forged line (1 occurrence)",
        "- Beta normal (2 occurrences)",
    ]
    assert "https://admin.lemelyig.com" in body
    assert "4183" not in body
    assert "private-dedupe-key" not in body


def test_mock_provider_marks_nothing_as_emailed(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "source")
    assert send_due(sm, MockEmailProvider(), now=NOW) == 0
    row = _row(sm, alert_id)
    assert row.emailed_at is None
    assert row.email_claimed_at is None
    assert send_due(sm, FakeEmailProvider(delivers_out_of_band=True), now=NOW) == 1


# --- daily cap -----------------------------------------------------------------


def test_seventh_email_waits_until_tomorrow(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 6)
    _add(sm, "seventh")
    assert send_due(sm, provider, now=NOW.replace(hour=23, minute=59)) == 0
    assert len(provider.sent_admin_alerts) == 6
    assert send_due(sm, provider, now=NOW.replace(day=2, hour=0)) == 1
    assert len(provider.sent_admin_alerts) == 7


def test_in_flight_sixth_email_reserves_the_last_slot(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 5)
    _add(sm, "sixth")

    class OverlappingProvider(FakeEmailProvider):
        def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
            _add(sm, "seventh")
            assert send_due(sm, provider, now=NOW + timedelta(seconds=1)) == 0
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)

    sixth = OverlappingProvider(delivers_out_of_band=True)
    assert send_due(sm, sixth, now=NOW) == 1
    assert len(sixth.sent_admin_alerts) == 1
    assert len(provider.sent_admin_alerts) == 5


def test_stale_unmarked_claim_still_counts_toward_the_cap(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 5)
    _add(sm, "sixth")
    assert send_due(sm, ResendLikeProvider(timeouts=1), now=NOW) == 0
    with sm.begin() as session:
        assert resolve_alert_by_key(session, "sixth") is not None
    _add(sm, "seventh")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=20)) == 0
    assert len(provider.sent_admin_alerts) == 5


def test_retrying_todays_batch_needs_no_new_slot(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = ResendLikeProvider()
    _fill(sm, provider, 5)
    sixth = _add(sm, "sixth")
    provider.timeouts = 1
    assert send_due(sm, provider, now=NOW) == 0
    assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 1
    assert _row(sm, sixth).emailed_at is not None
    _add(sm, "seventh")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=11)) == 0
    assert len(provider.sent_admin_alerts) == 6


def test_normal_mail_uses_four_slots_and_high_any(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 4, severity="normal")
    _add(sm, "normal", severity="normal", at=NOW - 2 * HOUR)
    with structlog.testing.capture_logs() as logs:
        assert send_due(sm, provider, now=NOW) == 0
    assert {
        "event": "admin_alert_cap_reached",
        "log_level": "info",
        "emails_today": 4,
        "normal_emails_today": 4,
        "due_alerts": 1,
        "high": False,
    } in logs

    _add(sm, "high-1")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=1)) == 2
    _add(sm, "high-2")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=2)) == 1
    _add(sm, "high-3")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=3)) == 0
    assert len(provider.sent_admin_alerts) == 6


def test_a_retry_whose_high_was_resolved_keeps_its_slot_and_new_high_follows(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 4, severity="normal")
    _add(sm, "normal", severity="normal", at=NOW - 2 * HOUR)
    _add(sm, "high")
    provider.raise_on_send = True
    assert send_due(sm, provider, now=NOW) == 0
    with sm.begin() as session:
        assert resolve_alert_by_key(session, "high") is not None
    new_high = _add(sm, "new-high", at=NOW + timedelta(minutes=5))
    provider.raise_on_send = False
    assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 2
    assert send_due(sm, provider, now=NOW + timedelta(minutes=11)) == 1
    assert _row(sm, new_high).emailed_at == NOW + timedelta(minutes=11)
    assert len(provider.sent_admin_alerts) == 6


def test_a_capped_retry_from_yesterday_lets_new_alerts_through(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 4, severity="normal")
    old = _add(sm, "yesterday", severity="normal", at=NOW - 48 * HOUR, title="Old alert")
    with sm.begin() as session:
        session.get_one(AdminAlert, old).email_claimed_at = NOW - 24 * HOUR
    _add(sm, "high", title="New high alert")
    assert send_due(sm, provider, now=NOW) == 1
    _, body, _ = provider.sent_admin_alerts[-1]
    assert "New high alert" in body
    assert "Old alert" not in body
    assert _row(sm, old).email_claimed_at == NOW - 24 * HOUR


@pytest.mark.parametrize("kept_touched_last", [False, True])
def test_yesterdays_retry_is_capped_by_its_open_alerts_only(
    migrated_sessionmaker: SM, kept_touched_last: bool
) -> None:
    """Either row order: the resolved high member never earns the batch a high slot."""
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 4, severity="normal")
    for key, severity in (("gone-high", "high"), ("kept", "normal")):
        alert_id = _add(sm, key, severity=severity, at=NOW - 48 * HOUR)
        with sm.begin() as session:
            session.get_one(AdminAlert, alert_id).email_claimed_at = NOW - 24 * HOUR
    with sm.begin() as session:
        assert resolve_alert_by_key(session, "gone-high") is not None
    if kept_touched_last:
        # Rewrites "kept" after the resolved high, so the claim returns the high first.
        with sm.begin() as session:
            _raise(session, "kept", severity="normal")
    with structlog.testing.capture_logs() as logs:
        assert send_due(sm, provider, now=NOW) == 0
    assert len(provider.sent_admin_alerts) == 4
    assert [log["due_alerts"] for log in logs if "due_alerts" in log] == [1]


def test_an_older_resolved_failure_does_not_hide_a_later_retry(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    _add(sm, "gone")
    assert send_due(sm, provider, now=NOW) == 0
    later = _add(sm, "later", at=NOW + timedelta(minutes=1))
    assert send_due(sm, provider, now=NOW + timedelta(minutes=1)) == 0
    with sm.begin() as session:
        assert resolve_alert_by_key(session, "gone") is not None
    provider.raise_on_send = False
    assert send_due(sm, provider, now=NOW + timedelta(minutes=11)) == 1
    assert _row(sm, later).emailed_at == NOW + timedelta(minutes=11)


def test_escalating_a_mailed_normal_alert_mails_it_again(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = ResendLikeProvider()
    alert_id = _add(sm, "source", severity="normal", at=NOW - 2 * HOUR)
    assert send_due(sm, provider, now=NOW) == 1
    with sm.begin() as session:
        _raise(session, "source", severity="normal")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=1)) == 0
    with sm.begin() as session:
        _raise(session, "source", severity="high")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=2)) == 1
    assert _row(sm, alert_id).emailed_at == NOW + timedelta(minutes=2)
    with sm.begin() as session:
        _raise(session, "source", severity="high")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=3)) == 0
    assert len(provider.sent_admin_alerts) == 2


def test_escalating_an_unsent_claimed_alert_mails_its_batch_as_high(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    _add(sm, "a", severity="normal", at=NOW - 2 * HOUR)
    _add(sm, "b", severity="normal", at=NOW - 2 * HOUR)
    provider = ResendLikeProvider(timeouts=1)
    assert send_due(sm, provider, now=NOW) == 0
    with sm.begin() as session:
        _raise(session, "a", severity="high")
    assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 2
    assert provider.attempts[0] != provider.attempts[1]
    assert len(provider.sent_admin_alerts) == 2
    assert send_due(sm, provider, now=NOW + timedelta(minutes=20)) == 0


@contextmanager
def _resolve_all_before_claim(sm: SM) -> Iterator[list[str]]:
    """Resolve every alert from another connection just before the claim UPDATE."""
    engine = sm.kw["bind"]
    fired: list[str] = []

    def resolve_all(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if fired or "SET email_claimed_at" not in statement:
            return
        fired.append(statement)
        with engine.begin() as other:
            other.execute(sa.update(AdminAlert).values(resolved_at=sa.func.now()))

    sa.event.listen(engine, "before_cursor_execute", resolve_all)
    try:
        yield fired
    finally:
        sa.event.remove(engine, "before_cursor_execute", resolve_all)


def test_new_batch_resolved_before_its_claim_sends_nothing(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "only")
    provider = FakeEmailProvider(delivers_out_of_band=True)
    with _resolve_all_before_claim(sm) as fired:
        assert send_due(sm, provider, now=NOW) == 0
    assert fired
    assert provider.sent_admin_alerts == []
    assert _row(sm, alert_id).email_claimed_at is None


def test_retry_resolved_before_its_claim_sends_nothing(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "only")
    provider = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    assert send_due(sm, provider, now=NOW) == 0
    provider.raise_on_send = False
    with _resolve_all_before_claim(sm) as fired:
        assert send_due(sm, provider, now=NOW + timedelta(minutes=10)) == 0
    assert fired
    assert provider.sent_admin_alerts == []
    assert _row(sm, alert_id).email_claimed_at == NOW


def test_a_sender_holding_the_lock_keeps_the_other_out(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _fill(sm, provider, 5)
    _add(sm, "sixth")
    engine = sm.kw["bind"]
    with engine.connect() as other_sender, other_sender.begin():
        other_sender.execute(
            sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": "lemely.admin_alerts.email"},
        )
        assert send_due(sm, provider, now=NOW) == 0
    assert len(provider.sent_admin_alerts) == 5
    assert send_due(sm, provider, now=NOW + timedelta(seconds=1)) == 1


# --- send log, marks and stale order (review round 4) --------------------------

MINUTE = timedelta(minutes=1)


@pytest.mark.parametrize("send_high", [False, True])
def test_one_key_cycled_all_day_stays_within_the_cap(
    migrated_sessionmaker: SM, send_high: bool
) -> None:
    """Raise, send, escalate (and send), resolve: each cycle makes a new row."""
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    normal = high = 0
    for cycle in range(12):
        at = NOW + cycle * 5 * MINUTE
        _add(sm, "source", severity="normal", at=at - 2 * HOUR)
        normal += send_due(sm, provider, now=at)
        with sm.begin() as session:
            _raise(session, "source", severity="high")
        if send_high:
            high += send_due(sm, provider, now=at + MINUTE)
        with sm.begin() as session:
            assert resolve_alert_by_key(session, "source") is not None
    assert (normal, high) == ((3, 3) if send_high else (4, 0))
    assert len(provider.sent_admin_alerts) == normal + high


def test_escalation_during_a_send_mails_the_high_alert(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    alert_id = _add(sm, "a", severity="normal", at=NOW - 2 * HOUR)

    class EscalatingProvider(FakeEmailProvider):
        def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
            if not self.sent_admin_alerts:
                with sm.begin() as session:
                    _raise(session, "a", severity="high")
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)

    provider = EscalatingProvider(delivers_out_of_band=True)
    assert send_due(sm, provider, now=NOW) == 0
    assert _row(sm, alert_id).emailed_at is None
    assert send_due(sm, provider, now=NOW + 10 * MINUTE) == 1
    keys = [key for _, _, key in provider.sent_admin_alerts]
    assert len(keys) == 2
    assert keys[0] != keys[1]
    assert _row(sm, alert_id).emailed_at == NOW + 10 * MINUTE


def test_a_slow_send_never_marks_a_newer_batchs_rows(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    _add(sm, "a", severity="normal", at=NOW - 2 * HOUR)
    resend = ResendLikeProvider()

    class SlowProvider(FakeEmailProvider):
        def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
            # Meanwhile: the retry mails "a", "a" is raised to high and goes out with
            # "c" in a newer batch whose send is accepted but times out.
            assert send_due(sm, resend, now=NOW + 10 * MINUTE) == 1
            with sm.begin() as session:
                _raise(session, "a", severity="high")
            _add(sm, "c", at=NOW + 10 * MINUTE)
            resend.timeouts = 1
            assert send_due(sm, resend, now=NOW + 11 * MINUTE) == 0
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)

    assert send_due(sm, SlowProvider(delivers_out_of_band=True), now=NOW) == 0
    assert send_due(sm, resend, now=NOW + 21 * MINUTE) == 2
    assert len(resend.sent_admin_alerts) == 2
    assert len(set(resend.attempts)) == 2


def test_a_later_stale_high_batch_goes_before_an_older_normal_one(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    failing = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    _add(sm, "old", severity="normal", at=NOW - 4 * HOUR, title="Old normal")
    # Failed 5 min before the high alert arrives, so not yet due for a retry then.
    assert send_due(sm, failing, now=NOW - HOUR - 5 * MINUTE) == 0
    high = _add(sm, "high", at=NOW - HOUR, title="Urgent")
    assert send_due(sm, failing, now=NOW - HOUR) == 0

    class RejectsOld(FakeEmailProvider):
        def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
            if "Old normal" in text_body:
                raise TimeoutError("simulated")
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)

    provider = RejectsOld(delivers_out_of_band=True)
    assert [send_due(sm, provider, now=NOW + tick * MINUTE) for tick in range(5)] == [1, 0, 0, 0, 0]
    assert _row(sm, high).emailed_at == NOW


def test_a_capped_stale_batch_does_not_hide_a_later_one(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    day = NOW.replace(hour=0)
    failing = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _add(sm, "yesterday", severity="normal", at=day - 3 * HOUR)
    assert send_due(sm, failing, now=day - 5 * MINUTE) == 0
    for minute in range(4):
        _add(sm, f"fill-{minute}", severity="normal", at=day - 2 * HOUR)
        assert send_due(sm, provider, now=day + minute * MINUTE) == 1
    high = _add(sm, "high", at=day + 4 * MINUTE)
    assert send_due(sm, failing, now=day + 4 * MINUTE) == 0
    ticks = [send_due(sm, provider, now=day + (20 + tick) * MINUTE) for tick in range(5)]
    assert ticks == [1, 0, 0, 0, 0]
    assert _row(sm, high).emailed_at == day + 20 * MINUTE
    assert len(provider.sent_admin_alerts) == 5


def test_a_repeat_shows_its_latest_title_and_body_and_keeps_its_claim(
    migrated_sessionmaker: SM,
) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    alert_id = _add(sm, "a", severity="normal", at=NOW - 2 * HOUR, title="3 rows changed")
    assert send_due(sm, provider, now=NOW) == 1
    with sm.begin() as session:
        raise_alert(
            session,
            dedupe_key="a",
            kind="test_alert",
            severity="normal",
            title="7 rows changed",
            body="Latest run: 7 rows",
            link=None,
        )
    row = _row(sm, alert_id)
    assert (row.title, row.body, row.times) == ("7 rows changed", "Latest run: 7 rows", 2)
    assert (row.email_claimed_at, row.emailed_at) == (NOW, NOW)
    assert send_due(sm, provider, now=NOW + HOUR) == 0


def test_the_send_log_records_each_email(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    provider = FakeEmailProvider(delivers_out_of_band=True)
    alert_id = _add(sm, "a")
    assert send_due(sm, provider, now=NOW) == 1
    with sm() as session:
        entry = session.scalars(sa.select(AdminAlertEmail)).one()
    assert entry.idempotency_key == provider.sent_admin_alerts[0][2]
    assert (entry.claimed_at, entry.sent_at, entry.severity_high) == (NOW, NOW, True)
    assert entry.alert_ids == [alert_id]


def test_a_retry_after_an_accepted_send_still_marks(migrated_sessionmaker: SM) -> None:
    """The first send is accepted while its retry times out: the log row is sent once."""
    sm = migrated_sessionmaker
    alert_id = _add(sm, "a")
    resend = ResendLikeProvider()

    class SlowProvider(FakeEmailProvider):
        def send_admin_alert(self, subject: str, text_body: str, *, idempotency_key: str) -> None:
            resend.timeouts = 1
            assert send_due(sm, resend, now=NOW + 10 * MINUTE) == 0
            super().send_admin_alert(subject, text_body, idempotency_key=idempotency_key)

    assert send_due(sm, SlowProvider(delivers_out_of_band=True), now=NOW) == 0
    assert send_due(sm, resend, now=NOW + 20 * MINUTE) == 1
    assert _row(sm, alert_id).emailed_at == NOW + 20 * MINUTE
    assert len(resend.sent_admin_alerts) == 1


def test_a_capped_older_retry_lets_todays_retry_through(migrated_sessionmaker: SM) -> None:
    sm = migrated_sessionmaker
    day = NOW.replace(hour=0)
    failing = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    provider = FakeEmailProvider(delivers_out_of_band=True)
    _add(sm, "yesterday", severity="normal", at=day - 3 * HOUR)
    assert send_due(sm, failing, now=day - 5 * MINUTE) == 0
    for minute in range(3):
        _add(sm, f"fill-{minute}", severity="normal", at=day - 2 * HOUR)
        assert send_due(sm, provider, now=day + minute * MINUTE) == 1
    today = _add(sm, "today", severity="normal", at=day - 2 * HOUR)
    assert send_due(sm, failing, now=day + 3 * MINUTE) == 0
    assert send_due(sm, provider, now=day + 20 * MINUTE) == 1
    assert _row(sm, today).emailed_at == day + 20 * MINUTE


def test_mailed_open_claims_do_not_crowd_out_a_retry(migrated_sessionmaker: SM) -> None:
    """Only unmarked claims take the retries one tick tries."""
    sm = migrated_sessionmaker
    for minute in range(12):
        alert_id = _add(sm, f"mailed-{minute}", at=NOW - 3 * HOUR)
        with sm.begin() as session:
            row = session.get_one(AdminAlert, alert_id)
            row.email_claimed_at = row.emailed_at = NOW - 3 * HOUR + minute * MINUTE
    late = _add(sm, "late", severity="normal", at=NOW - 3 * HOUR)
    failing = FakeEmailProvider(delivers_out_of_band=True, raise_on_send=True)
    assert send_due(sm, failing, now=NOW - HOUR) == 0
    assert send_due(sm, FakeEmailProvider(delivers_out_of_band=True), now=NOW) == 1
    assert _row(sm, late).emailed_at == NOW
