"""Migration 0056_marking_progress (redesign L6): one table, three columns, clean downgrade."""

from __future__ import annotations

import uuid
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
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.teacher_papers import TeacherPaper
from tests.marking_fixtures import (  # noqa: F401 - pg_sessionmaker is a fixture
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
    seed_user,
)
from tests.test_migration_tutoring_enums import (
    current_revision,
    head_revision,
    object_names,
    public_tables,
    upgrade_head,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0056_marking_progress"
DOWN_REVISION = "0054_waitlist_email_confirmation"
TABLE = "marking_progress"
#: Names the diff check looks for: the new table and the three new columns.
TOUCHED = (TABLE, "page_crops", "metadata_json")


def _orm_names() -> set[str]:
    table = Base.metadata.tables[TABLE]
    names = {str(c.name) for c in table.constraints}
    return names | {str(i.name) for i in table.indexes}


def _columns(session: Session, table: str) -> set[str]:
    rows = session.execute(
        sa.text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
        {"t": table},
    )
    return {r[0] for r in rows}


def test_orm_declares_the_named_objects() -> None:
    assert _orm_names() == {"pk_marking_progress", "ck_marking_progress_owner_kind"}


def test_revision_chain_and_length() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_upgrade_creates_table_and_columns(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        assert object_names(session, [TABLE]) == _orm_names()
        assert {"attempt", "delivery", "error"} <= _columns(session, TABLE)
        assert {"metadata_json", "page_crops"} <= _columns(session, "uploads")
        assert "page_crops" in _columns(session, "teacher_papers")


def test_schema_matches_the_orm(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        diff = compare_metadata(
            MigrationContext.configure(session.connection(), opts={"compare_type": True}),
            Base.metadata,
        )
    assert [d for d in diff if any(name in repr(d) for name in TOUCHED)] == []


def test_attempt_defaults_to_zero(migrated_sessionmaker: sessionmaker[Session]) -> None:
    pid = uuid.uuid4()
    with migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text(f"INSERT INTO {TABLE} (paper_id, owner_kind) VALUES (:p, 'student')"),  # noqa: S608
            {"p": pid},
        )
    with migrated_sessionmaker() as session:
        row = session.execute(
            sa.text(f"SELECT attempt, delivery, error FROM {TABLE} WHERE paper_id = :p"),  # noqa: S608
            {"p": pid},
        ).one()
    assert tuple(row) == (0, None, None)


def test_json_columns_default_to_empty_lists(migrated_sessionmaker: sessionmaker[Session]) -> None:
    pid = uuid.uuid4()
    with migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text(f"INSERT INTO {TABLE} (paper_id, owner_kind) VALUES (:p, 'teacher')"),  # noqa: S608
            {"p": pid},
        )
    with migrated_sessionmaker() as session:
        row = session.execute(
            sa.text(
                f"SELECT questions, missing_pages, stage, mark_started_at FROM {TABLE} "  # noqa: S608
                "WHERE paper_id = :p"
            ),
            {"p": pid},
        ).one()
    assert tuple(row) == ([], [], None, None)


def test_owner_kind_is_checked(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text(f"INSERT INTO {TABLE} (paper_id, owner_kind) VALUES (:p, 'student')"),  # noqa: S608
            {"p": uuid.uuid4()},
        )
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text(f"INSERT INTO {TABLE} (paper_id, owner_kind) VALUES (:p, 'parent')"),  # noqa: S608
            {"p": uuid.uuid4()},
        )


def test_downgrade_then_upgrade(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    owner = seed_user(sm)
    seed_upload(sm, owner)  # a row that must survive both directions
    seed_teacher_paper(sm, seed_user(sm, Role.teacher))

    downgrade_to(DOWN_REVISION)
    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        assert TABLE not in public_tables(session)
        assert not ({"metadata_json", "page_crops"} & _columns(session, "uploads"))
        assert "page_crops" not in _columns(session, "teacher_papers")
        # teacher_papers.metadata_json predates this migration and must stay.
        assert "metadata_json" in _columns(session, "teacher_papers")
        assert session.execute(sa.text("SELECT count(*) FROM uploads")).scalar_one() == 1
        assert session.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar_one() == 1

    upgrade_head()
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert object_names(session, [TABLE]) == _orm_names()
        assert {"metadata_json", "page_crops"} <= _columns(session, "uploads")
        assert "page_crops" in _columns(session, "teacher_papers")
        assert session.execute(sa.text("SELECT count(*) FROM uploads")).scalar_one() == 1


def test_orm_and_fixtures_round_trip(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    owner = seed_user(pg_sessionmaker)
    teacher = seed_user(pg_sessionmaker, Role.teacher)
    upload_id = seed_upload(pg_sessionmaker, owner)
    paper_id = seed_teacher_paper(pg_sessionmaker, teacher, original_filename="t.pdf")
    crops = [{"page": 1, "corners": [[0, 0], [1, 0], [1, 1], [0, 1]], "rotation": 90}]
    with pg_sessionmaker.begin() as session:
        upload = session.get(Upload, upload_id)
        paper = session.get(TeacherPaper, paper_id)
        assert upload is not None
        assert paper is not None
        assert (upload.metadata_json, upload.page_crops, paper.page_crops) == (None, None, None)
        assert paper.original_filename == "t.pdf"
        upload.metadata_json = {"subject": "0625"}
        upload.page_crops = crops
        paper.page_crops = crops
        session.add(MarkingProgress(paper_id=upload_id, owner_kind="student"))
    with pg_sessionmaker() as session:
        upload = session.get(Upload, upload_id)
        paper = session.get(TeacherPaper, paper_id)
        progress = session.get(MarkingProgress, upload_id)
        assert upload is not None
        assert paper is not None
        assert progress is not None
        assert upload.metadata_json == {"subject": "0625"}
        assert upload.page_crops == crops
        assert paper.page_crops == crops
        assert (progress.attempt, progress.questions, progress.missing_pages) == (0, [], [])
        assert (progress.delivery, progress.error, progress.stage) == (None, None, None)
