"""Throwaway ambient database for the pytest session (used by ``tests/conftest.py``).

``DatabaseSettings().url`` defaults to the shared local dev ``postgres`` (``127.0.0.1:54322``),
and CI's service container is the same address. A session that seeds or writes through that URL
touches the shared dev database, so the session gets its own database instead: created, migrated
to head, pointed at through ``LEMELY_DATABASE__URL`` for the session, and dropped afterwards.

A ``LEMELY_DATABASE__URL`` naming any database other than ``postgres`` is an explicit operator
choice (a ``lemely_test_*`` database, or a nonexistent one to keep the seed a no-op) and is left
alone.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

SHARED_DEV_DATABASE = "postgres"
_URL_ENV = "LEMELY_DATABASE__URL"


class IsolationError(RuntimeError):
    """A throwaway database could not be set up; the session must not fall back to the shared one."""


@dataclass(frozen=True)
class ThrowawayDatabase:
    name: str
    url: str  # rendered with the password, ready for ``LEMELY_DATABASE__URL``


def is_shared_dev_database(url: str) -> bool:
    """True when ``url`` names the shared dev ``postgres`` database (or no database at all)."""
    return make_url(url).database in (None, SHARED_DEV_DATABASE)


def create_throwaway_database(base_url: str) -> ThrowawayDatabase:
    """Create an empty, uniquely named database next to ``base_url``'s on the same server."""
    server_url = make_url(base_url).set(database=SHARED_DEV_DATABASE)
    name = f"lemely_test_{uuid.uuid4().hex[:12]}"
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    except SQLAlchemyError as exc:
        raise IsolationError(
            "Refusing to run: could not create a throwaway test database on the configured "
            f"Postgres server ({type(exc).__name__}). The test session never writes to the "
            "shared dev database. Give the role CREATEDB, or set LEMELY_DATABASE__URL to a "
            "lemely_test_* database you control."
        ) from exc
    finally:
        admin.dispose()
    url = make_url(base_url).set(database=name).render_as_string(hide_password=False)
    return ThrowawayDatabase(name=name, url=url)


def migrate_to_head(url: str) -> None:
    """Run ``alembic upgrade head`` against ``url``.

    ``migrations/env.py`` re-derives the URL from ``load_settings()``, so the env var is what
    actually steers the run; the caller keeps it set for the session.
    """
    from alembic import command
    from alembic.config import Config

    previous = os.environ.get(_URL_ENV)
    os.environ[_URL_ENV] = url
    try:
        cfg = Config("alembic.ini")
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, "head")
    except Exception:
        if previous is None:
            os.environ.pop(_URL_ENV, None)
        else:
            os.environ[_URL_ENV] = previous
        raise


def drop_database(base_url: str, name: str) -> None:
    server_url = make_url(base_url).set(database=SHARED_DEV_DATABASE)
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()
