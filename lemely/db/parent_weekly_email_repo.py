"""The single ``parent_weekly_email_prefs`` query surface (lane L11)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Final

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from lemely.db.models.parent_prefs import ParentWeeklyEmailPref
from lemely.db.write_scope import write_scope

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session, sessionmaker

#: What a ``(parent, child, subject)`` with no stored row reads as.
DEFAULT_WEEKLY_ENABLED: Final = True


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class ParentWeeklyEmailService:
    """Reads and upserts a parent's weekly-email flags."""

    def __init__(self, sessionmaker: sessionmaker[Session]) -> None:
        self._sessionmaker = sessionmaker

    def flags_for(self, parent_id: uuid.UUID | str) -> dict[tuple[uuid.UUID, str], bool]:
        """Every stored flag for ``parent_id``, keyed ``(child_id, subject_code)``."""
        pid = _as_uuid(parent_id)
        with self._sessionmaker() as session:
            rows = session.execute(
                select(
                    ParentWeeklyEmailPref.child_id,
                    ParentWeeklyEmailPref.subject_code,
                    ParentWeeklyEmailPref.enabled,
                ).where(ParentWeeklyEmailPref.parent_id == pid)
            ).all()
        return {(child, subject): enabled for child, subject, enabled in rows}

    def set_flags(
        self,
        parent_id: uuid.UUID | str,
        updates: Iterable[tuple[uuid.UUID | str, str, bool]],
        *,
        session: Session | None = None,
    ) -> None:
        """Upsert each ``(child_id, subject_code, enabled)`` for ``parent_id``, atomically.

        Inside ``session`` when given (the caller owns the commit), else in its own transaction.
        The pairs must be distinct: one statement cannot upsert the same row twice, so a repeat
        is the caller's to reject first (``validate_weekly_updates`` does).
        """
        pid = _as_uuid(parent_id)
        values = [
            {
                "parent_id": pid,
                "child_id": _as_uuid(child),
                "subject_code": subject,
                "enabled": enabled,
            }
            for child, subject, enabled in updates
        ]
        if not values:
            return
        statement = insert(ParentWeeklyEmailPref).values(values)
        statement = statement.on_conflict_do_update(
            index_elements=["parent_id", "child_id", "subject_code"],
            set_={"enabled": statement.excluded.enabled, "updated_at": func.now()},
        )
        with write_scope(self._sessionmaker, session) as target:
            target.execute(statement)


__all__ = ["DEFAULT_WEEKLY_ENABLED", "ParentWeeklyEmailService"]
