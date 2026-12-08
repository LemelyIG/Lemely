"""Migration 0062_parent_instant_email_prefs: per-parent, per-kind instant email flags."""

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

REVISION = "0062_parent_instant_email_prefs"
DOWN_REVISION = "0061_parent_weekly_email_prefs"
TABLE = "parent_instant_email_prefs"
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
        heads = MigrationContext.configure(session.connection()).get_current_heads()
        # Un-merging below 0065 leaves each sibling branch applied as a head of its own: the
        # reference-billing join, the bulk-upload join (the one lane that does not descend from
        # this revision) and 0062_practice_question_states, which 0071 joins to this chain.
        assert set(heads) == {
            DOWN_REVISION,
            "0065_merge_reference_billing",
            "0065_merge_upload_reference",
            "0062_practice_question_states",
        }
        assert session.execute(_EXISTS, {"t": TABLE}).scalar_one() is False
        assert session.execute(_EXISTS, {"t": "parent_weekly_email_prefs"}).scalar_one() is True
        assert session.execute(_EXISTS, {"t": "reference_changesets"}).scalar_one() is True
    upgrade_head()
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert session.execute(_EXISTS, {"t": TABLE}).scalar_one() is True


def test_single_alembic_head_includes_both_branches() -> None:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert len(script.get_heads()) == 1
    revisions = {r.revision for r in script.walk_revisions()}
    assert {
        REVISION,
        "0064_reference_admin",
        "0065_merge_parent_email_ref",
        "0066_merge_billing_parent_email",
        "0068_reference_release",
    } <= revisions


def test_primary_key_and_kind_check_exist(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        rows = session.execute(
            sa.text(
                "SELECT conname, contype, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = to_regclass(:t)"
            ),
            {"t": TABLE},
        ).all()
    by_type = {contype: (name, definition) for name, contype, definition in rows}
    assert "PRIMARY KEY (parent_id, kind)" in by_type["p"][1]
    assert by_type["c"][0] == "ck_parent_instant_email_prefs_kind"
    assert all(k in by_type["c"][1] for k in ("paper_marked", "teacher_message", "look_at"))
