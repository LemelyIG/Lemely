"""Only the run that owns a paper's progress attempt may write its lifecycle or result.

An upload has one live run: ``StudentUploadRepository.claim_run`` admits a run only when
no live run holds the paper, and raises the progress attempt in the same transaction.
Two runs still overlap when the first is judged lost while its worker is in fact still
marking and a retry takes over. The upload's status, its detected exam and the persisted
attempt are written under a ``FOR UPDATE`` lock on the progress row, so a superseded
run's write is refused rather than overwriting the current run's.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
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
from lemely.db.attempt_repo import AttemptRepository, RunSupersededError, UploadDeletedError
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.upload_repo import StudentUploadRepository
from tests.marking_fixtures import (  # noqa: F401
    holding_upload_row,
    pg_sessionmaker,
    refuse_progress_writes,
    seed_upload,
    seed_user,
    wait_for_lock_waiters,
)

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
    # A caller outside a marking run (no attempt of its own) is not fenced.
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


# ---------------------------------------------------------------------------
# One live run per upload: the claim (fix round 4)
# ---------------------------------------------------------------------------

STALE = timedelta(minutes=20)

DETECTED = ExamMetadata(
    subject_code="0580",
    session_month="May/June",
    session_year=2024,
    paper_number=2,
    paper_variant=1,
)


def _clock(sm: sessionmaker[Session], upload_id: uuid.UUID) -> datetime:
    with sm() as session:
        return session.execute(select(Upload.updated_at).where(Upload.id == upload_id)).scalar_one()


def _progress_attempt(sm: sessionmaker[Session], upload_id: uuid.UUID) -> int | None:
    with sm() as session:
        return session.execute(
            select(MarkingProgress.attempt).where(MarkingProgress.paper_id == upload_id)
        ).scalar_one_or_none()


def _lost_run(sm: sessionmaker[Session]) -> tuple[uuid.UUID, int]:
    """An upload whose run went quiet past the window: ``processing``, an old clock, attempt 1."""
    pid = seed_upload(sm, seed_user(sm), status=UploadStatus.processing)
    attempt = MarkingProgressRepository(sm).reset(pid, owner_kind="student")
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == pid)
            .values(updated_at=datetime.now(UTC) - STALE - timedelta(minutes=1))
        )
    return pid, attempt


@pytest.mark.parametrize("held_by", ["nobody", "a lost run"])
def test_two_concurrent_claims_admit_exactly_one_run(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    held_by: str,
) -> None:
    """Both claims are queued on the paper, then let go at once: one wins, one is refused."""
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm)) if held_by == "nobody" else _lost_run(sm)[0]
    uploads = StudentUploadRepository(sm)
    results: list[int | None] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def claim() -> None:
        try:
            got = uploads.claim_run(pid, stale_after=STALE)
        except BaseException as exc:  # handed back to the test thread
            errors.append(exc)
            return
        with lock:
            results.append(got)

    claims = [threading.Thread(target=claim, daemon=True) for _ in range(2)]
    with holding_upload_row(sm, pid):
        for thread in claims:
            thread.start()
        assert wait_for_lock_waiters(sm, 2), "the two claims never queued on the paper"
    for thread in claims:
        thread.join(15)
    assert not any(thread.is_alive() for thread in claims)

    assert errors == []
    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    assert results.count(None) == 1
    assert _progress_attempt(sm, pid) == winners[0]
    assert _status(sm, pid) == UploadStatus.processing


def test_a_claim_is_refused_while_a_live_run_holds_the_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    uploads = StudentUploadRepository(sm)
    first = uploads.claim_run(pid, stale_after=STALE)
    assert first == 1
    clock = _clock(sm, pid)

    assert uploads.claim_run(pid, stale_after=STALE) is None
    # A refused claim moves nothing: not the attempt, not the run clock.
    assert _progress_attempt(sm, pid) == first
    assert _clock(sm, pid) == clock
    assert _status(sm, pid) == UploadStatus.processing


def test_a_failed_run_can_be_claimed_again_at_once(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    uploads = StudentUploadRepository(sm)
    first = uploads.claim_run(pid, stale_after=STALE)
    assert first is not None
    assert uploads.set_status(pid, UploadStatus.failed, run_attempt=first) is True

    assert uploads.claim_run(pid, stale_after=STALE) == first + 1
    assert _status(sm, pid) == UploadStatus.processing


def test_a_claim_takes_over_a_lost_run_and_fences_it_off(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid, lost = _lost_run(sm)
    before = _clock(sm, pid)
    uploads = StudentUploadRepository(sm)

    taken = uploads.claim_run(pid, stale_after=STALE)

    assert taken == lost + 1
    assert _clock(sm, pid) > before  # the new run is live from its own start
    assert uploads.claim_run(pid, stale_after=STALE) is None
    # The lost run, if its worker is in fact still going, can no longer write anything.
    assert uploads.set_status(pid, UploadStatus.failed, run_attempt=lost) is False
    assert uploads.set_metadata_if_unset(pid, DETECTED, run_attempt=lost) is False
    assert _status(sm, pid) == UploadStatus.processing
    assert uploads.get_metadata(pid) is None


def test_a_claim_on_a_deleted_upload_raises_and_writes_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == pid).values(deleted_at=datetime.now(UTC))
        )

    with pytest.raises(UploadDeletedError):
        StudentUploadRepository(sm).claim_run(pid, stale_after=STALE)
    with pytest.raises(UploadDeletedError):
        StudentUploadRepository(sm).claim_run(uuid.uuid4(), stale_after=STALE)

    assert _progress_attempt(sm, pid) is None
    with sm() as session:
        status = session.execute(
            select(Upload.status).where(Upload.id == pid),
            execution_options={"include_deleted": True},
        ).scalar_one()
    assert status == UploadStatus.pending


def test_a_claim_that_fails_leaves_the_upload_and_its_progress_as_they_were(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """Admission and the attempt raise commit together: a fault in the raise undoes both."""
    sm = pg_sessionmaker
    pid, lost = _lost_run(sm)
    before = _clock(sm, pid)
    refuse_progress_writes(sm)

    with pytest.raises(sa.exc.DBAPIError):
        StudentUploadRepository(sm).claim_run(pid, stale_after=STALE)

    assert _progress_attempt(sm, pid) == lost
    assert _clock(sm, pid) == before
    assert _status(sm, pid) == UploadStatus.processing


def test_a_detected_exam_is_stored_only_for_the_current_run_and_only_once(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    uploads = StudentUploadRepository(sm)
    first = uploads.claim_run(pid, stale_after=STALE)
    assert first is not None
    second = MarkingProgressRepository(sm).reset(pid, owner_kind="student")

    # Superseded: the late detection of the older run is dropped.
    assert uploads.set_metadata_if_unset(pid, DETECTED, run_attempt=first) is False
    assert uploads.get_metadata(pid) is None

    assert uploads.set_metadata_if_unset(pid, DETECTED, run_attempt=second) is True
    assert uploads.get_metadata(pid) == DETECTED

    # Already set (a student's choice or an earlier detection): never overwritten.
    other = DETECTED.model_copy(update={"paper_variant": 3})
    assert uploads.set_metadata_if_unset(pid, other, run_attempt=second) is False
    assert uploads.get_metadata(pid) == DETECTED


def test_a_detected_exam_waits_for_a_concurrent_supersede_and_then_is_dropped(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    uploads = StudentUploadRepository(sm)
    first = uploads.claim_run(pid, stale_after=STALE)
    assert first is not None

    outcome = _write_while_another_run_supersedes(
        sm, pid, lambda: uploads.set_metadata_if_unset(pid, DETECTED, run_attempt=first)
    )

    assert outcome == {"value": False}
    assert uploads.get_metadata(pid) is None
