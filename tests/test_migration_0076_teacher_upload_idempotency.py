"""The ``teacher_upload_idempotency`` migration: ``teacher_papers.idempotency_key`` (#385).

One nullable column and one partial unique index. Pins, on throwaway databases (never the shared
one): upgrade adds exactly that column and index, downgrade removes exactly them, a second upgrade
adds them again, and a paper made before the upgrade survives both directions; the index refuses a
second live paper under one uploader's key but allows the same key for another uploader, any number
of keyless papers, and a key a deleted paper held; old code (which never names the column) still
inserts; the model matches a migrated database; the revision chain keeps one head with this
revision on it; and the upgrade gives up quickly behind a long transaction instead of queueing
traffic.
"""

from __future__ import annotations

import importlib.util
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.exc import DBAPIError, IntegrityError

from lemely.db.base import Base
from lemely.db.models import import_all_models
from tests.test_migration_0066_quiz_submissions_index import _alembic, _fresh_database

if TYPE_CHECKING:
    from types import ModuleType

import_all_models()

INDEX = "ux_teacher_papers_uploader_idempotency"
COLUMN = "idempotency_key"


def _migration() -> ModuleType:
    """The migration module, found by its slug so a renumbering (a new ``revision`` and
    ``down_revision`` inside the file, a new file prefix) never touches this test."""
    versions = Path(__file__).resolve().parent.parent / "lemely" / "db" / "migrations" / "versions"
    (path,) = sorted(versions.glob("*_teacher_upload_idempotency.py"))
    spec = importlib.util.spec_from_file_location("teacher_upload_idempotency_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REVISION: str = _migration().revision
PARENT: str = _migration().down_revision


def _schema(engine: sa.Engine) -> tuple[list[Any], list[Any], list[Any]]:
    """Columns, constraint and index definitions of ``teacher_papers``, to compare two states."""
    with engine.connect() as conn:
        columns = [
            tuple(r)
            for r in conn.execute(
                sa.text(
                    "SELECT column_name, data_type, character_maximum_length, is_nullable, "
                    "column_default FROM information_schema.columns "
                    "WHERE table_name = 'teacher_papers' ORDER BY column_name"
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


def _insert_paper(
    engine: sa.Engine,
    uploader: uuid.UUID,
    key: str | None = None,
    *,
    deleted: bool = False,
    name_the_column: bool = True,
) -> uuid.UUID:
    """A paper row; ``name_the_column=False`` is what the previous revision's insert looks like."""
    pid = uuid.uuid4()
    columns = "id, uploaded_by, storage_path" + (", idempotency_key" if name_the_column else "")
    values = ":i, :u, :p" + (", :k" if name_the_column else "")
    if deleted:
        columns += ", deleted_at"
        values += ", now()"
    with engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL session_replication_role = replica"))  # no FKs
        conn.execute(
            sa.text(f"INSERT INTO teacher_papers ({columns}) VALUES ({values})"),  # noqa: S608
            {"i": pid, "u": uploader, "p": f"teacher/{uploader}/{pid.hex}/scan.pdf", "k": key},
        )
    return pid


def test_one_head_and_this_revision_is_on_it() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = scripts.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in scripts.walk_revisions("base", heads[0])}
    assert isinstance(PARENT, str)  # one parent: this revision is not itself a merge
    assert scripts.get_revision(PARENT) is not None  # and it exists, so the chain has no gap
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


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


def test_upgrade_adds_the_column_and_index_and_downgrade_removes_exactly_them() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", PARENT)
        engine = create_engine(url)
        try:
            before = _schema(engine)
            old = _insert_paper(engine, uuid.uuid4(), name_the_column=False)  # before the upgrade

            _alembic(url, "upgrade", REVISION)
            after = _schema(engine)
            added = {c[0]: c for c in after[0]} | {}
            assert added[COLUMN] == (COLUMN, "character varying", 128, "YES", None)
            assert {c[0] for c in after[0]} - {c[0] for c in before[0]} == {COLUMN}
            assert after[1] == before[1]  # no constraint, only the index
            (new_index,) = [i for i in after[2] if i not in before[2]]
            assert new_index[0] == INDEX
            assert "CREATE UNIQUE INDEX" in new_index[1]
            assert "(uploaded_by, idempotency_key)" in new_index[1]
            assert "idempotency_key IS NOT NULL" in new_index[1]
            assert "deleted_at IS NULL" in new_index[1]
            with engine.connect() as conn:
                key = conn.execute(
                    sa.text("SELECT idempotency_key FROM teacher_papers WHERE id = :i"), {"i": old}
                ).scalar()
            assert key is None  # the pre-existing row reads as keyless
            _insert_paper(engine, uuid.uuid4(), name_the_column=False)  # old code, still serving

            _alembic(url, "downgrade", PARENT)
            assert _schema(engine) == before
            with engine.connect() as conn:
                assert conn.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar() == 2

            _alembic(url, "upgrade", REVISION)
            assert _schema(engine) == after
        finally:
            engine.dispose()


def test_the_index_holds_one_live_paper_per_uploader_and_key() -> None:
    with _fresh_database() as url:
        _alembic(url, "upgrade", "head")
        engine = create_engine(url)
        try:
            one, other = uuid.uuid4(), uuid.uuid4()
            first = _insert_paper(engine, one, "key-aaaa-0001")
            with pytest.raises(IntegrityError):
                _insert_paper(engine, one, "key-aaaa-0001")
            _insert_paper(engine, other, "key-aaaa-0001")  # another uploader's key is its own
            for _ in range(3):
                _insert_paper(engine, one)  # no key: never a conflict
            _insert_paper(engine, one, "key-aaaa-0001", deleted=True)  # deleted rows hold no key
            with engine.begin() as conn:
                conn.execute(
                    sa.text("UPDATE teacher_papers SET deleted_at = now() WHERE id = :i"),
                    {"i": first},
                )
            _insert_paper(engine, one, "key-aaaa-0001")  # a deleted paper frees its key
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
            assert COLUMN not in {c[0] for c in _schema(engine)[0]}
        finally:
            engine.dispose()
