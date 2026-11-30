"""Migration 0055_mark_challenges: one table plus one ``reviewreason`` member (lane L7).

A student's challenge to one marked answer. One per question (unique), cascade with
the attempt, the question and the student, and a SET NULL link to the queue row it
opened. The downgrade drops the table and rewrites any ``student_challenge`` queue
rows to ``manual``. Postgres cannot drop an enum value, so the member stays, and
``ADD VALUE IF NOT EXISTS`` makes the re-upgrade idempotent.
"""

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
from tests.test_migration_tutoring_enums import current_revision, head_revision, upgrade_head

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0055_mark_challenges"
DOWN_REVISION = "0061_flashcard_generation"
TABLE = "mark_challenges"


def _seed_question(session: Session) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """One student, one attempt, one question. Returns (student, attempt, question)."""
    student, attempt, question = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    session.execute(
        sa.text("INSERT INTO users (id, email, role) VALUES (:id, :e, 'student')"),
        {"id": student, "e": f"{student}@example.com"},
    )
    session.execute(
        sa.text(
            "INSERT INTO attempts (id, user_id, awarded_marks, maximum_marks, percentage, "
            "recorded_at, origin, needs_teacher_review) "
            "VALUES (:id, :u, 1, 4, 25.0, now(), 'past_paper', false)"
        ),
        {"id": attempt, "u": student},
    )
    session.execute(
        sa.text(
            "INSERT INTO question_results (id, attempt_id, question_id, awarded_marks, "
            "maximum_marks, confidence_band, confidence_score, needs_teacher_review, "
            "marker_source, matched_point_ids) "
            "VALUES (:id, :a, '1', 1, 4, 'high', 0.82, false, 'ai', '[]'::jsonb)"
        ),
        {"id": question, "a": attempt},
    )
    return student, attempt, question


def _insert_challenge(
    session: Session, student: uuid.UUID, attempt: uuid.UUID, question: uuid.UUID, reason: str
) -> None:
    session.execute(
        sa.text(
            "INSERT INTO mark_challenges (attempt_id, question_result_id, student_id, reason, "
            "confidence_at_send) VALUES (:a, :q, :s, :r, 0.82)"
        ),
        {"a": attempt, "q": question, "s": student, "r": reason},
    )


def test_revision_chains_from_0060() -> None:
    script_dir = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script_dir.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_table_matches_the_orm_and_the_enum_has_the_member(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        members = set(
            session.execute(
                sa.text("SELECT unnest(enum_range(NULL::reviewreason))::text")
            ).scalars()
        )
        assert "student_challenge" in members
        diff = compare_metadata(
            MigrationContext.configure(session.connection(), opts={"compare_type": True}),
            Base.metadata,
        )
    assert [d for d in diff if TABLE in repr(d)] == []


def test_one_challenge_per_question(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as session:
        student, attempt, question = _seed_question(session)
        _insert_challenge(session, student, attempt, question, "x" * 40)
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as session:
        _insert_challenge(session, student, attempt, question, "y" * 40)


@pytest.mark.parametrize("length", [19, 1001])
def test_reason_length_is_bounded(
    migrated_sessionmaker: sessionmaker[Session], length: int
) -> None:
    with migrated_sessionmaker.begin() as session:
        student, attempt, question = _seed_question(session)
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as session:
        _insert_challenge(session, student, attempt, question, "z" * length)


def test_deleting_the_attempt_cascades(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as session:
        student, attempt, question = _seed_question(session)
        _insert_challenge(session, student, attempt, question, "x" * 40)
    with migrated_sessionmaker.begin() as session:
        session.execute(sa.text("DELETE FROM attempts WHERE id = :a"), {"a": attempt})
    with migrated_sessionmaker() as session:
        assert session.execute(sa.text("SELECT count(*) FROM mark_challenges")).scalar_one() == 0


def test_upgrade_downgrade_upgrade_round_trip(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as session:
        student, attempt, question = _seed_question(session)
        session.execute(
            sa.text(
                "INSERT INTO review_queue (attempt_id, question_result_id, reason) "
                "VALUES (:a, :q, 'student_challenge')"
            ),
            {"a": attempt, "q": question},
        )

    downgrade_to(DOWN_REVISION)

    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        tables = set(
            session.execute(
                sa.text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            ).scalars()
        )
        assert TABLE not in tables
        assert (
            session.execute(
                sa.text("SELECT reason::text FROM review_queue WHERE attempt_id = :a"),
                {"a": attempt},
            ).scalar_one()
            == "manual"
        )

    upgrade_head()

    with sm() as session:
        assert current_revision(session) == head_revision()
