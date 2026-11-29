"""Migration 0063_upload_results_link (redesign L6): three nullable columns, clean downgrade."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.models.enums import Role
from tests.marking_fixtures import seed_teacher_paper, seed_user
from tests.test_migration_tutoring_enums import (
    current_revision,
    head_revision,
    upgrade_head,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0063_upload_results_link"
DOWN_REVISION = "0062_marking_progress"
NEW_COLUMNS = {"result_class_id", "result_exam_key", "result_attempt_id"}


def _columns(session: Session) -> set[str]:
    rows = session.execute(
        sa.text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'teacher_papers'"
        )
    )
    return {r[0] for r in rows}


def test_revision_chain_and_length() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_upgrade_adds_the_columns(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        assert _columns(session) >= NEW_COLUMNS


def test_schema_matches_the_orm(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        diff = compare_metadata(
            MigrationContext.configure(session.connection(), opts={"compare_type": True}),
            Base.metadata,
        )
    assert [d for d in diff if any(name in repr(d) for name in NEW_COLUMNS)] == []


def test_a_class_link_needs_both_halves(migrated_sessionmaker: sessionmaker[Session]) -> None:
    teacher = seed_user(migrated_sessionmaker, Role.teacher)
    paper = seed_teacher_paper(migrated_sessionmaker, teacher)
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text("UPDATE teacher_papers SET result_exam_key = '0580:2024:m' WHERE id = :p"),
            {"p": paper},
        )


def test_existing_rows_have_no_link(migrated_sessionmaker: sessionmaker[Session]) -> None:
    teacher = seed_user(migrated_sessionmaker, Role.teacher)
    paper = seed_teacher_paper(migrated_sessionmaker, teacher)
    with migrated_sessionmaker() as session:
        row = session.execute(
            sa.text(
                "SELECT result_class_id, result_exam_key, result_attempt_id FROM teacher_papers "
                "WHERE id = :p"
            ),
            {"p": paper},
        ).one()
    assert tuple(row) == (None, None, None)


def test_downgrade_then_upgrade(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    seed_teacher_paper(sm, seed_user(sm, Role.teacher))  # must survive both directions

    downgrade_to(DOWN_REVISION)
    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        assert not (NEW_COLUMNS & _columns(session))
        assert session.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar_one() == 1

    upgrade_head()
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert _columns(session) >= NEW_COLUMNS
        assert session.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar_one() == 1


def test_chain_is_linear_after_develop() -> None:
    """One head, and L6 sits after develop's flashcard migration (no merge revision)."""
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_heads() == ["0063_upload_results_link"]
    order: list[str] = []
    rev: str | None = "0063_upload_results_link"
    while rev is not None and len(order) < 4:
        order.append(rev)
        down = script.get_revision(rev).down_revision
        # 0060_merge_heads is an existing two-parent merge; stop after reaching it.
        rev = down if isinstance(down, str) else None
    assert order == [
        "0063_upload_results_link",
        "0062_marking_progress",
        "0061_flashcard_generation",
        "0060_merge_heads",
    ]
