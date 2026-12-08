"""Shared database fixtures of the reference admin draft, import and publish tests.

Every test runs against a throwaway Postgres database built with ``create_all``
(which installs the same triggers as migration 0064), never the shared one.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.reference_admin.canonical import key_id, state_sha256
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Dataset, RowState
from lemely.runtime.config import DatabaseSettings

import_all_models()


def _server_reachable(url: str) -> bool:
    try:
        probe = create_engine(make_url(url).set(database="postgres"))
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        return False
    return True


@pytest.fixture(scope="module")
def engine() -> Iterator[sa.Engine]:
    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    dbname = f"lemely_refcs_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    eng = create_engine(make_url(base_url).set(database=dbname), pool_size=10)
    Base.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def sm(engine: sa.Engine) -> sessionmaker[Session]:
    """A clean database holding subject 0606 and the reference_version row."""
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "TRUNCATE subjects, papers, mark_schemes, syllabus_papers, component_thresholds, "
                "option_thresholds, exam_dates, reference_changesets, reference_drafts, "
                "corpus_uploads, admin_audit_log, users CASCADE"
            )
        )
        conn.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0606', 'Add Maths')"))
        conn.execute(
            sa.text(
                # Raise it, never rewind it: TRUNCATE fires no bump, and a rewound version would
                # let the next test's different rows match a cached evaluation's fingerprint.
                "INSERT INTO reference_version (id, version) VALUES (1, 1) "
                "ON CONFLICT (id) DO UPDATE SET version = reference_version.version + 1"
            )
        )
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def admin(sm: sessionmaker[Session]) -> uuid.UUID:
    return make_admin(sm, "admin@example.com")


def make_admin(sm: sessionmaker[Session], email: str) -> uuid.UUID:
    with sm.begin() as s:
        user: uuid.UUID = s.execute(
            sa.text(
                "INSERT INTO users (id, email, role) "
                "VALUES (gen_random_uuid(), :e, 'platform_admin') RETURNING id"
            ),
            {"e": email},
        ).scalar_one()
    return user


def ds(dataset: str) -> Dataset:
    return REGISTRY[dataset]  # type: ignore[index]


def live(session: Session, dataset: str, row: dict[str, Any]) -> RowState | None:
    d = ds(dataset)
    key = d.key(row)
    return d.state(session, [key], lock=False).get(key_id(key))


def live_sha(sm: sessionmaker[Session], dataset: str, row: dict[str, Any]) -> str | None:
    with sm() as s:
        state = live(s, dataset, row)
    return None if state is None else state_sha256(state)


def audit_rows(session: Session) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in session.execute(
            sa.text(
                "SELECT action, target_kind, target_id, reason, before, after, admin_user_id "
                "FROM admin_audit_log ORDER BY created_at, id"
            )
        ).mappings()
    ]


def reference_version(session: Session) -> int:
    return int(session.execute(sa.text("SELECT version FROM reference_version")).scalar_one())
