"""``0071_upload_run_claim``: the column that fences a student's marking run (issue #296).

Pins, on throwaway databases (never the shared one): upgrade adds a nullable timestamptz column
with no default and no foreign key, downgrade drops it, a second upgrade adds it again; rows
written without the column (the old code during a deploy) read it as NULL; the model matches a
migrated database; and the revision chain still has one head.
"""

from __future__ import annotations

import time

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from lemely.db.base import Base
from tests.test_migration_0066_quiz_submissions_index import _alembic, _fresh_database

REVISION = "0071_upload_run_claim"
PARENT = "0070_merge_billing_kind_check"
COLUMN = "run_started_at"


def _column(engine: sa.Engine) -> tuple[str, str, str | None] | None:
    """``(data_type, is_nullable, column_default)`` of the column, or ``None``."""
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
                "WHERE table_name = 'uploads' AND column_name = :name"
            ),
            {"name": COLUMN},
        ).one_or_none()
    return None if row is None else (row[0], row[1], row[2])


def _constraints_and_indexes(engine: sa.Engine) -> list[str]:
    """Foreign keys and indexes that mention the column (the migration adds neither)."""
    with engine.connect() as conn:
        foreign_keys = conn.execute(
            sa.text(
                "SELECT con.conname FROM pg_constraint con "
                "JOIN pg_attribute a ON a.attrelid = con.conrelid "
                "AND a.attnum = ANY (con.conkey) "
                "WHERE con.contype = 'f' AND con.conrelid = 'uploads'::regclass "
                "AND a.attname = :name"
            ),
            {"name": COLUMN},
        ).scalars()
        indexes = conn.execute(
            sa.text(
                "SELECT indexname FROM pg_indexes "
                "WHERE tablename = 'uploads' AND indexdef LIKE :pattern"
            ),
            {"pattern": f"%{COLUMN}%"},
        ).scalars()
        return [*foreign_keys, *indexes]


def _insert_without_the_column(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL session_replication_role = replica"))  # no FKs
        conn.execute(
            sa.text(
                "INSERT INTO uploads (user_id, storage_path) "
                "VALUES (gen_random_uuid(), 'u/scan.pdf')"
            )
        )


def test_the_model_matches_a_migrated_database() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", "head")
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                diffs = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        finally:
            engine.dispose()
    assert [d for d in diffs if "uploads" in repr(d)] == []


def test_one_head_and_this_revision_is_on_it() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = scripts.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in scripts.walk_revisions("base", heads[0])}


def test_upgrade_adds_a_nullable_column_and_downgrade_drops_it() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", PARENT)
        engine = create_engine(url)
        try:
            _insert_without_the_column(engine)  # a row from before the upgrade
            _alembic(url, "upgrade", "head")
            assert _column(engine) == ("timestamp with time zone", "YES", None)
            assert _constraints_and_indexes(engine) == []
            _insert_without_the_column(engine)  # the old code, still serving after the upgrade
            with engine.connect() as conn:
                tokens = conn.execute(sa.text("SELECT run_started_at FROM uploads")).scalars()
                assert list(tokens) == [None, None]

            _alembic(url, "downgrade", PARENT)
            assert _column(engine) is None

            _alembic(url, "upgrade", REVISION)
            assert _column(engine) == ("timestamp with time zone", "YES", None)
        finally:
            engine.dispose()


def test_upgrade_gives_up_quickly_behind_a_long_transaction() -> None:
    """A transaction holding the table must not queue all traffic behind the migration."""
    with _fresh_database() as url:
        _alembic(url, "upgrade", PARENT)
        engine = create_engine(url)
        try:
            with engine.connect() as holder:
                holder.execute(sa.text("LOCK TABLE uploads IN ACCESS SHARE MODE"))
                started = time.monotonic()
                # A 30 s session default keeps the test from hanging if the migration's
                # own 5 s timeout is ever removed; it then fails on the time check.
                slow = url.update_query_dict({"options": "-c lock_timeout=30s"})
                with pytest.raises(sa.exc.DBAPIError, match="lock timeout"):
                    _alembic(slow, "upgrade", "head")
                assert time.monotonic() - started < 15
                holder.rollback()
            assert _column(engine) is None
        finally:
            engine.dispose()
