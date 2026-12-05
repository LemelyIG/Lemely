"""Admin alerts: one open row per dedupe key, mailed to the team in small batches.

The inbox row carries the full ``body`` and ``link``. The email carries only alert
titles, occurrence counts and the fixed console address, so a row value, an
exception or a secret never leaves the database by mail. Callers therefore write
titles from fixed wording, never from row values.

Delivery is claim, send, mark. The alerts of one batch share one ``email_claimed_at``
value, and each claim of a new email appends an ``admin_alert_emails`` row: the daily
cap counts those rows only, so no later change to an alert takes an email off the count.
A batch left unmarked (the send failed, timed out, or the mark failed) is retried as
the same batch under the same idempotency key, derived from its alert ids and
severities, so a mail the provider already accepted is not delivered twice. The mark
touches only rows still in that claim with the severity it mailed. Resend keeps a key
for 24 hours, so a batch retried later than that may be delivered twice.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from lemely.db.models.reference_automation import AdminAlert, AdminAlertEmail
from lemely.reference_admin.drafts import write_audit
from lemely.reference_admin.limits import ALERT_EMAILS_PER_DAY

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.auth.email import EmailProvider

log = structlog.get_logger(__name__)

ADMIN_CONSOLE_URL: Final = "https://admin.lemelyig.com"
#: A normal alert is mailed only once it has stayed open this long.
NORMAL_DELAY: Final = timedelta(hours=1)
#: A claimed batch whose send failed (or never finished) is retried after this.
RETRY_AFTER: Final = timedelta(minutes=10)
#: Daily emails a batch without a high alert may use; high alerts may use any left.
NORMAL_EMAILS_PER_DAY: Final = 4
#: Stale batches one tick tries before new alerts (high batches first).
RETRIES_PER_TICK: Final = 12
_LOCK_NAME: Final = "lemely.admin_alerts.email"
_RESOLVED_REASON: Final = "Resolved alert"


def raise_alert(
    session: Session,
    *,
    dedupe_key: str,
    kind: str,
    severity: str,
    title: str,
    body: str,
    link: str | None,
) -> uuid.UUID:
    """Open an alert, or count a repeat of the open one with the same ``dedupe_key``.

    A repeat bumps ``times`` and ``last_seen_at``, takes the latest ``title`` and
    ``body``, and raises a normal alert to high
    (never back down). An alert already mailed is not mailed again while it stays
    open. The caller commits.
    """
    stmt = insert(AdminAlert).values(
        dedupe_key=dedupe_key,
        kind=kind,
        severity=severity,
        title=title,
        body=body,
        link=link,
    )
    # A mailed normal alert raised to high goes out again in the next batch. One
    # claimed but not yet marked stays in its batch, whose retry key then changes.
    remail = sa.and_(
        stmt.excluded.severity == "high",
        AdminAlert.severity != "high",
        AdminAlert.emailed_at.is_not(None),
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[AdminAlert.dedupe_key],
        index_where=AdminAlert.resolved_at.is_(None),
        set_={
            "times": AdminAlert.times + 1,
            "last_seen_at": sa.func.now(),
            # The latest run's wording; the claim stays unless the severity escalates.
            "title": stmt.excluded.title,
            "body": stmt.excluded.body,
            "severity": sa.case(
                (stmt.excluded.severity == "high", "high"), else_=AdminAlert.severity
            ),
            "emailed_at": sa.case((remail, None), else_=AdminAlert.emailed_at),
            "email_claimed_at": sa.case((remail, None), else_=AdminAlert.email_claimed_at),
        },
    )
    alert_id: uuid.UUID = session.execute(stmt.returning(AdminAlert.id)).scalar_one()
    return alert_id


def resolve_alert_by_id(
    session: Session, alert_id: uuid.UUID, *, admin_id: uuid.UUID, note: str | None
) -> AdminAlert | None:
    """An admin closes an alert. Returns ``None`` for an unknown id.

    An alert already resolved is returned unchanged; only the first resolution is
    audited. The caller commits.
    """
    row = session.scalars(
        sa.update(AdminAlert)
        .where(AdminAlert.id == alert_id, AdminAlert.resolved_at.is_(None))
        .values(resolved_at=sa.func.now(), resolved_by=admin_id, note=note)
        .returning(AdminAlert)
    ).one_or_none()
    if row is None:
        return session.get(AdminAlert, alert_id)
    write_audit(
        session,
        action="admin.alert_resolve",
        target_kind="admin_alert",
        target_id=row.id,
        admin_id=admin_id,
        reason=note if note and note.strip() else _RESOLVED_REASON,
        facts={"kind": row.kind, "severity": row.severity, "times": row.times},
    )
    return row


def resolve_alert_by_key(session: Session, dedupe_key: str) -> AdminAlert | None:
    """A job that recovered closes its open alert. Returns ``None`` when none is open.

    The caller commits.
    """
    return session.scalars(
        sa.update(AdminAlert)
        .where(AdminAlert.dedupe_key == dedupe_key, AdminAlert.resolved_at.is_(None))
        .values(resolved_at=sa.func.now())
        .returning(AdminAlert)
    ).one_or_none()


@dataclass(frozen=True)
class _Batch:
    #: (id, severity) of every member, resolved ones too.
    members: list[tuple[uuid.UUID, str]]
    #: (title, times) of each still-open alert, high ones first.
    lines: list[tuple[str, int]]
    #: The members' shared ``email_claimed_at``.
    claimed_at: datetime
    #: Its ``admin_alert_emails`` row.
    log_id: uuid.UUID

    @property
    def ids(self) -> list[uuid.UUID]:
        return [alert_id for alert_id, _ in self.members]

    @property
    def idempotency_key(self) -> str:
        return _idempotency_key(self.members)


def _idempotency_key(members: list[tuple[uuid.UUID, str]]) -> str:
    # Stable across retries; an escalation to high makes it a new email.
    joined = ",".join(sorted(f"{alert_id}:{severity}" for alert_id, severity in members))
    return f"lemely-admin-alerts-{hashlib.sha256(joined.encode()).hexdigest()}"


def send_due(sm: sessionmaker[Session], provider: EmailProvider, *, now: datetime) -> int:
    """Send at most one email; return how many alerts it marked emailed.

    Unmarked batches older than :data:`RETRY_AFTER` are tried first, high ones first.
    Then the due alerts go out: open, never claimed, and high or open for
    :data:`NORMAL_DELAY`. At most :data:`ALERT_EMAILS_PER_DAY` emails per UTC day, of
    which batches with no open high alert use at most :data:`NORMAL_EMAILS_PER_DAY`.
    A retry under a key already mailed today keeps its slot; a batch the cap holds
    back leaves the next one free to go. A batch whose alerts were all resolved is
    never sent. Never raises on a database or provider failure: the claim stays and
    the batch is retried. An offline provider sends nothing and claims nothing.
    """
    if now.utcoffset() is None:
        raise ValueError("send_due needs a timezone-aware now")
    if not provider.delivers_out_of_band:
        return 0
    try:
        batch = _claim(sm, now)
    except SQLAlchemyError as exc:
        log.warning("admin_alert_claim_failed", error_type=type(exc).__name__)
        return 0
    if batch is None:
        return 0
    subject, text_body = _compose(batch.lines)
    try:
        provider.send_admin_alert(subject, text_body, idempotency_key=batch.idempotency_key)
    except Exception as exc:
        # Type name only: provider errors can echo the request.
        log.warning("admin_alert_send_failed", error_type=type(exc).__name__)
        return 0
    try:
        with sm.begin() as session:
            # Only rows still in this claim, as mailed: a newer claim or an escalation
            # since then belongs to another email.
            marked = session.execute(
                sa.update(AdminAlert)
                .where(
                    sa.tuple_(AdminAlert.id, AdminAlert.severity).in_(batch.members),
                    AdminAlert.email_claimed_at == batch.claimed_at,
                    AdminAlert.emailed_at.is_(None),
                )
                .values(emailed_at=now)
                .returning(AdminAlert.id),
                execution_options={"synchronize_session": False},
            ).all()
            session.execute(
                sa.update(AdminAlertEmail)
                .where(AdminAlertEmail.id == batch.log_id, AdminAlertEmail.sent_at.is_(None))
                .values(sent_at=now),
                execution_options={"synchronize_session": False},
            )
    except SQLAlchemyError as exc:
        log.warning("admin_alert_mark_failed", error_type=type(exc).__name__)
        return 0
    return len(marked)


def _claim(sm: sessionmaker[Session], now: datetime) -> _Batch | None:
    """Claim the next batch under ``now``, or ``None`` when nothing may be sent.

    The advisory lock makes the cap read and the claim one step across senders; it is
    released before any provider I/O.
    """
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    with sm.begin() as session:
        if not session.execute(
            sa.select(sa.func.pg_try_advisory_xact_lock(sa.func.hashtextextended(_LOCK_NAME, 0)))
        ).scalar_one():
            return None
        # Alert rows tell batches apart by claim time: never two under one time.
        if session.execute(
            sa.select(sa.exists().where(AdminAlert.email_claimed_at == now))
        ).scalar_one():
            return None

        stale_open = session.execute(
            sa.select(AdminAlert.email_claimed_at)
            .where(
                AdminAlert.emailed_at.is_(None),
                AdminAlert.resolved_at.is_(None),
                AdminAlert.email_claimed_at <= now - RETRY_AFTER,
            )
            .group_by(AdminAlert.email_claimed_at)
            .order_by(
                sa.func.bool_or(AdminAlert.severity == "high").desc(),
                AdminAlert.email_claimed_at,
            )
            .limit(RETRIES_PER_TICK)
        ).scalars()
        candidates: list[tuple[sa.ColumnElement[bool], ...]] = [
            # The whole earlier batch, resolved members too: its ids are its key.
            (AdminAlert.email_claimed_at == stale_at, AdminAlert.emailed_at.is_(None))
            for stale_at in stale_open
        ]
        candidates.append(
            (
                AdminAlert.email_claimed_at.is_(None),
                AdminAlert.resolved_at.is_(None),
                sa.or_(AdminAlert.severity == "high", AdminAlert.created_at <= now - NORMAL_DELAY),
            )
        )
        for members in candidates:
            batch = _claim_rows(session, members, now, day_start)
            if batch is not None:
                return batch
    return None


def _claim_rows(
    session: Session,
    members: tuple[sa.ColumnElement[bool], ...],
    now: datetime,
    day_start: datetime,
) -> _Batch | None:
    """Claim ``members`` under ``now`` and log the email.

    Undone, returning ``None``, when none is still open or the email needs a slot the
    cap has not left. A key already logged today reuses its row and slot.
    """
    with session.begin_nested() as savepoint:
        claimed = session.execute(
            sa.update(AdminAlert)
            .where(*members)
            .values(email_claimed_at=now)
            .returning(
                AdminAlert.id,
                AdminAlert.title,
                AdminAlert.times,
                AdminAlert.severity,
                AdminAlert.resolved_at,
            ),
            execution_options={"synchronize_session": False},
        ).all()
        open_rows = sorted(
            (row for row in claimed if row.resolved_at is None),
            key=lambda row: (row.severity != "high", row.title),
        )
        if not open_rows:
            # Resolved since: never send an empty email.
            savepoint.rollback()
            return None
        batch_members = [(row.id, row.severity) for row in claimed]
        key = _idempotency_key(batch_members)
        log_id = session.execute(
            sa.select(AdminAlertEmail.id)
            .where(AdminAlertEmail.idempotency_key == key, AdminAlertEmail.claimed_at >= day_start)
            .limit(1)
        ).scalar_one_or_none()
        if log_id is None:
            high = open_rows[0].severity == "high"
            if _capped(session, day_start, due=len(open_rows), high=high):
                savepoint.rollback()
                return None
            log_id = session.execute(
                sa.insert(AdminAlertEmail)
                .values(
                    idempotency_key=key,
                    claimed_at=now,
                    severity_high=high,
                    alert_ids=[row.id for row in claimed],
                )
                .returning(AdminAlertEmail.id)
            ).scalar_one()
    return _Batch(
        members=batch_members,
        lines=[(row.title, row.times) for row in open_rows],
        claimed_at=now,
        log_id=log_id,
    )


def _capped(session: Session, day_start: datetime, *, due: int, high: bool) -> bool:
    """Whether a new email must wait for tomorrow; logs counts when it must."""
    emails, normal = session.execute(
        sa.select(
            sa.func.count(), sa.func.count().filter(sa.not_(AdminAlertEmail.severity_high))
        ).where(AdminAlertEmail.claimed_at >= day_start)
    ).one()
    if emails < ALERT_EMAILS_PER_DAY and (high or normal < NORMAL_EMAILS_PER_DAY):
        return False
    log.info(
        "admin_alert_cap_reached",
        emails_today=emails,
        normal_emails_today=normal,
        due_alerts=due,
        high=high,
    )
    return True


def _compose(lines: list[tuple[str, int]]) -> tuple[str, str]:
    """Subject and body from titles and counts only."""
    count = len(lines)
    noun = "alert needs" if count == 1 else "alerts need"
    subject = f"Lemely admin: {count} {noun} attention"
    body = ["These Lemely admin alerts need a look:", ""]
    for title, times in lines:
        occurrences = f"{times} occurrence{'s' if times != 1 else ''}"
        body.append(f"- {' '.join(title.split())} ({occurrences})")
    body += ["", f"Open the admin console: {ADMIN_CONSOLE_URL}"]
    return subject, "\n".join(body)


__all__ = [
    "ADMIN_CONSOLE_URL",
    "raise_alert",
    "resolve_alert_by_id",
    "resolve_alert_by_key",
    "send_due",
]
