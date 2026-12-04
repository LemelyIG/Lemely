"""Migration 0068_scheme_unused_since: the retention clock of a private mark scheme.

One nullable column on ``upload_scheme_versions`` and a partial index that is the erase job's work
list. The migration backfills the clock for copies that hold a scheme and that nothing live uses,
so a database that holds rows (or went down and up again) has no copy no job will ever erase.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.models.enums import Role
from tests.marking_fixtures import seed_upload, seed_user
from tests.test_migration_tutoring_enums import current_revision, head_revision, upgrade_head

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0068_scheme_unused_since"
DOWN_REVISION = "0065_missing_pages_storage"
TABLE = "upload_scheme_versions"
COLUMN = "unused_since"
INDEX = "ix_upload_scheme_versions_unused_since"
INDEX_PREDICATE = "unused_since IS NOT NULL AND scheme IS NOT NULL"


def _column(session: Session) -> Any:
    return session.execute(
        sa.text(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c"
        ),
        {"t": TABLE, "c": COLUMN},
    ).first()


def _column_count(session: Session) -> int:
    return int(
        session.execute(
            sa.text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t"
            ),
            {"t": TABLE},
        ).scalar_one()
    )


def _index_def(session: Session) -> str | None:
    return session.execute(
        sa.text("SELECT indexdef FROM pg_indexes WHERE indexname = :i"), {"i": INDEX}
    ).scalar_one_or_none()


def _version(
    sm: sessionmaker[Session], upload: uuid.UUID, number: int, *, scheme: bool = True
) -> uuid.UUID:
    with sm.begin() as session:
        return session.execute(
            sa.text(
                "INSERT INTO upload_scheme_versions "
                "(upload_id, version, source_kind, source_revision, input_identity, "
                "scheme_sha256, scheme, retired_at) "
                "VALUES (:u, :n, 'corpus', :rev, 'i', :sha, CAST(:scheme AS jsonb), :retired) "
                "RETURNING id"
            ),
            {
                "u": upload,
                "n": number,
                "rev": f"rev-{number}",
                "sha": "a" * 64,
                "scheme": '{"questions": []}' if scheme else None,
                "retired": None if scheme else datetime.now(UTC),
            },
        ).scalar_one()


def _generation(
    sm: sessionmaker[Session], upload: uuid.UUID, version: uuid.UUID, *, state: str
) -> uuid.UUID:
    """A generation of ``upload`` pointing at ``version``; ``state`` is claimed or withdrawn."""
    now = datetime.now(UTC)
    with sm.begin() as session:
        return session.execute(
            sa.text(
                "INSERT INTO marking_generations (upload_id, run_attempt, generation, lane, "
                "scope, state, claim_identity, consent_at, main_epoch, mcq_epoch, "
                "lease_expires_at, scheme_version_id) "
                "VALUES (:u, 0, 1, 'main', 'partial', :s, 'photos', :now, 0, 0, :exp, :v) "
                "RETURNING id"
            ),
            {"u": upload, "s": state, "now": now, "exp": now + timedelta(minutes=15), "v": version},
        ).scalar_one()


def _unused_since(session: Session, version: uuid.UUID) -> datetime | None:
    return session.execute(
        sa.text("SELECT unused_since FROM upload_scheme_versions WHERE id = :v"), {"v": version}
    ).scalar_one()


# --- the chain ---------------------------------------------------------------------


def test_revision_chain_and_length() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_chain_is_linear() -> None:
    """One head, and REVISION is on the chain below it (not pinned to being the head)."""
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    (head,) = script.get_heads()
    ancestry = {r.revision for r in script.iterate_revisions(head, "base")}
    assert REVISION in ancestry
    assert DOWN_REVISION in ancestry


# --- shape -------------------------------------------------------------------------


def test_upgrade_adds_a_nullable_timestamp_without_a_default(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker() as session:
        data_type, nullable, default = _column(session)
    assert data_type == "timestamp with time zone"
    assert nullable == "YES"
    assert default is None


def test_the_index_is_partial_on_a_running_clock_and_a_held_scheme(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker() as session:
        definition = _index_def(session)
    assert definition is not None
    assert "(unused_since)" in definition
    assert INDEX_PREDICATE in definition.replace("(", "").replace(")", "")


def test_schema_matches_the_orm(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        diff = compare_metadata(
            MigrationContext.configure(
                session.connection(), opts={"compare_type": True, "compare_server_default": True}
            ),
            Base.metadata,
        )
    assert [d for d in diff if TABLE in repr(d) or INDEX in repr(d)] == []


def test_the_clock_is_the_only_column_added(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker() as session:
        assert _column_count(session) == 11  # the ten of 0065 and the clock


def test_a_fresh_version_has_no_clock(migrated_sessionmaker: sessionmaker[Session]) -> None:
    upload = seed_upload(migrated_sessionmaker, seed_user(migrated_sessionmaker, Role.student))
    version = _version(migrated_sessionmaker, upload, 1)
    with migrated_sessionmaker() as session:
        assert _unused_since(session, version) is None


# --- downgrade, re-upgrade and the backfill -----------------------------------------------


def test_downgrade_drops_the_clock_and_keeps_the_rows_then_upgrade_backfills(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    owner = seed_user(sm, Role.student)
    unused = _version(sm, seed_upload(sm, owner), 1)
    erased = _version(sm, seed_upload(sm, owner), 1, scheme=False)
    used_upload = seed_upload(sm, owner)
    used = _version(sm, used_upload, 1)
    _generation(sm, used_upload, used, state="claimed")
    ended_upload = seed_upload(sm, owner)
    ended = _version(sm, ended_upload, 1)
    _generation(sm, ended_upload, ended, state="withdrawn")

    downgrade_to(DOWN_REVISION)
    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        assert _column(session) is None
        assert _index_def(session) is None
        assert _column_count(session) == 10
        count = session.execute(sa.text("SELECT count(*) FROM upload_scheme_versions")).scalar_one()
        assert count == 4

    before = datetime.now(UTC)
    upgrade_head()
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert _column(session) is not None
        assert _index_def(session) is not None
        stamped = {
            name: _unused_since(session, version)
            for name, version in {
                "unused": unused,
                "erased": erased,
                "used": used,
                "ended": ended,
            }.items()
        }
    # The clock starts now on copies that hold a scheme and that nothing live uses; a copy still
    # in use and one already erased get none.
    assert stamped["unused"] is not None
    assert stamped["ended"] is not None
    assert before <= stamped["unused"] <= datetime.now(UTC)
    assert stamped["used"] is None
    assert stamped["erased"] is None


def test_the_migration_creates_no_other_object(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """Going down and up again leaves the other tables' columns and indexes as they were."""
    sm, downgrade_to = migrated_sessionmaker_with_downgrade

    def snapshot(session: Session) -> set[tuple[Any, ...]]:
        columns = session.execute(
            sa.text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name <> :t"
            ),
            {"t": TABLE},
        )
        indexes = session.execute(
            sa.text(
                "SELECT tablename, indexname FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename <> :t"
            ),
            {"t": TABLE},
        )
        return {("c", *r) for r in columns} | {("i", *r) for r in indexes}

    with sm() as session:
        before = snapshot(session)
    downgrade_to(DOWN_REVISION)
    upgrade_head()
    with sm() as session:
        assert snapshot(session) == before
