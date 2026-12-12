"""The e2e seed's XP purge touches only the seed run's own students (issue #251).

The seed used to delete every ``xp_events`` row before awarding the class board's
weekly XP. Two e2e sessions against one stack then wiped each other's XP mid-run.
These tests pin that the purge is scoped to the user ids it is given, against a
throwaway local Postgres database.
"""

from __future__ import annotations

import socket
import uuid
from collections.abc import Iterator
from datetime import date

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models.engagement import XpEvent
from lemely.db.models.enums import Role, XpSource
from lemely.db.models.users import User
from lemely.runtime.config import load_settings
from scripts.seed_e2e import purge_seeded_xp, seeded_xp_purge_statement


def _server_reachable(url: str) -> bool:
    parsed = make_url(url)
    try:
        with socket.create_connection((parsed.host or "localhost", parsed.port or 5432), 1):
            return True
    except OSError:
        return False


@pytest.fixture
def pg_sessionmaker() -> Iterator[sessionmaker[Session]]:
    base_url = load_settings().database.url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")
    server_url = make_url(base_url).set(database="postgres")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


def _user_with_xp(sm: sessionmaker[Session], rows: int) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=Role.student))
        session.flush()
        for index in range(rows):
            session.add(
                XpEvent(
                    user_id=uid,
                    source=XpSource.paper_corrected,
                    amount=50,
                    awarded_on=date(2026, 12, 12),
                    dedupe_key=f"test-{index}",
                )
            )
    return uid


def _xp_rows(sm: sessionmaker[Session], uid: uuid.UUID) -> int:
    with sm() as session:
        return (
            session.scalar(
                sa.select(sa.func.count()).select_from(XpEvent).where(XpEvent.user_id == uid)
            )
            or 0
        )


def test_the_purge_statement_is_scoped_by_user_id() -> None:
    statement = seeded_xp_purge_statement([uuid.uuid4()])
    assert statement.whereclause is not None
    assert str(statement.whereclause).startswith("xp_events.user_id IN")


def test_the_purge_refuses_an_empty_id_list() -> None:
    with pytest.raises(ValueError, match="at least one"):
        seeded_xp_purge_statement([])


def test_the_purge_keeps_other_sessions_xp(pg_sessionmaker: sessionmaker[Session]) -> None:
    ours = _user_with_xp(pg_sessionmaker, rows=2)
    other_session = _user_with_xp(pg_sessionmaker, rows=3)

    with pg_sessionmaker() as session:
        purged = purge_seeded_xp(session, [ours])
        session.commit()

    assert purged == 2
    assert _xp_rows(pg_sessionmaker, ours) == 0
    assert _xp_rows(pg_sessionmaker, other_session) == 3
