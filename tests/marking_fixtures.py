"""Shared Postgres fixtures for the L6 marking tests (throwaway DB, skips when unreachable).

``from tests.marking_fixtures import pg_sessionmaker, seed_user, seed_upload  # noqa: F401``

``pg_sessionmaker`` builds a fresh database from ``Base.metadata`` (no migration runs), like
the router tests' own copies of it. The ``seed_*`` helpers return the new row's id.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models import User, import_all_models
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.runtime.config import DatabaseSettings

if TYPE_CHECKING:
    from collections.abc import Iterator

import_all_models()


def _reachable(url: str) -> bool:
    engine = create_engine(make_url(url).set(database="postgres"))
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


@pytest.fixture
def pg_sessionmaker() -> Iterator[sessionmaker[Session]]:
    base_url = DatabaseSettings().url
    if not _reachable(base_url):
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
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


def seed_user(sm: sessionmaker[Session], role: Role = Role.student) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            User(id=uid, email=f"{uid}@example.com", role=role, email_verified_at=datetime.now(UTC))
        )
    return uid


def seed_upload(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    *,
    status: UploadStatus = UploadStatus.pending,
    content_type: str = "application/pdf",
    filename: str = "scan.pdf",
) -> uuid.UUID:
    pid = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            Upload(
                id=pid,
                user_id=owner,
                storage_path=f"uploads/{owner}/{pid.hex}/{filename}",
                original_filename=filename,
                content_type=content_type,
                status=status,
            )
        )
    return pid


def seed_teacher_paper(sm: sessionmaker[Session], owner: uuid.UUID, **fields: Any) -> uuid.UUID:
    pid = uuid.uuid4()
    values: dict[str, Any] = {
        "id": pid,
        "uploaded_by": owner,
        "storage_path": f"teacher/{owner}/{pid.hex}/scan.pdf",
        "original_filename": "scan.pdf",
        "content_type": "application/pdf",
        "status": UploadStatus.pending,
    }
    values.update(fields)
    with sm.begin() as session:
        session.add(TeacherPaper(**values))
    return pid
