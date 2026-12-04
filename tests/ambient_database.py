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
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

if TYPE_CHECKING:
    from collections.abc import Iterator

SHARED_DEV_DATABASE = "postgres"
_URL_ENV = "LEMELY_DATABASE__URL"


class IsolationError(RuntimeError):
    """A throwaway database is unavailable and falling back to the shared one is unsafe."""


@dataclass(frozen=True)
class ThrowawayDatabase:
    name: str
    url: str  # rendered with the password, ready for ``LEMELY_DATABASE__URL``


def _effective_database(url: URL) -> str | None:
    """The database ``url`` connects to: a query-level ``dbname`` outranks the path."""
    override = url.query.get("dbname")
    if isinstance(override, tuple):
        override = override[-1] if override else None
    return override if override is not None else url.database


def _on_database(url: str, database: str) -> URL:
    """``url`` pointed at ``database``, with no query-level ``dbname`` left to override it."""
    return make_url(url).difference_update_query(["dbname"]).set(database=database)


def is_shared_dev_database(url: str) -> bool:
    """True when ``url`` names the shared dev ``postgres`` database (or no database at all).

    An empty path (``.../``) names no database, so the server falls back to the role's own
    ``postgres``; a query-level ``dbname`` is what the driver connects to, so it decides.
    """
    return _effective_database(make_url(url)) in (None, "", SHARED_DEV_DATABASE)


def create_throwaway_database(base_url: str) -> ThrowawayDatabase:
    """Create an empty, uniquely named database next to ``base_url``'s on the same server."""
    server_url = _on_database(base_url, SHARED_DEV_DATABASE)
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
    url = _on_database(base_url, name).render_as_string(hide_password=False)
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
        # ConfigParser interpolation: a literal ``%`` (a percent-encoded password) must be doubled.
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
        command.upgrade(cfg, "head")
    except Exception:
        if previous is None:
            os.environ.pop(_URL_ENV, None)
        else:
            os.environ[_URL_ENV] = previous
        raise


@contextmanager
def without_ambient_database_url() -> Iterator[None]:
    """Hide the session's ``LEMELY_DATABASE__URL`` while a ``Settings`` is being built.

    ``Settings`` ranks the environment *above* explicit keyword arguments (``env > .env > init``
    in ``Settings.settings_customise_sources``), so with the session's ambient URL exported a
    ``Settings(database={"url": ...})`` or ``Settings.model_validate(...)`` silently loses its
    own URL to the throwaway database. A test that pins the database through ``Settings`` builds
    it inside this block; the ambient URL is back the moment the block exits, so everything else
    in the test still lands on the session's database and never on the shared one.
    """
    previous = os.environ.pop(_URL_ENV, None)
    try:
        yield
    finally:
        if previous is not None:
            os.environ[_URL_ENV] = previous


def drop_database(base_url: str, name: str) -> None:
    server_url = _on_database(base_url, SHARED_DEV_DATABASE)
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()
