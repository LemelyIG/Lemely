"""Quiz marking claim fence: one caller marks a submission, even under redelivery.

Fixtures reuse the helpers of ``tests/test_quiz_marking_repo.py`` (each test gets its own
throwaway ``lemely_test_*`` database from its ``pg_sessionmaker``). The migration round-trip
runs the real ``0062_quiz_marking_claim`` revision on its own throwaway database.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models.enums import QuizSubmissionStatus
from lemely.db.models.quizzes import QuizSubmission
from lemely.db.quiz_marking_repo import QuizMarkingService
from lemely.runtime.config import DatabaseSettings
from tests.test_quiz_marking_repo import (  # noqa: F401  (fixtures are used by name)
    _assigned_quiz,
    _enroll,
    _never_called_gemini_client,
    _submit_with_answer,
    attempt_repo,
    bank_service,
    class_service,
    pg_sessionmaker,
    quiz_service,
    taking_service,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.class_repo import ClassService
    from lemely.db.quiz_repo import QuizService
    from lemely.db.quiz_taking_repo import QuizTakingService


@pytest.fixture
def quiz_marking_service(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempt_repo: AttemptRepository,  # noqa: F811
    tmp_path: Path,
) -> QuizMarkingService:
    return QuizMarkingService(pg_sessionmaker, attempt_repo, _never_called_gemini_client(tmp_path))


@pytest.fixture
def submitted_submission_id(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_service: QuizService,  # noqa: F811
    class_service: ClassService,  # noqa: F811
    taking_service: QuizTakingService,  # noqa: F811
) -> uuid.UUID:
    _teacher, class_id, assignment_id = _assigned_quiz(
        quiz_service, class_service, pg_sessionmaker, mcq=True
    )
    student = _enroll(pg_sessionmaker, class_id)
    return _submit_with_answer(taking_service, student, assignment_id, answer_text="B")


@pytest.fixture
def marked_submission_id(
    submitted_submission_id: uuid.UUID, quiz_marking_service: QuizMarkingService
) -> uuid.UUID:
    result = quiz_marking_service.mark_submission(submitted_submission_id)
    assert result.status == QuizSubmissionStatus.marked
    return submitted_submission_id


@pytest.fixture
def in_progress_submission_id(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_service: QuizService,  # noqa: F811
    class_service: ClassService,  # noqa: F811
    taking_service: QuizTakingService,  # noqa: F811
) -> uuid.UUID:
    _teacher, class_id, assignment_id = _assigned_quiz(
        quiz_service, class_service, pg_sessionmaker, mcq=True
    )
    student = _enroll(pg_sessionmaker, class_id)
    taking_service.get_take(student, assignment_id)  # opens it: in_progress, never submitted
    with pg_sessionmaker() as session:
        row = session.scalars(sa.select(QuizSubmission)).one()
        assert row.status == QuizSubmissionStatus.in_progress
        return row.id


def test_only_the_first_claim_wins(
    quiz_marking_service: QuizMarkingService, submitted_submission_id: uuid.UUID
) -> None:
    assert quiz_marking_service.claim_marking(submitted_submission_id) is True
    assert quiz_marking_service.claim_marking(submitted_submission_id) is False


def test_a_marked_submission_cannot_be_claimed(
    quiz_marking_service: QuizMarkingService, marked_submission_id: uuid.UUID
) -> None:
    assert quiz_marking_service.claim_marking(marked_submission_id) is False


def test_an_in_progress_submission_cannot_be_claimed(
    quiz_marking_service: QuizMarkingService, in_progress_submission_id: uuid.UUID
) -> None:
    assert quiz_marking_service.claim_marking(in_progress_submission_id) is False


def test_a_claim_stamps_the_submission(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    assert quiz_marking_service.claim_marking(str(submitted_submission_id)) is True
    with pg_sessionmaker() as session:
        row = session.get(QuizSubmission, submitted_submission_id)
        assert row is not None
        assert row.marking_claimed_at is not None
        assert row.status == QuizSubmissionStatus.submitted


@contextmanager
def _throwaway_db() -> Iterator[tuple[Config, Engine]]:
    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect():
            pass
    except OperationalError:
        pytest.skip("local Postgres not reachable")
    dbname = f"lemely_mig0062_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    url = make_url(base_url).set(database=dbname)
    rendered = url.render_as_string(hide_password=False)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", rendered)
    previous = os.environ.get("LEMELY_DATABASE__URL")
    os.environ["LEMELY_DATABASE__URL"] = rendered
    engine = create_engine(url)
    try:
        yield cfg, engine
    finally:
        os.environ.pop("LEMELY_DATABASE__URL", None)
        if previous is not None:
            os.environ["LEMELY_DATABASE__URL"] = previous
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


def _claim_column(engine: Engine) -> tuple[str, str] | None:
    with engine.connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'quiz_submissions' AND column_name = 'marking_claimed_at'"
            )
        ).first()
    return None if row is None else (row[0], row[1])


def test_migration_0062_round_trip() -> None:
    with _throwaway_db() as (cfg, engine):
        command.upgrade(cfg, "0061_flashcard_generation")
        assert _claim_column(engine) is None
        command.upgrade(cfg, "0062_quiz_marking_claim")
        assert _claim_column(engine) == ("timestamp with time zone", "YES")
        command.downgrade(cfg, "0061_flashcard_generation")
        assert _claim_column(engine) is None
