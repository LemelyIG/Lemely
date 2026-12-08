"""The ``paper_selection`` migration: the snapshot and not-counted columns.

Pins, on throwaway databases (never the shared one): upgrade adds exactly the nullable jsonb
snapshot and the boolean flag (``NOT NULL``, default false), with no constraint or index;
rows from before read ``NULL`` / ``false`` and old code that never names the columns still
inserts; downgrade removes exactly them and a second upgrade adds them again; the model matches
a migrated database; the revision chain keeps one head with this revision on it; and the upgrade
gives up quickly behind a long transaction instead of queueing traffic.
"""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError

from lemely.db.base import Base
from lemely.db.models import import_all_models
from tests.test_migration_0066_quiz_submissions_index import _alembic, _fresh_database

if TYPE_CHECKING:
    from types import ModuleType

import_all_models()

NEW_COLUMNS = {
    ("attempts", "selection_snapshot"): ("jsonb", "YES", None),
    ("question_results", "not_counted"): ("boolean", "NO", "false"),
}


def _migration() -> ModuleType:
    """The migration module, found by its slug so a renumbering never touches this test."""
    versions = Path(__file__).resolve().parent.parent / "lemely" / "db" / "migrations" / "versions"
    (path,) = sorted(versions.glob("*_paper_selection.py"))
    spec = importlib.util.spec_from_file_location("paper_selection_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REVISION: str = _migration().revision
PARENT: str = _migration().down_revision
TABLES = ("attempts", "question_results")


def _columns(engine: sa.Engine) -> dict[tuple[str, str], tuple[str, str, str | None]]:
    """``{(table, column): (data_type, is_nullable, column_default)}`` of both tables."""
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT table_name, column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_name = ANY(:tables)"
            ),
            {"tables": list(TABLES)},
        )
        return {(r[0], r[1]): (r[2], r[3], r[4]) for r in rows}


def _schema(engine: sa.Engine) -> tuple[Any, ...]:
    """Columns, constraints and indexes of both tables, to compare two states."""
    with engine.connect() as conn:
        params = {"tables": list(TABLES)}
        columns = sorted(_columns(engine).items())
        constraints = [
            tuple(r)
            for r in conn.execute(
                sa.text(
                    "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
                    "FROM pg_constraint WHERE conrelid::regclass::text = ANY(:tables) "
                    "ORDER BY 1, 2"
                ),
                params,
            )
        ]
        indexes = [
            tuple(r)
            for r in conn.execute(
                sa.text(
                    "SELECT tablename, indexname, indexdef FROM pg_indexes "
                    "WHERE tablename = ANY(:tables) ORDER BY 1, 2"
                ),
                params,
            )
        ]
    return columns, constraints, indexes


def _insert_row_without_the_columns(engine: sa.Engine, table: str) -> None:
    """What the old code does during a deploy: an insert that never names the new columns.

    Every ``NOT NULL`` column without a default gets a placeholder of its type; foreign keys
    are skipped for the seed row.
    """
    with engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        columns = conn.execute(
            sa.text(
                "SELECT column_name, data_type, udt_name FROM information_schema.columns "
                "WHERE table_name = :t AND is_nullable = 'NO' AND column_default IS NULL "
                "AND column_name NOT IN ('selection_snapshot', 'not_counted')"
            ),
            {"t": table},
        ).all()
        values: dict[str, str] = {}
        for name, data_type, udt in columns:
            if data_type == "uuid":
                values[name] = "gen_random_uuid()"
            elif data_type in {"integer", "bigint", "smallint", "double precision", "numeric"}:
                values[name] = "0"
            elif data_type == "boolean":
                values[name] = "false"
            elif data_type.startswith("timestamp"):
                values[name] = "now()"
            elif data_type in {"jsonb", "json"}:
                values[name] = "'{}'::jsonb"
            elif data_type == "USER-DEFINED":
                label = conn.execute(
                    sa.text(
                        "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                        "WHERE t.typname = :udt ORDER BY e.enumsortorder LIMIT 1"
                    ),
                    {"udt": udt},
                ).scalar_one()
                values[name] = f"'{label}'::{udt}"
            else:
                values[name] = "'x'"
        names = ", ".join(f'"{n}"' for n in values)
        placeholders = ", ".join(values.values())
        # ``table`` is one of the two constants above, and the values are fixed placeholders.
        statement = f'INSERT INTO "{table}" ({names}) VALUES ({placeholders})'  # noqa: S608
        conn.execute(sa.text(statement))


def test_the_model_matches_a_migrated_database() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", "head")
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                diffs = compare_metadata(
                    MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata
                )
        finally:
            engine.dispose()
    assert [d for d in diffs if "selection_snapshot" in repr(d) or "not_counted" in repr(d)] == []


def test_one_head_and_this_revision_is_on_it() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = scripts.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in scripts.walk_revisions("base", heads[0])}
    assert isinstance(PARENT, str)  # one parent: this revision is not itself a merge
    assert scripts.get_revision(PARENT) is not None  # and it exists, so the chain has no gap
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_upgrade_adds_the_two_columns_and_downgrade_removes_exactly_them() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", PARENT)
        engine = create_engine(url)
        try:
            before = _schema(engine)
            for table in TABLES:
                _insert_row_without_the_columns(engine, table)  # rows from before the upgrade

            _alembic(url, "upgrade", REVISION)
            columns = _columns(engine)
            for key, expected in NEW_COLUMNS.items():
                assert columns[key] == expected, key
            after = _schema(engine)
            # Nothing but the two columns: no constraint, no index.
            assert after[1] == before[1]
            assert after[2] == before[2]
            assert {k for k, _ in after[0]} - {k for k, _ in before[0]} == set(NEW_COLUMNS)

            for table in TABLES:  # the old code, still serving
                _insert_row_without_the_columns(engine, table)
            with engine.connect() as conn:
                snapshots = conn.execute(sa.text("SELECT selection_snapshot FROM attempts")).all()
                flags = conn.execute(sa.text("SELECT not_counted FROM question_results")).all()
            assert [tuple(r) for r in snapshots] == [(None,), (None,)]
            assert [tuple(r) for r in flags] == [(False,), (False,)]

            _alembic(url, "downgrade", PARENT)
            assert _schema(engine) == before
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT count(*) FROM attempts")).scalar() == 2
                assert conn.execute(sa.text("SELECT count(*) FROM question_results")).scalar() == 2

            _alembic(url, "upgrade", REVISION)
            assert _schema(engine) == after
        finally:
            engine.dispose()


def test_upgrade_gives_up_quickly_behind_a_long_transaction() -> None:
    """A transaction holding the table must not queue all traffic behind the migration."""
    with _fresh_database() as url:
        _alembic(url, "upgrade", PARENT)
        engine = create_engine(url)
        try:
            with engine.connect() as holder:
                holder.execute(sa.text("LOCK TABLE question_results IN ACCESS SHARE MODE"))
                started = time.monotonic()
                # A 30 s session default keeps the test from hanging if the migration's
                # own 5 s timeout is ever removed; it then fails on the time check.
                slow = url.update_query_dict({"options": "-c lock_timeout=30s"})
                with pytest.raises(DBAPIError, match="lock timeout"):
                    _alembic(slow, "upgrade", "head")
                assert time.monotonic() - started < 15
                holder.rollback()
            assert not (set(NEW_COLUMNS) & set(_columns(engine)))
        finally:
            engine.dispose()
