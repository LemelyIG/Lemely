"""Migration 0055_parent_weekly_email_prefs: per-child, per-subject weekly email flags."""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from lemely.db.base import Base
from lemely.db.models import import_all_models
from tests.test_migration_tutoring_enums import current_revision, head_revision, upgrade_head

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0055_parent_weekly_email_prefs"
DOWN_REVISION = "0054_waitlist_email_confirmation"
TABLE = "parent_weekly_email_prefs"
_EXISTS = sa.text("SELECT to_regclass(:t) IS NOT NULL")


def test_revision_chains_from_its_parent() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_table_matches_the_orm(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as session:
        assert session.execute(_EXISTS, {"t": TABLE}).scalar_one() is True
        diff = compare_metadata(
            MigrationContext.configure(session.connection(), opts={"compare_type": True}),
            Base.metadata,
        )
    assert [d for d in diff if TABLE in repr(d)] == []


def test_upgrade_downgrade_upgrade_round_trip(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(DOWN_REVISION)
    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        assert session.execute(_EXISTS, {"t": TABLE}).scalar_one() is False
    upgrade_head()
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert session.execute(_EXISTS, {"t": TABLE}).scalar_one() is True
