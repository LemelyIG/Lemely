"""Quiz marking claim fence: one caller marks a submission, even under redelivery.

Fixtures reuse the helpers of ``tests/test_quiz_marking_repo.py`` (each test gets its own
throwaway ``lemely_test_*`` database from its ``pg_sessionmaker``). The migration round-trip
runs the real ``0062_quiz_marking_claim`` revision on its own throwaway database.
"""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import QuizSubmissionStatus
from lemely.db.models.quizzes import QuizSubmission
from lemely.db.quiz_marking_repo import MARKING_ABANDONED, RECOVERY_WINDOW, QuizMarkingService
from lemely.runtime.config import DatabaseSettings
from tests.test_quiz_marking_repo import (  # noqa: F401  (fixtures are used by name)
    _assigned_quiz,
    _enroll,
    _gemini_client_and_mock,
    _mock_marker_response,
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
    from collections.abc import Callable, Iterator
    from datetime import datetime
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


def _age(
    sessionmaker_: sessionmaker[Session],
    submission_id: uuid.UUID,
    *,
    submitted: timedelta | None = None,
    claimed: timedelta | None = None,
) -> None:
    """Move a submission's timestamps into the past by the given amounts (DB clock)."""
    values: dict[str, object] = {}
    if submitted is not None:
        values["submitted_at"] = sa.func.now() - submitted
    if claimed is not None:
        values["marking_claimed_at"] = sa.func.now() - claimed
    with sessionmaker_.begin() as session:
        session.execute(
            sa.update(QuizSubmission).where(QuizSubmission.id == submission_id).values(**values)
        )


def test_a_claim_whose_run_died_is_reclaimable_after_the_deadline(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    assert quiz_marking_service.claim_marking(submitted_submission_id) is True
    _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(minutes=5))
    assert quiz_marking_service.claim_marking(submitted_submission_id) is False
    _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(hours=2))
    assert quiz_marking_service.claim_marking(submitted_submission_id) is True
    assert quiz_marking_service.claim_marking(submitted_submission_id) is False  # fresh again


def test_stuck_submissions_are_unclaimed_old_ones_and_dead_claims(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    sid = str(submitted_submission_id)
    _age(pg_sessionmaker, submitted_submission_id, submitted=timedelta(minutes=2))
    assert quiz_marking_service.stuck_submission_ids() == []  # too recent to be lost
    _age(pg_sessionmaker, submitted_submission_id, submitted=timedelta(minutes=30))
    assert quiz_marking_service.stuck_submission_ids() == [sid]
    assert quiz_marking_service.claim_marking(submitted_submission_id) is True
    assert quiz_marking_service.stuck_submission_ids() == []  # a live claim is working
    _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(hours=2))
    assert quiz_marking_service.stuck_submission_ids() == [sid]


def test_a_marked_submission_is_never_stuck(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    marked_submission_id: uuid.UUID,
) -> None:
    _age(
        pg_sessionmaker,
        marked_submission_id,
        submitted=timedelta(days=1),
        claimed=timedelta(days=1),
    )
    assert quiz_marking_service.stuck_submission_ids() == []


# ---------------------------------------------------------------------------
# Fencing: the claim's marking_claimed_at is the run's token (user decision 2026-12-01).
# A run that lost it stops before its next paid call and writes nothing.
# ---------------------------------------------------------------------------


def _take_over(sm: sessionmaker[Session], service: QuizMarkingService, sid: uuid.UUID) -> object:
    """Age the live claim past the lease and let a newer delivery take the job."""
    _age(sm, sid, claimed=timedelta(hours=2))
    newer = service.acquire_marking_claim(sid)
    assert newer is not None
    return newer


def _claimed_at(sm: sessionmaker[Session], sid: uuid.UUID) -> object:
    with sm() as session:
        row = session.get(QuizSubmission, sid)
        assert row is not None
        return row.marking_claimed_at


