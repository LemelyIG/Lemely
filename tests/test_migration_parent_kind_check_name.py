"""Migration 0066_parent_kind_check_name: one name for the kind CHECK, fresh or upgraded.

0062 (already merged) names the constraint ``ck_parent_instant_kind``; the model names it
``kind``. 0066 renames whatever a database holds to the model's name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from lemely.db.base import Base
from lemely.db.models import import_all_models
from tests.test_migration_tutoring_enums import head_revision, upgrade_head

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0066_parent_kind_check_name"
DOWN_REVISION = "0065_merge_parent_email_ref"
OLD_0062 = "0062_parent_instant_email_prefs"
TABLE = "parent_instant_email_prefs"
NEW_NAME = "ck_parent_instant_email_prefs_kind"
OLD_NAME = "ck_parent_instant_email_prefs_ck_parent_instant_kind"
_CHECK_NAMES = sa.text(
    "SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t) AND contype = 'c'"
)


def _check_names(session: Session) -> list[str]:
    return list(session.execute(_CHECK_NAMES, {"t": TABLE}).scalars())


def test_revision_chains_from_the_merge_head() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_model_names_the_constraint_like_the_migration_target() -> None:
    ddl = str(CreateTable(Base.metadata.tables[TABLE]).compile(dialect=postgresql.dialect()))
    assert f"CONSTRAINT {NEW_NAME} CHECK" in ddl


def test_fresh_database_ends_with_the_model_name(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker() as session:
        assert _check_names(session) == [NEW_NAME]


def test_database_that_ran_develops_0062_ends_with_the_same_name(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(OLD_0062)
    with sm() as session:
        assert _check_names(session) == [OLD_NAME]
    upgrade_head()
    with sm() as session:
        assert _check_names(session) == [NEW_NAME]


def test_upgrade_renames_a_constraint_with_any_other_name(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(OLD_0062)
    with sm.begin() as session:
        session.execute(
            sa.text(f'ALTER TABLE {TABLE} RENAME CONSTRAINT "{OLD_NAME}" TO "hand_named"')
        )
    upgrade_head()
    with sm() as session:
        assert _check_names(session) == [NEW_NAME]


def test_upgrade_leaves_a_constraint_that_already_has_the_new_name(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(DOWN_REVISION)
    with sm.begin() as session:
        session.execute(
            sa.text(f'ALTER TABLE {TABLE} RENAME CONSTRAINT "{OLD_NAME}" TO "{NEW_NAME}"')
        )
    with sm() as session:
        assert _check_names(session) == [NEW_NAME]
    upgrade_head()
    with sm() as session:
        assert _check_names(session) == [NEW_NAME]


def test_downgrade_restores_the_name_0062_created(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(DOWN_REVISION)
    with sm() as session:
        assert _check_names(session) == [OLD_NAME]
        # Downgrading below a merge revision leaves every sibling branch applied, so the table
        # holds one row per head: DOWN_REVISION, 0065_merge_reference_billing (the other
        # parent of 0066_merge_billing_parent_email; 0064_reference_admin and
        # 0064_usage_job_close_once are its ancestors, not heads), 0065_merge_upload_reference
        # (the upload chain's join with reference admin) and 0062_practice_question_states,
        # which 0071_merge_practice_states joins to this chain.
        assert set(
            session.execute(sa.text("SELECT version_num FROM alembic_version")).scalars()
        ) == {
            DOWN_REVISION,
            "0065_merge_reference_billing",
            "0065_merge_upload_reference",
            "0062_practice_question_states",
        }
    upgrade_head()
    with sm() as session:
        assert _check_names(session) == [NEW_NAME]
        assert session.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == (
            head_revision()
        )
