""":class:`ParentWeeklyEmailService` (lane L11)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lemely.db.models.enums import Role
from lemely.db.parent_weekly_email_repo import ParentWeeklyEmailService
from tests.test_web_parent import _seed_user, pg_sessionmaker  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def test_no_rows_reads_as_empty(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    parent = _seed_user(pg_sessionmaker, Role.parent)
    assert ParentWeeklyEmailService(pg_sessionmaker).flags_for(parent) == {}


def test_set_flags_upserts_and_reads_back_only_this_parent(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    other = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student)
    service = ParentWeeklyEmailService(pg_sessionmaker)

    service.set_flags(parent, [(child, "0580", False), (child, "0625", True)])
    service.set_flags(parent, [(child, "0580", True)])
    service.set_flags(other, [(child, "0580", False)])

    assert service.flags_for(parent) == {(child, "0580"): True, (child, "0625"): True}
    assert service.flags_for(other) == {(child, "0580"): False}


def test_deleting_the_child_removes_its_flags(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    from lemely.db.models import User

    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student)
    service = ParentWeeklyEmailService(pg_sessionmaker)
    service.set_flags(parent, [(child, "0580", False)])
    with pg_sessionmaker.begin() as session:
        session.delete(session.get(User, child))
    assert service.flags_for(parent) == {}
