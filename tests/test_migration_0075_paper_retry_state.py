"""The ``paper_retry_state`` migration: three nullable ``teacher_papers`` columns (PR #385).

``retired_attempt_id`` keeps the student copy a delete retired when a restore could not reinstate
it; ``cover_read_started_at`` marks a cover read that a retry re-opened. Pins, on throwaway
databases (never the shared one): upgrade adds exactly those three nullable columns and no
constraint or index, downgrade removes exactly them, a second upgrade adds them again; existing
rows read all as NULL and old code (which never names them) still inserts; the model matches a
migrated database; the revision chain keeps one head with this revision on it; and the upgrade
gives up quickly behind a long transaction instead of queueing traffic.
"""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from types import ModuleType
from typing import Any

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

import_all_models()


def _migration() -> ModuleType:
    """The migration module, found by its slug so a renumbering (a new ``revision`` and
    ``down_revision`` inside the file, a new file prefix) never touches this test."""
    versions = Path(__file__).resolve().parent.parent / "lemely" / "db" / "migrations" / "versions"
    (path,) = sorted(versions.glob("*_paper_retry_state.py"))
    spec = importlib.util.spec_from_file_location("paper_retry_state_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REVISION: str = _migration().revision
PARENT: str = _migration().down_revision
NEW_COLUMNS = {
    "retired_attempt_id": "uuid",
    "retired_report_digest": "character varying",
    "cover_read_started_at": "timestamp with time zone",
}


def _columns(engine: sa.Engine) -> dict[str, tuple[str, str]]:
    """``{name: (data_type, is_nullable)}`` of every ``teacher_papers`` column."""
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'teacher_papers'"
            )
        )
        return {r[0]: (r[1], r[2]) for r in rows}


def _schema(engine: sa.Engine) -> tuple[list[Any], list[Any], list[Any]]:
    """Columns, constraint and index definitions of ``teacher_papers``, to compare two states."""
    with engine.connect() as conn:
        columns = [
            tuple(r)
            for r in conn.execute(
                sa.text(
                    "SELECT column_name, data_type, is_nullable, column_default "
                    "FROM information_schema.columns WHERE table_name = 'teacher_papers' "
                    "ORDER BY column_name"
                )
            )
        ]
        constraints = [
            tuple(r)
            for r in conn.execute(
                sa.text(
                    "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'teacher_papers'::regclass ORDER BY conname"
                )
            )
        ]
        indexes = [
            tuple(r)
            for r in conn.execute(
                sa.text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE tablename = 'teacher_papers' ORDER BY indexname"
                )
            )
        ]
    return columns, constraints, indexes


def _insert_paper_without_the_columns(engine: sa.Engine) -> None:
    """What the old code does during a deploy: an insert that never names the new columns."""
    with engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL session_replication_role = replica"))  # no FKs
        conn.execute(
            sa.text(
                "INSERT INTO teacher_papers (uploaded_by, storage_path) "
                "VALUES (gen_random_uuid(), 'teacher/x/scan.pdf')"
            )
        )


def _old_code_updates(engine: sa.Engine) -> None:
    """The statements the old code runs on the rows it made: none of them names the columns."""
    with engine.begin() as conn:
        conn.execute(
            sa.text("SET LOCAL session_replication_role = replica")
        )  # the seed row has no user
        for statement in (
            "UPDATE teacher_papers SET status = 'complete', error = NULL",
            "UPDATE teacher_papers SET link_state = 'read_failed', updated_at = updated_at",
            "UPDATE teacher_papers SET link_state = NULL, updated_at = updated_at "
            "WHERE link_state = 'read_failed'",
            "UPDATE teacher_papers SET link_state = 'weak', link_candidates = '[]'::jsonb",
            "UPDATE teacher_papers SET deleted_at = now()",
            "UPDATE teacher_papers SET deleted_at = NULL",
        ):
            assert conn.execute(sa.text(statement)).rowcount >= 1, statement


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
    assert [d for d in diffs if "teacher_papers" in repr(d)] == []


def test_one_head_and_this_revision_is_on_it() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = scripts.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in scripts.walk_revisions("base", heads[0])}
    assert isinstance(PARENT, str)  # one parent: this revision is not itself a merge
    assert scripts.get_revision(PARENT) is not None  # and it exists, so the chain has no gap
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_upgrade_adds_three_nullable_columns_and_downgrade_removes_exactly_them() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", PARENT)
        engine = create_engine(url)
        try:
            before = _schema(engine)
            _insert_paper_without_the_columns(engine)  # a row from before the upgrade

            _alembic(url, "upgrade", REVISION)
            columns = _columns(engine)
            for name, data_type in NEW_COLUMNS.items():
                assert columns[name] == (data_type, "YES")
            after = _schema(engine)
            # Nothing but the three columns: no constraint, no index, no default.
            assert after[1] == before[1]
            assert after[2] == before[2]
            assert {c[0] for c in after[0]} - {c[0] for c in before[0]} == set(NEW_COLUMNS)
            assert all(c[3] is None for c in after[0] if c[0] in NEW_COLUMNS)

            _insert_paper_without_the_columns(engine)  # the old code, still serving
            _old_code_updates(engine)  # and updating rows, new columns left untouched
            with engine.connect() as conn:
                values = conn.execute(
                    sa.text(
                        "SELECT retired_attempt_id, retired_report_digest, cover_read_started_at "
                        "FROM teacher_papers"
                    )
                ).all()
            assert [tuple(v) for v in values] == [(None, None, None), (None, None, None)]

            _alembic(url, "downgrade", PARENT)
            assert _schema(engine) == before
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar() == 2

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
                holder.execute(sa.text("LOCK TABLE teacher_papers IN ACCESS SHARE MODE"))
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
