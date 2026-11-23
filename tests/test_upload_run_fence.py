"""Only the run that owns a paper's progress attempt may write its lifecycle or result.

Two runs can overlap on one upload (a dropped browser leaves the first marking on its
worker thread while a retry starts). ``MarkingProgressRepository.reset`` raises the
attempt and is the single atomic "this run is now the current one" step; the upload's
status and the persisted attempt are written under a ``FOR UPDATE`` lock on that same
row, so a superseded run's write is refused rather than overwriting the current run's.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    GradePrediction,
    WeaknessReport,
)
from lemely.db.attempt_repo import AttemptRepository, RunSupersededError
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.upload_repo import StudentUploadRepository
from tests.marking_fixtures import pg_sessionmaker, seed_upload, seed_user  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker


def _report() -> AccuracyReport:
    return AccuracyReport(
        correction=CorrectionResult(
            metadata=ExamMetadata(
                subject_code="0580",
                session_month="May/June",
                session_year=2024,
                paper_number=2,
                paper_variant=1,
            ),
            questions=[
                CorrectedQuestion(
                    question_id="1",
                    awarded_marks=1,
                    maximum_marks=1,
                    confidence=ConfidenceBand.HIGH,
                    confidence_score=0.99,
                    needs_teacher_review=False,
                    marker_source="deterministic",
                )
            ],
        ),
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=GradePrediction(
            awarded_marks=1,
            maximum_marks=1,
            percentage=100.0,
            grade="A",
            confidence=ConfidenceBand.HIGH,
        ),
    )


def _status(sm: sessionmaker[Session], upload_id: uuid.UUID) -> UploadStatus:
    with sm() as session:
        row = session.get(Upload, upload_id)
        assert row is not None
        return row.status


def _attempt_count(sm: sessionmaker[Session]) -> int:
    with sm() as session:
        return len(session.scalars(select(Attempt)).all())


def _wait_for_row_lock_wait(sm: sessionmaker[Session], timeout: float = 10.0) -> bool:
    """Poll ``pg_stat_activity`` until a ``SELECT ... FOR UPDATE`` waits on a row lock."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with sm() as probe:
            waiting = probe.execute(
                sa.text(
                    "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() "
                    "AND pid <> pg_backend_pid() AND wait_event_type = 'Lock' "
                    "AND query ILIKE '%for update%'"
                )
            ).first()
        if waiting is not None:
            return True
        time.sleep(0.02)
    return False


def _write_while_another_run_supersedes(
    sm: sessionmaker[Session], paper_id: uuid.UUID, write: Callable[[], Any]
) -> dict[str, Any]:
    """Run ``write`` on its own connection while a second transaction is mid-supersede.

    The second transaction raises the attempt (what ``reset`` does) and has not committed.
    A write that only *checked* the attempt first would sail through on the old value; a
    write that locks the row must wait here and then see the new attempt.
    """
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["value"] = write()
        except BaseException as exc:  # handed back to the test thread
            outcome["error"] = exc

    writer = threading.Thread(target=target, daemon=True)
    with sm.begin() as superseding:
        superseding.execute(
            sa.update(MarkingProgress)
            .where(MarkingProgress.paper_id == paper_id)
            .values(attempt=MarkingProgress.attempt + 1)
        )
        writer.start()
        assert _wait_for_row_lock_wait(sm), "the write never waited on the progress row"
    writer.join(15)
    assert not writer.is_alive(), "the write never finished after the supersede committed"
    return outcome


def test_a_status_write_from_a_superseded_run_changes_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    owner = seed_user(pg_sessionmaker)
    pid = seed_upload(pg_sessionmaker, owner)
    progress = MarkingProgressRepository(pg_sessionmaker)
    uploads = StudentUploadRepository(pg_sessionmaker)
    first = progress.reset(pid, owner_kind="student")
    assert uploads.set_status(pid, UploadStatus.processing, run_attempt=first) is True
    second = progress.reset(pid, owner_kind="student")
    assert second == first + 1

    assert uploads.set_status(pid, UploadStatus.complete, run_attempt=first) is False
    assert uploads.set_status(pid, UploadStatus.failed, run_attempt=first) is False
    assert _status(pg_sessionmaker, pid) == UploadStatus.processing

    assert uploads.set_status(pid, UploadStatus.complete, run_attempt=second) is True
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete
    # A caller with no attempt of its own (its reset failed) is not fenced.
    assert uploads.set_status(pid, UploadStatus.failed) is True
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed


def test_a_status_write_with_no_progress_row_is_refused(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    owner = seed_user(pg_sessionmaker)
    pid = seed_upload(pg_sessionmaker, owner, status=UploadStatus.processing)
    uploads = StudentUploadRepository(pg_sessionmaker)
    assert uploads.set_status(pid, UploadStatus.complete, run_attempt=1) is False
    assert _status(pg_sessionmaker, pid) == UploadStatus.processing


def test_a_status_write_waits_for_a_concurrent_supersede_and_then_loses(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    owner = seed_user(pg_sessionmaker)
    pid = seed_upload(pg_sessionmaker, owner, status=UploadStatus.processing)
    progress = MarkingProgressRepository(pg_sessionmaker)
    uploads = StudentUploadRepository(pg_sessionmaker)
    first = progress.reset(pid, owner_kind="student")

    outcome = _write_while_another_run_supersedes(
        pg_sessionmaker,
        pid,
        lambda: uploads.set_status(pid, UploadStatus.complete, run_attempt=first),
    )

    assert outcome == {"value": False}
    assert _status(pg_sessionmaker, pid) == UploadStatus.processing


def test_persist_correction_refuses_a_superseded_run_and_writes_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    owner = seed_user(pg_sessionmaker)
    pid = seed_upload(pg_sessionmaker, owner, status=UploadStatus.processing)
    progress = MarkingProgressRepository(pg_sessionmaker)
    attempts = AttemptRepository(pg_sessionmaker)
    first = progress.reset(pid, owner_kind="student")
    second = progress.reset(pid, owner_kind="student")

    with pytest.raises(RunSupersededError):
        attempts.persist_correction(
            user_id=str(owner), report=_report(), upload_id=pid, run_attempt=first
        )
    assert _attempt_count(pg_sessionmaker) == 0

    attempts.persist_correction(
        user_id=str(owner), report=_report(), upload_id=pid, run_attempt=second
    )
    assert _attempt_count(pg_sessionmaker) == 1


def test_persist_correction_waits_for_a_concurrent_supersede_and_then_refuses(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    owner = seed_user(pg_sessionmaker)
    pid = seed_upload(pg_sessionmaker, owner, status=UploadStatus.processing)
    progress = MarkingProgressRepository(pg_sessionmaker)
    attempts = AttemptRepository(pg_sessionmaker)
    first = progress.reset(pid, owner_kind="student")

    outcome = _write_while_another_run_supersedes(
        pg_sessionmaker,
        pid,
        lambda: attempts.persist_correction(
            user_id=str(owner), report=_report(), upload_id=pid, run_attempt=first
        ),
    )

    assert isinstance(outcome.get("error"), RunSupersededError)
    assert _attempt_count(pg_sessionmaker) == 0


def test_persist_correction_without_a_run_attempt_is_unfenced(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    owner = seed_user(pg_sessionmaker)
    pid = seed_upload(pg_sessionmaker, owner, status=UploadStatus.processing)
    AttemptRepository(pg_sessionmaker).persist_correction(
        user_id=str(owner), report=_report(), upload_id=pid
    )
    assert _attempt_count(pg_sessionmaker) == 1
