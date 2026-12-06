"""0068_reference_release: release numbers on changesets and the transfer tables."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DBAPIError, IntegrityError

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.user_purge import execute_purge, plan_purge
from tests.test_migration_reference_admin import _catalog

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0068_reference_release"
DOWN_REVISION = "0067_quiz_retry_claim"
NEW_TABLES = {"release_transfers", "release_chunks", "release_files"}
CHUNK_MAX = 4 * 1024 * 1024


def _user(s: Session, email: str) -> uuid.UUID:
    user: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO users (id, email, role) "
            "VALUES (gen_random_uuid(), :e, 'platform_admin') RETURNING id"
        ),
        {"e": email},
    ).scalar_one()
    return user


def _changeset(
    s: Session,
    *,
    kind: str = "release",
    release_no: int | None = 1,
    created_by: uuid.UUID | None = None,
    reverts: uuid.UUID | None = None,
) -> uuid.UUID:
    changeset: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
            "request_sha256, created_by, reverts_id, release_no) VALUES (:k, "
            "ARRAY['grade_boundaries'], '{}', 'why', gen_random_uuid(), repeat('a', 64), :u, :r, "
            ":n) RETURNING id"
        ),
        {"k": kind, "u": created_by, "r": reverts, "n": release_no},
    ).scalar_one()
    return changeset


def _transfer(
    s: Session,
    *,
    status: str = "open",
    changeset: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
    direction: str = "incoming",
) -> uuid.UUID:
    transfer: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO release_transfers (direction, manifest, manifest_sha256, status, "
            "changeset_id, created_by, expires_at) VALUES (:d, '{}', repeat('c', 64), :s, :c, "
            ":u, now() + interval '1 day') RETURNING id"
        ),
        {"d": direction, "s": status, "c": changeset, "u": created_by},
    ).scalar_one()
    return transfer


def _chunk(s: Session, transfer: uuid.UUID, size: int, *, seq: int = 0) -> None:
    s.execute(
        sa.text(
            "INSERT INTO release_chunks (transfer_id, dataset, seq, sha256, body) "
            "VALUES (:t, 'grade_boundaries', :q, repeat('d', 64), :b)"
        ),
        {"t": transfer, "q": seq, "b": b"x" * size},
    )


def _file(s: Session, transfer: uuid.UUID) -> None:
    s.execute(
        sa.text(
            "INSERT INTO release_files (transfer_id, sha256, status) "
            "VALUES (:t, repeat('e', 64), 'needed')"
        ),
        {"t": transfer},
    )


# ── The revision ─────────────────────────────────────────────────────────────


def test_one_head() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = scripts.get_heads()
    assert len(heads) == 1
    assert REVISION in {rev.revision for rev in scripts.walk_revisions("base", heads[0])}
    revision = scripts.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_the_migrated_schema_matches_the_models(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    tables = NEW_TABLES | {"reference_changesets"}
    with migrated_sessionmaker.begin() as s:
        context = MigrationContext.configure(
            s.connection(), opts={"compare_type": True, "compare_server_default": True}
        )
        diff = compare_metadata(context, Base.metadata)
        inspector = sa.inspect(s.connection())
        for table in tables:
            checks = {c["name"]: c["sqltext"] for c in inspector.get_check_constraints(table)}
            declared = {
                str(c.name)
                for c in Base.metadata.tables[table].constraints
                if isinstance(c, sa.CheckConstraint)
            }
            assert set(checks) == declared, table
    assert [d for d in diff if any(name in repr(d) for name in tables)] == []


# ── reference_changesets ─────────────────────────────────────────────────────


def test_release_no_rules(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        first = _changeset(s, release_no=1)
        _changeset(s, kind="publish", release_no=None)
        _changeset(s, kind="rollback", release_no=None, reverts=first)
    refused = [
        {"kind": "release", "release_no": None},  # a release has a number
        {"kind": "publish", "release_no": 7},  # nothing else does
        {"kind": "release", "release_no": 1},  # numbers are unique
        {"kind": "release", "release_no": 0},  # and start at one
        {"kind": "merge", "release_no": None},  # kinds are a closed list
    ]
    for values in refused:
        with pytest.raises(IntegrityError), sm.begin() as s:
            _changeset(s, **values)  # type: ignore[arg-type]
    with sm.begin() as s:
        _changeset(s, release_no=2)
    with sm() as s:
        numbers = s.execute(
            sa.text("SELECT release_no FROM reference_changesets ORDER BY position")
        ).scalars()
        assert list(numbers) == [1, None, None, 2]


def test_source_and_kept_are_append_only(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        changeset = _changeset(s)
    with pytest.raises(DBAPIError, match="append-only"), sm.begin() as s:
        s.execute(
            sa.text("UPDATE reference_changesets SET kept = '[]' WHERE id = :c"), {"c": changeset}
        )


# ── transfers ────────────────────────────────────────────────────────────────


def test_oversized_chunk_violates_check(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        transfer = _transfer(s)
        _chunk(s, transfer, CHUNK_MAX)
    with pytest.raises(IntegrityError, match="body_size"), sm.begin() as s:
        _chunk(s, transfer, CHUNK_MAX + 1, seq=1)


def test_committed_is_exactly_a_transfer_with_a_changeset(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        changeset = _changeset(s)
        _transfer(s, status="committed", changeset=changeset)
    with sm.begin() as s:
        other = _changeset(s, release_no=2)
    for values in (
        {"status": "committed"},
        {"status": "open", "changeset": other},
        {"status": "abandoned", "changeset": other},
        {"status": "committed", "changeset": changeset},  # one transfer per changeset
        {"status": "done"},
        {"direction": "sideways"},
    ):
        with pytest.raises(IntegrityError), sm.begin() as s:
            _transfer(s, **values)  # type: ignore[arg-type]


def test_deleting_a_transfer_deletes_its_chunks_and_files(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        transfer = _transfer(s)
        _chunk(s, transfer, 10)
        _file(s, transfer)
    with sm.begin() as s:
        s.execute(sa.text("DELETE FROM release_transfers WHERE id = :t"), {"t": transfer})
    with sm() as s:
        for table in ("release_chunks", "release_files"):
            assert s.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one() == 0  # noqa: S608


# ── Downgrade and purge ──────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["release", "rollback_of_release"])
def test_downgrade_refuses_when_a_release_exists(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
    kind: str,
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        release = _changeset(s)
        _transfer(s, status="committed", changeset=release)
        if kind == "rollback_of_release":
            _changeset(s, kind="rollback", release_no=None, reverts=release)
    with sm() as s:
        before = s.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
    with pytest.raises(RuntimeError, match="release"):
        downgrade_to(DOWN_REVISION)
    with sm() as s:
        # A refused downgrade leaves the database where it was, whatever stacks above REVISION.
        assert s.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == before
        assert s.execute(sa.text("SELECT count(*) FROM release_transfers")).scalar_one() == 1


def test_downgrade_refuses_when_a_rollback_kept_rows(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """``kept`` would be dropped with its column: the record of rows a rollback left alone."""
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        publish = _changeset(s, kind="publish", release_no=None)
        s.execute(
            sa.text(
                "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
                "request_sha256, reverts_id, kept) VALUES ('rollback', ARRAY['x'], '{}', 'why', "
                "gen_random_uuid(), repeat('a', 64), :r, '[]')"
            ),
            {"r": publish},
        )
    with pytest.raises(RuntimeError, match="kept"):
        downgrade_to(DOWN_REVISION)


def test_up_down_up_is_clean(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    first = _catalog(sm)
    with sm.begin() as s:
        _changeset(s, kind="publish", release_no=None)
        transfer = _transfer(s)  # a transfer in progress is temporary and goes
        _chunk(s, transfer, 10)
        _file(s, transfer)
    downgrade_to(DOWN_REVISION)
    down = _catalog(sm)
    assert [row for row in down if row[0] in NEW_TABLES] == []
    gone = {"release_no", "source", "kept"}
    assert [row for row in down if row[0] == "reference_changesets" and row[1] in gone] == []
    with sm.begin() as s:
        refused = "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
        refused += "request_sha256) VALUES ('release', ARRAY['x'], '{}', 'w', gen_random_uuid(), "
        refused += "repeat('a', 64))"
        with pytest.raises(IntegrityError), s.begin_nested():
            s.execute(sa.text(refused))
    command.upgrade(Config("alembic.ini"), "head")
    assert _catalog(sm) == first
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM reference_changesets")).scalar_one() == 1


def test_purging_an_admin_keeps_transfers_and_changesets(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        admin = _user(s, "gone@example.com")
        release = _changeset(s, created_by=admin)
        committed = _transfer(s, status="committed", changeset=release, created_by=admin)
        open_ = _transfer(s, created_by=admin, direction="outgoing")
        _chunk(s, open_, 10)
        _file(s, open_)
    with sm.begin() as s:
        conn = s.connection()
        plan = plan_purge(conn, ("lemelyig.com",))
        execute_purge(conn, plan)
        assert plan.detached_rows["release_transfers.created_by"] == 2
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM users")).scalar_one() == 0
        rows = s.execute(
            sa.text("SELECT id, created_by, changeset_id FROM release_transfers ORDER BY status")
        ).all()
        assert {tuple(r) for r in rows} == {(committed, None, release), (open_, None, None)}
        assert s.execute(sa.text("SELECT created_by FROM reference_changesets")).all() == [(None,)]
        for table in ("release_chunks", "release_files"):
            assert s.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one() == 1  # noqa: S608
