"""``0066_quiz_submissions_submitted_index``: the partial index the marking queries read.

The admin attention list and the stuck-marking sweep both read only ``status = 'submitted'``
rows, ordered by ``submitted_at``. Pins, on throwaway databases (never the shared one):

* ``alembic upgrade head`` builds the index with its predicate, ``downgrade`` drops it, and a
  second upgrade builds it again (the revision is safe to re-run);
* an INVALID leftover (a concurrent build that failed half-way) is rebuilt, not skipped;
* the model declares the same index, so a ``create_all`` database matches a migrated one and
  autogenerate finds nothing to add or drop on ``quiz_submissions``.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.runtime.config import DatabaseSettings

import_all_models()

INDEX = "ix_quiz_submissions_submitted"
REVISION = "0066_quiz_submitted_index"
PARENT = "0065_merge_parent_email_ref"


def _server_url() -> sa.URL:
    base = make_url(DatabaseSettings().url)
    probe = create_engine(base.set(database="postgres"))
    try:
        with probe.connect():
            pass
    except OperationalError:
        pytest.skip("local Postgres not reachable")
    finally:
        probe.dispose()
    return base


@contextmanager
def _fresh_database() -> Iterator[sa.URL]:
    base = _server_url()
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    name = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    try:
        yield base.set(database=name)
    finally:
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def _alembic(url: sa.URL, action: str, target: str) -> None:
    previous = os.environ.get("LEMELY_DATABASE__URL")
    os.environ["LEMELY_DATABASE__URL"] = url.render_as_string(hide_password=False)
    try:
        getattr(command, action)(Config("alembic.ini"), target)
    finally:
        if previous is None:
            os.environ.pop("LEMELY_DATABASE__URL", None)
        else:
            os.environ["LEMELY_DATABASE__URL"] = previous


def _index(engine: sa.Engine) -> tuple[str, bool] | None:
    """``(definition, valid)`` of the index, or ``None``."""
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT pg_get_indexdef(i.indexrelid), i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = :name"
            ),
            {"name": INDEX},
        ).one_or_none()
    return None if row is None else (row[0], row[1])


def _assert_shape(definition: str) -> None:
    assert "ON public.quiz_submissions USING btree (submitted_at, id)" in definition
    assert "WHERE (status = 'submitted'::quizsubmissionstatus)" in definition


def test_upgrade_builds_the_partial_index_and_downgrade_drops_it() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", "head")
        engine = create_engine(url)
        try:
            built = _index(engine)
            assert built is not None
            _assert_shape(built[0])
            assert built[1] is True

            _alembic(url, "downgrade", PARENT)
            assert _index(engine) is None

            _alembic(url, "upgrade", REVISION)
            rebuilt = _index(engine)
            assert rebuilt is not None
            _assert_shape(rebuilt[0])
        finally:
            engine.dispose()


def test_an_invalid_leftover_is_rebuilt_not_skipped() -> None:
    """``IF NOT EXISTS`` alone would keep an INVALID index a failed concurrent build left."""
    with _fresh_database() as url:
        _alembic(url, "upgrade", PARENT)
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.execute(sa.text("SET LOCAL session_replication_role = replica"))  # no FKs
                conn.execute(
                    sa.text(
                        "INSERT INTO quiz_submissions (assignment_id, student_id) "
                        "SELECT gen_random_uuid(), gen_random_uuid() FROM generate_series(1, 2)"
                    )
                )
            # A real half-built index: a concurrent build that fails leaves it INVALID.
            autocommit = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            with autocommit as conn, pytest.raises(sa.exc.IntegrityError):
                conn.execute(
                    sa.text(f"CREATE UNIQUE INDEX CONCURRENTLY {INDEX} ON quiz_submissions ((1))")
                )
            leftover = _index(engine)
            assert leftover is not None and leftover[1] is False
            _alembic(url, "upgrade", REVISION)
            rebuilt = _index(engine)
            assert rebuilt is not None
            _assert_shape(rebuilt[0])
            assert rebuilt[1] is True
        finally:
            engine.dispose()


def test_the_model_declares_the_same_index() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", "head")
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        finally:
            engine.dispose()
    on_submissions = [d for d in diffs if "quiz_submissions" in repr(d)]
    assert on_submissions == []

    with _fresh_database() as url:
        engine = create_engine(url)
        try:
            Base.metadata.create_all(engine)
            created = _index(engine)
        finally:
            engine.dispose()
    assert created is not None
    _assert_shape(created[0])
