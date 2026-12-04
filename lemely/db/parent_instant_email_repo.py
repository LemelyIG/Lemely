"""The single ``parent_instant_email_prefs`` query surface (lane L11)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Final

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from lemely.db.consent_lock import lock_recipient_consent_in_session
from lemely.db.models.parent_prefs import ParentInstantEmailPref
from lemely.db.write_scope import write_scope

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

#: The instant emails a parent can switch on, in display order.
INSTANT_KINDS: Final = ("paper_marked", "teacher_message", "look_at")

#: Opt-in: no parent starts receiving a new email on deploy.
DEFAULT_INSTANT_ENABLED: Final = False


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _check_kind(kind: str) -> None:
    if kind not in INSTANT_KINDS:
        raise ValueError(f"Unknown instant email kind: {kind!r}.")


class ParentInstantEmailService:
    """Reads and upserts a parent's instant-email flags."""

    def __init__(self, sessionmaker: sessionmaker[Session]) -> None:
        self._sessionmaker = sessionmaker

    def flags_for(self, parent_id: uuid.UUID | str) -> dict[str, bool]:
        """Every stored flag for ``parent_id``, keyed by kind."""
        pid = _as_uuid(parent_id)
        with self._sessionmaker() as session:
            rows = session.execute(
                select(ParentInstantEmailPref.kind, ParentInstantEmailPref.enabled).where(
                    ParentInstantEmailPref.parent_id == pid
                )
            ).all()
        return {kind: enabled for kind, enabled in rows}

    def set_flag(
        self,
        parent_id: uuid.UUID | str,
        kind: str,
        enabled: bool,
        *,
        session: Session | None = None,
    ) -> None:
        """Upsert one flag; an unknown ``kind`` raises ``ValueError``.

        Inside ``session`` when given (the caller owns the commit), else in its own transaction.
        Takes the parent's consent lock first, so a mail already past its consent check finishes
        sending before this change lands (:mod:`lemely.db.consent_lock`).
        """
        _check_kind(kind)
        pid = _as_uuid(parent_id)
        statement = insert(ParentInstantEmailPref).values(parent_id=pid, kind=kind, enabled=enabled)
        statement = statement.on_conflict_do_update(
            index_elements=["parent_id", "kind"],
            set_={"enabled": statement.excluded.enabled, "updated_at": func.now()},
        )
        with write_scope(self._sessionmaker, session) as target:
            lock_recipient_consent_in_session(target, pid)
            target.execute(statement)


def instant_enabled_in_session(session: Session, parent_id: uuid.UUID | str, kind: str) -> bool:
    """The stored flag for ``(parent_id, kind)``, else :data:`DEFAULT_INSTANT_ENABLED`."""
    _check_kind(kind)
    stored = session.execute(
        select(ParentInstantEmailPref.enabled).where(
            ParentInstantEmailPref.parent_id == _as_uuid(parent_id),
            ParentInstantEmailPref.kind == kind,
        )
    ).scalar_one_or_none()
    return DEFAULT_INSTANT_ENABLED if stored is None else stored


__all__ = [
    "DEFAULT_INSTANT_ENABLED",
    "INSTANT_KINDS",
    "ParentInstantEmailService",
    "instant_enabled_in_session",
]
