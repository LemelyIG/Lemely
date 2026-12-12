"""The admin view of the missing-pages switches, and their audit history (B8 S6; review M5).

``feature_switches`` keeps only the last change (who, when, why); v17 §6.1 asks for switching
"admin-only with an audit trail". This module keeps that trail as append-only rows in the
existing ``admin_audit_log`` table (migration 0057), written by the caller in the same
transaction as the change it records:

* ``target_kind`` is ``feature_switch``; ``action`` is ``switch_on``, ``switch_off`` or
  ``drain``.
* A switch row is keyed by its name, but ``target_id`` is a ``uuid``. It is
  :func:`switch_target_id`: ``uuid5(SWITCH_TARGET_NAMESPACE, name)``, fixed forever (changing
  the namespace would orphan every stored row), so ``ix_admin_audit_log_target`` serves a
  per-switch lookup.
* ``before`` and ``after`` hold ``{enabled, draining, epoch}``. A drain writes one row per
  committed batch, inside that batch's transaction (so no committed work is ever unaudited);
  its ``after`` adds that batch's counts and the ``callId`` shared by every batch of one call.
* :func:`history_page` folds a call's batch rows into one entry: first row's ``before``, last
  row's ``after`` with ``records`` summed, first and last time.

The user purge needs nothing new: it deletes a purged admin's rows through ``admin_user_id``
(as for every other kind), and a ``feature_switch`` target names no row it deletes, so it is not
in ``user_purge.AUDIT_TARGET_TABLES``.

There is no ORM model for ``admin_audit_log`` on this base, so the table is declared here in
Core, on its own ``MetaData`` (never part of ``Base.metadata``, so ``create_all`` and
autogenerate do not see it). None of these functions commits.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by

from lemely.db.missing_pages_repo import MAIN_SWITCH, MCQ_SWITCH
from lemely.db.models.missing_pages import FeatureSwitch
from lemely.db.models.users import User

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from lemely.db.missing_pages_repo import Switch

#: The switches, in the order the dashboard shows them.
SWITCH_NAMES: Final = (MAIN_SWITCH, MCQ_SWITCH)
TARGET_KIND: Final = "feature_switch"
#: An audit row's ``before`` / ``after`` JSON: flat switch state and drain totals.
type AuditState = dict[str, bool | int | str]
#: What a switch audit row records.
type Action = Literal["switch_on", "switch_off", "drain"]
#: ``uuid5(NAMESPACE_DNS, "feature-switch.admin-audit.lemely")``. Never change it.
SWITCH_TARGET_NAMESPACE: Final = uuid.UUID("5658ceb3-6ec4-5330-bf4f-b91fae7a32c3")
HISTORY_PAGE_SIZE: Final = 25


def switch_target_id(name: str) -> uuid.UUID:
    """The ``admin_audit_log.target_id`` of a switch: a fixed uuid5 of its name."""
    return uuid.uuid5(SWITCH_TARGET_NAMESPACE, name)


_SWITCH_BY_TARGET: Final = {switch_target_id(name): name for name in SWITCH_NAMES}

_metadata = sa.MetaData()
admin_audit_log: Final = sa.Table(
    "admin_audit_log",
    _metadata,
    sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
    sa.Column("admin_user_id", sa.UUID(), nullable=False),
    sa.Column("action", sa.String(64), nullable=False),
    sa.Column("target_kind", sa.String(32), nullable=False),
    sa.Column("target_id", sa.UUID(), nullable=False),
    sa.Column("reason", sa.Text(), nullable=False),
    sa.Column("before", JSONB(), nullable=True),
    sa.Column("after", JSONB(), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

#: The name shown for an admin: the display name, else the email.
_ADMIN_NAME: Final = sa.func.coalesce(
    sa.func.nullif(sa.func.btrim(User.display_name), ""), User.email
)


def state_of(switch: Switch) -> AuditState:
    """``{enabled, draining, epoch}`` of a locked switch, as the audit row stores it."""
    return {
        "enabled": switch.enabled,
        "draining": switch.pending_drain_epoch is not None,
        "epoch": switch.epoch,
    }


@dataclass(frozen=True, slots=True)
class SwitchView:
    """One switch as the dashboard shows it; ``missing`` is an absent row (off)."""

    name: str
    enabled: bool
    draining: bool
    epoch: int
    changed_at: datetime | None
    changed_by_id: uuid.UUID | None
    changed_by_name: str | None
    missing: bool


def read_switches(session: Session) -> list[SwitchView]:
    """Both switches, main then MCQ, with who changed each last. Takes no lock."""
    stmt = (
        sa.select(
            FeatureSwitch.name,
            FeatureSwitch.enabled,
            FeatureSwitch.pending_drain_epoch,
            FeatureSwitch.epoch,
            FeatureSwitch.changed_at,
            FeatureSwitch.changed_by,
            _ADMIN_NAME.label("admin_name"),
        )
        .outerjoin(User, User.id == FeatureSwitch.changed_by)
        .where(FeatureSwitch.name.in_(SWITCH_NAMES))
    )
    rows = {row.name: row for row in session.execute(stmt)}
    views: list[SwitchView] = []
    for name in SWITCH_NAMES:
        row = rows.get(name)
        if row is None:
            views.append(SwitchView(name, False, False, 0, None, None, None, missing=True))
            continue
        views.append(
            SwitchView(
                name=name,
                enabled=row.enabled,
                draining=row.pending_drain_epoch is not None,
                epoch=row.epoch,
                changed_at=row.changed_at,
                changed_by_id=row.changed_by,
                changed_by_name=row.admin_name if row.changed_by is not None else None,
                missing=False,
            )
        )
    return views


def read_switch(session: Session, name: str) -> SwitchView:
    """One switch (``name`` must be one of :data:`SWITCH_NAMES`)."""
    return next(view for view in read_switches(session) if view.name == name)


def record(
    session: Session,
    *,
    admin_id: uuid.UUID,
    action: Action,
    switch: str,
    reason: str,
    before: AuditState | None,
    after: AuditState | None,
) -> None:
    """Append one audit row for ``switch`` in the caller's transaction.

    ``created_at`` is the statement's wall clock (``clock_timestamp()``), not the transaction
    start, so rows written later in one long request still sort after earlier ones.
    """
    session.execute(
        sa.insert(admin_audit_log).values(
            admin_user_id=admin_id,
            action=action,
            target_kind=TARGET_KIND,
            target_id=switch_target_id(switch),
            reason=reason,
            before=before,
            after=after,
            created_at=sa.func.clock_timestamp(),
        )
    )


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One history entry: a switch row, or every batch row of one drain call, with its admin.

    ``id`` and ``at`` are the first row's (the paging key, fixed once that row commits);
    ``last_at`` is the last row's.
    """

    id: uuid.UUID
    at: datetime
    last_at: datetime
    admin_id: uuid.UUID | None
    admin_name: str | None
    switch: str
    action: Action
    before: AuditState | None
    after: AuditState | None
    reason: str