def test_the_claim_token_is_the_stored_claim_and_holds_until_a_takeover(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    token = quiz_marking_service.acquire_marking_claim(submitted_submission_id)
    assert token is not None
    assert token == _claimed_at(pg_sessionmaker, submitted_submission_id)
    assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is None
    assert quiz_marking_service.holds_claim(submitted_submission_id, token) is True
    newer = _take_over(pg_sessionmaker, quiz_marking_service, submitted_submission_id)
    assert newer != token
    assert quiz_marking_service.holds_claim(submitted_submission_id, token) is False
    assert quiz_marking_service.holds_claim(submitted_submission_id, newer) is True  # type: ignore[arg-type]


def test_the_claim_holder_marks(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    token = quiz_marking_service.acquire_marking_claim(submitted_submission_id)
    assert token is not None
    result = quiz_marking_service.mark_submission(submitted_submission_id, claim=token)
    assert result.status == QuizSubmissionStatus.marked
    assert result.claim_lost is False
    with pg_sessionmaker() as session:
        row = session.get(QuizSubmission, submitted_submission_id)
        assert row is not None
        assert row.status == QuizSubmissionStatus.marked
        assert row.attempt_id == result.attempt_id


def test_a_superseded_run_writes_no_result(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    stale = quiz_marking_service.acquire_marking_claim(submitted_submission_id)
    assert stale is not None
    newer = _take_over(pg_sessionmaker, quiz_marking_service, submitted_submission_id)
    result = quiz_marking_service.mark_submission(submitted_submission_id, claim=stale)
    assert result.claim_lost is True
    with pg_sessionmaker() as session:
        row = session.get(QuizSubmission, submitted_submission_id)
        assert row is not None
        assert row.status == QuizSubmissionStatus.submitted
        assert row.attempt_id is None
        assert row.marking_error is None
        assert row.marking_claimed_at == newer
        assert session.scalars(sa.select(Attempt)).all() == []


def test_a_run_taken_over_mid_marking_makes_no_further_paid_call(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempt_repo: AttemptRepository,  # noqa: F811
    quiz_service: QuizService,  # noqa: F811
    class_service: ClassService,  # noqa: F811
    taking_service: QuizTakingService,  # noqa: F811
    tmp_path: Path,
) -> None:
    _teacher, class_id, assignment_id = _assigned_quiz(
        quiz_service, class_service, pg_sessionmaker, mark_scheme_points=["names the force"]
    )
    student = _enroll(pg_sessionmaker, class_id)
    sid = _submit_with_answer(taking_service, student, assignment_id, answer_text="gravity")
    client, mock_genai = _gemini_client_and_mock(tmp_path, [_mock_marker_response(3, 0.95)])
    service = QuizMarkingService(pg_sessionmaker, attempt_repo, client)
    stale = service.acquire_marking_claim(sid)
    assert stale is not None

    real_holds = service.holds_claim
    checks = 0

    def holds_then_lose(submission_id: object, claim: object) -> bool:
        nonlocal checks
        checks += 1
        if checks == 2:  # after the start check, before the first paid call
            _take_over(pg_sessionmaker, service, sid)
        return real_holds(submission_id, claim)  # type: ignore[arg-type]

    service.holds_claim = holds_then_lose  # type: ignore[method-assign]
    result = service.mark_submission(sid, claim=stale)
    assert result.claim_lost is True
    mock_genai.models.generate_content.assert_not_called()
    with pg_sessionmaker() as session:
        assert session.scalars(sa.select(Attempt)).all() == []


# ---------------------------------------------------------------------------
# Concurrent takers: the database, not the order of calls, lets exactly one win.
# ---------------------------------------------------------------------------

_TAKERS = 8


def _race(take: Callable[[], datetime | None]) -> list[datetime]:
    """Call ``take`` from several connections at once; the tokens that were handed out."""
    barrier = threading.Barrier(_TAKERS, timeout=30)

    def contend() -> datetime | None:
        barrier.wait()
        return take()

    with ThreadPoolExecutor(_TAKERS) as pool:
        futures = [pool.submit(contend) for _ in range(_TAKERS)]
        return [token for f in futures if (token := f.result(timeout=60)) is not None]


def test_one_of_many_concurrent_first_claims_wins(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    won = _race(lambda: quiz_marking_service.acquire_marking_claim(submitted_submission_id))
    assert won == [_claimed_at(pg_sessionmaker, submitted_submission_id)]


@pytest.mark.parametrize("restart", [False, True])
def test_one_of_many_concurrent_takeovers_wins(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
    restart: bool,
) -> None:
    stale = quiz_marking_service.acquire_marking_claim(submitted_submission_id)
    _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(hours=1))
    won = _race(
        lambda: quiz_marking_service.acquire_marking_claim(submitted_submission_id, restart=restart)
    )
    assert won == [_claimed_at(pg_sessionmaker, submitted_submission_id)]
    assert won != [stale]


def test_a_taker_blocked_on_an_uncommitted_takeover_gets_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    """The second taker's predicate is evaluated again on the row the first one committed."""
    assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is not None
    _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(hours=1))
    with ThreadPoolExecutor(1) as pool:
        with pg_sessionmaker.begin() as session:
            session.execute(
                sa.update(QuizSubmission)
                .where(QuizSubmission.id == submitted_submission_id)
                .values(marking_claimed_at=sa.func.now())
            )
            second = pool.submit(
                quiz_marking_service.acquire_marking_claim, submitted_submission_id
            )
            with pytest.raises(TimeoutError):
                second.result(timeout=1)  # waiting on the row lock
        assert second.result(timeout=30) is None


def test_a_takeover_and_the_old_runs_result_never_both_win(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    stale = quiz_marking_service.acquire_marking_claim(submitted_submission_id)
    assert stale is not None
    _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(hours=1))
    stale = _claimed_at(pg_sessionmaker, submitted_submission_id)  # type: ignore[assignment]
    barrier = threading.Barrier(2, timeout=30)

    def old_run() -> bool:
        barrier.wait()
        return not quiz_marking_service.mark_submission(
            submitted_submission_id, claim=stale
        ).claim_lost

    def newer() -> datetime | None:
        barrier.wait()
        return quiz_marking_service.acquire_marking_claim(submitted_submission_id)

    with ThreadPoolExecutor(2) as pool:
        wrote, token = pool.submit(old_run), pool.submit(newer)
        old_won, newer_won = wrote.result(timeout=60), token.result(timeout=60) is not None
    assert old_won != newer_won
    with pg_sessionmaker() as session:
        assert len(session.scalars(sa.select(Attempt)).all()) == int(old_won)


# ---------------------------------------------------------------------------
# Recovery is bounded (the mock-based versions are in test_quiz_marking_recovery.py).
# ---------------------------------------------------------------------------


def _set_error(sm: sessionmaker[Session], sid: uuid.UUID, error: str) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(QuizSubmission).where(QuizSubmission.id == sid).values(marking_error=error)
        )


def test_a_cleanly_failed_run_is_not_retried_automatically_but_a_person_can_restart_it(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is not None
    _set_error(pg_sessionmaker, submitted_submission_id, "cost ceiling")
    _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(hours=1))
    assert quiz_marking_service.stuck_submission_ids() == []
    assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is None
    token = quiz_marking_service.acquire_marking_claim(submitted_submission_id, restart=True)
    assert token is not None
    with pg_sessionmaker() as session:
        row = session.get(QuizSubmission, submitted_submission_id)
        assert row is not None and row.marking_error is None


@pytest.mark.parametrize("claimed", [True, False])
def test_a_job_past_the_window_is_ended_not_retried(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
    claimed: bool,
) -> None:
    """Unclaimed is the backlog from before the claim column."""
    past = RECOVERY_WINDOW + timedelta(minutes=1)
    if claimed:
        assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is not None
        _age(pg_sessionmaker, submitted_submission_id, claimed=timedelta(hours=1))
    _age(pg_sessionmaker, submitted_submission_id, submitted=past)
    assert quiz_marking_service.stuck_submission_ids() == []
    if claimed:
        assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is None
    assert quiz_marking_service.expire_abandoned() == 1
    assert quiz_marking_service.expire_abandoned() == 0
    with pg_sessionmaker() as session:
        row = session.get(QuizSubmission, submitted_submission_id)
        assert row is not None
        assert row.marking_error == MARKING_ABANDONED
        assert row.status == QuizSubmissionStatus.submitted
    # A task delivered after the job was ended (never claimed, error recorded) must not mark it.
    assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is None
    assert (
        quiz_marking_service.acquire_marking_claim(submitted_submission_id, restart=True)
        is not None
    )


def test_a_live_run_past_the_window_is_not_ended(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    quiz_marking_service: QuizMarkingService,
    submitted_submission_id: uuid.UUID,
) -> None:
    assert quiz_marking_service.acquire_marking_claim(submitted_submission_id) is not None
    _age(pg_sessionmaker, submitted_submission_id, submitted=timedelta(days=1))
    assert quiz_marking_service.expire_abandoned() == 0
