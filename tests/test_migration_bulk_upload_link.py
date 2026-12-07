"""Migration 0064_bulk_upload_link (redesign L6): upload batches and link state on papers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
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

REVISION = "0064_bulk_upload_link"
DOWN_REVISION = "0063_upload_results_link"
NEW_COLUMNS = {"batch_id", "link_state", "link_candidates"}
NEW_NAMES = NEW_COLUMNS | {
    "teacher_upload_batches",
    "ix_teacher_papers_batch_id",
    "uq_teacher_papers_batch_student",
    "ck_teacher_papers_link_state",
    "ck_teacher_upload_batches_release_pair",
    "ck_teacher_upload_batches_releaser_is_uploader",
    "ix_teacher_upload_batches_uploaded_by_created_at",
}


def _columns(session: Session) -> set[str]:
    rows = session.execute(
        sa.text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'teacher_papers'"
        )
    )
    return {r[0] for r in rows}


def _table_exists(session: Session) -> bool:
    return bool(
        session.execute(sa.text("SELECT to_regclass('public.teacher_upload_batches')")).scalar_one()
    )


def _leftovers(session: Session) -> set[str]:
    """Every index, constraint and table of the new schema still present."""
    found: set[str] = set()
    found |= {
        r[0]
        for r in session.execute(
            sa.text("SELECT indexname FROM pg_indexes WHERE indexname = ANY(:n)"),
            {"n": sorted(NEW_NAMES)},
        )
    }
    found |= {
        r[0]
        for r in session.execute(
            sa.text("SELECT conname FROM pg_constraint WHERE conname = ANY(:n)"),
            {"n": sorted(NEW_NAMES)},
        )
    }
    found |= {
        r[0]
        for r in session.execute(
            sa.text(
                "SELECT conname FROM pg_constraint "
                "WHERE conname LIKE 'fk_teacher_papers_batch_id%' "
                "OR conname LIKE 'fk_teacher_upload_batches%'"
            )
        )
    }
    return found


def _new_batch(sm: sessionmaker[Session], owner: uuid.UUID) -> uuid.UUID:
    batch = uuid.uuid4()
    with sm.begin() as session:
        session.execute(
            sa.text("INSERT INTO teacher_upload_batches (id, uploaded_by) VALUES (:b, :u)"),
            {"b": batch, "u": owner},
        )
    return batch


def test_revision_chain_and_length() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_revision_is_in_the_single_head_lineage() -> None:
    """One head includes both the bulk upload and reference admin revisions."""
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    (head,) = script.get_heads()
    ancestry = {rev.revision for rev in script.iterate_revisions(head, "base")}
    assert {REVISION, "0064_reference_admin"} <= ancestry
    merge = script.get_revision("0065_merge_upload_reference")
    assert merge is not None
    assert set(merge.down_revision) == {REVISION, "0064_reference_admin"}


def test_upgrade_adds_table_and_columns(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        assert _table_exists(session)
        assert _columns(session) >= NEW_COLUMNS


def test_schema_matches_the_orm(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        diff = compare_metadata(
            MigrationContext.configure(session.connection(), opts={"compare_type": True}),
            Base.metadata,
        )
    assert [d for d in diff if any(name in repr(d) for name in NEW_NAMES)] == []


def test_existing_rows_have_no_link(migrated_sessionmaker: sessionmaker[Session]) -> None:
    paper = seed_teacher_paper(
        migrated_sessionmaker, seed_user(migrated_sessionmaker, Role.teacher)
    )
    with migrated_sessionmaker() as session:
        row = session.execute(
            sa.text(
                "SELECT batch_id, link_state, link_candidates FROM teacher_papers WHERE id = :p"
            ),
            {"p": paper},
        ).one()
    assert tuple(row) == (None, None, None)


def test_unknown_link_state_is_rejected(migrated_sessionmaker: sessionmaker[Session]) -> None:
    paper = seed_teacher_paper(
        migrated_sessionmaker, seed_user(migrated_sessionmaker, Role.teacher)
    )
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text("UPDATE teacher_papers SET link_state = 'bogus' WHERE id = :p"), {"p": paper}
        )


@pytest.mark.parametrize(
    "state",
    ["auto", "confirmed", "declined", "weak", "no_match", "no_name", "no_roster", "read_failed"],
)
def test_every_listed_link_state_is_accepted(
    migrated_sessionmaker: sessionmaker[Session], state: str
) -> None:
    paper = seed_teacher_paper(
        migrated_sessionmaker, seed_user(migrated_sessionmaker, Role.teacher)
    )
    with migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text("UPDATE teacher_papers SET link_state = :s WHERE id = :p"),
            {"s": state, "p": paper},
        )


def test_release_needs_both_halves(migrated_sessionmaker: sessionmaker[Session]) -> None:
    teacher = seed_user(migrated_sessionmaker, Role.teacher)
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO teacher_upload_batches (uploaded_by, released_at) VALUES (:u, :t)"
            ),
            {"u": teacher, "t": datetime.now(UTC)},
        )
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO teacher_upload_batches (uploaded_by, released_by) VALUES (:u, :u)"
            ),
            {"u": teacher},
        )
    with migrated_sessionmaker.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO teacher_upload_batches (uploaded_by, released_at, released_by) "
                "VALUES (:u, :t, :u)"
            ),
            {"u": teacher, "t": datetime.now(UTC)},
        )


def test_only_the_uploader_can_be_the_releaser(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    uploader = seed_user(sm, Role.teacher)
    other = seed_user(sm, Role.teacher)
    with pytest.raises(IntegrityError), sm.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO teacher_upload_batches (uploaded_by, released_at, released_by) "
                "VALUES (:u, :t, :o)"
            ),
            {"u": uploader, "t": datetime.now(UTC), "o": other},
        )


def test_deleting_the_releasing_user_removes_the_batch_and_papers(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    batch = _new_batch(sm, teacher)
    with sm.begin() as session:
        session.execute(
            sa.text(
                "UPDATE teacher_upload_batches SET released_at = :t, released_by = :u WHERE id = :b"
            ),
            {"t": datetime.now(UTC), "u": teacher, "b": batch},
        )
    seed_teacher_paper(sm, teacher, batch_id=batch)
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM users WHERE id = :u"), {"u": teacher})
    with sm() as session:
        assert (
            session.execute(sa.text("SELECT count(*) FROM teacher_upload_batches")).scalar_one()
            == 0
        )
        assert session.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar_one() == 0


def test_one_live_paper_per_student_per_batch(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    student = seed_user(sm, Role.student)
    batch = _new_batch(sm, teacher)
    seed_teacher_paper(sm, teacher, batch_id=batch, student_id=student)
    with pytest.raises(IntegrityError):
        seed_teacher_paper(sm, teacher, batch_id=batch, student_id=student)
    # A deleted duplicate is allowed.
    seed_teacher_paper(
        sm, teacher, batch_id=batch, student_id=student, deleted_at=datetime.now(UTC)
    )
    # So is a pair with no student, and the same student outside the batch.
    seed_teacher_paper(sm, teacher, batch_id=batch)
    seed_teacher_paper(sm, teacher, batch_id=batch)
    seed_teacher_paper(sm, teacher, student_id=student)
    seed_teacher_paper(sm, teacher, student_id=student)


def test_deleting_a_batch_cascades_to_its_papers(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    batch = _new_batch(sm, teacher)
    seed_teacher_paper(sm, teacher, batch_id=batch)
    keep = seed_teacher_paper(sm, teacher)
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM teacher_upload_batches WHERE id = :b"), {"b": batch})
    with sm() as session:
        ids = [r[0] for r in session.execute(sa.text("SELECT id FROM teacher_papers"))]
    assert ids == [keep]


def test_releaser_fk_cascades(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        rule = session.execute(
            sa.text(
                "SELECT confdeltype FROM pg_constraint "
                "WHERE conname = 'fk_teacher_upload_batches_released_by_users'"
            )
        ).scalar_one()
    assert rule == "c"


def test_downgrade_then_upgrade(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    seed_teacher_paper(sm, seed_user(sm, Role.teacher))  # must survive both directions
    with sm() as session:
        assert "ck_teacher_upload_batches_releaser_is_uploader" in _leftovers(session)

    downgrade_to(DOWN_REVISION)
    with sm() as session:
        assert set(MigrationContext.configure(session.connection()).get_current_heads()) == {
            DOWN_REVISION,
            "0071_upload_run_claim",
            "0072_merge_practice_automation",
        }
        assert not (NEW_COLUMNS & _columns(session))
        assert not _table_exists(session)
        assert _leftovers(session) == set()
        assert session.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar_one() == 1

    upgrade_head()
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert _table_exists(session)
        assert _columns(session) >= NEW_COLUMNS
        assert session.execute(sa.text("SELECT count(*) FROM teacher_papers")).scalar_one() == 1