HistoryKey = tuple["datetime", uuid.UUID]


def _first(column: sa.ColumnElement[object], *, last: bool = False) -> sa.ColumnElement[object]:
    """The group's first (or last) ``column`` value in ``(created_at, id)`` order."""
    log = admin_audit_log
    order = (log.c.created_at.desc(), log.c.id.desc()) if last else (log.c.created_at, log.c.id)
    return sa.func.array_agg(aggregate_order_by(column, *order))[1]


def history_page(
    session: Session, *, after: HistoryKey | None, limit: int = HISTORY_PAGE_SIZE
) -> tuple[list[HistoryEntry], HistoryKey | None]:
    """History entries newest first, from after the ``(at, id)`` key ``after``.

    A drain call's batch rows (same ``after.callId``) are one entry; any other row is its own.
    Entries sort by their first row, which never changes once committed, so a call still
    adding batches cannot move between pages. Returns the page and the key of its last entry
    when another page follows, else ``None``.
    """
    log = admin_audit_log
    call = sa.func.coalesce(log.c.after["callId"].astext, sa.cast(log.c.id, sa.Text))
    entries_q = (
        sa.select(
            _first(log.c.id).label("id"),
            sa.func.min(log.c.created_at).label("at"),
            sa.func.max(log.c.created_at).label("last_at"),
            _first(log.c.admin_user_id).label("admin_user_id"),
            _first(log.c.target_id).label("target_id"),
            _first(log.c.action).label("action"),
            _first(log.c.reason).label("reason"),
            _first(log.c.before).label("before"),
            _first(log.c.after, last=True).label("after"),
            sa.func.sum(sa.cast(log.c.after["records"].astext, sa.BigInteger)).label("records"),
        )
        .where(log.c.target_kind == TARGET_KIND, log.c.target_id.in_(_SWITCH_BY_TARGET))
        .group_by(call)
        .subquery("entries")
    )
    e = entries_q.c
    stmt = (
        sa.select(entries_q, User.id.label("user_id"), _ADMIN_NAME.label("admin_name"))
        .outerjoin(User, User.id == e.admin_user_id)
        .order_by(e.at.desc(), e.id.desc())
        .limit(limit + 1)
    )
    if after is not None:
        at, row_id = after
        key = sa.tuple_(sa.literal(at, log.c.created_at.type), sa.literal(row_id, log.c.id.type))
        stmt = stmt.where(sa.tuple_(e.at, e.id) < key)
    rows = session.execute(stmt).all()
    entries = [
        HistoryEntry(
            id=row.id,
            at=row.at,
            last_at=row.last_at,
            admin_id=row.user_id,
            admin_name=row.admin_name if row.user_id is not None else None,
            switch=_SWITCH_BY_TARGET[row.target_id],
            action=row.action,
            before=row.before,
            after=row.after if row.records is None else {**row.after, "records": row.records},
            reason=row.reason,
        )
        for row in rows[:limit]
    ]
    next_key = (entries[-1].at, entries[-1].id) if len(rows) > limit else None
    return entries, next_key


__all__ = [
    "HISTORY_PAGE_SIZE",
    "SWITCH_NAMES",
    "SWITCH_TARGET_NAMESPACE",
    "TARGET_KIND",
    "HistoryEntry",
    "SwitchView",
    "admin_audit_log",
    "history_page",
    "read_switch",
    "read_switches",
    "record",
    "state_of",
    "switch_target_id",
]
