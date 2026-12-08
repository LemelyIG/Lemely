"""A re-opened cover read and the grading run share one paper row (PR #385 overlap check).

``cover_read_started_at`` (migration 0075) fences the retry's own writes: only the worker holding
the marker's value may store its read. The grading run keeps its own lease on the same row
(``claim_run``, ``run_started_at``, ``updated_at``, ``confirm_run``, ``finish``). Pins, on a real
database, that the two never step on each other:

* every write of the retry keeps the run's clock, so the retry neither revives a dead run nor
  makes a live one look dead, and the run's ``finish`` still lands after the retry;
* the run finishing, or another run claiming the paper, leaves the retry's marker alone;
* a failed cover read of the *run* (it fences nothing: it holds no marker) does not end a retry
  that is still inside its window, so the retry's good read is stored and not dropped;
* a retry that was superseded (its marker cleared or replaced) makes no paid model call.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa

from lemely.core.cover_match import MatchOutcome
from lemely.core.metered_actions import MeteredAction
from lemely.core.schemas import ExamMetadata
from lemely.db.models.enums import UploadStatus
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.runtime.config import Settings
from lemely.web.routers import teacher as teacher_router
from lemely.web.usage import MeteredJob
from tests.bulk_upload_fixtures import (
    FakeExtractor,
    pg_sessionmaker,  # noqa: F401
    read_covers_with,
    seed_batch,
    seed_marked,
)
from tests.cover_link_fixtures import World, repo_for, seed_world
from tests.marking_fixtures import seed_teacher_paper
from tests.storage_fakes import FakeStorageBackend
from tests.test_attempt_repo import _report

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.teacher_paper_repo import TeacherPaperRepository

WINDOW = timedelta(minutes=15)  # ``repo_for``'s stale window
NO_NAME = MatchOutcome("no_name", None, (), 0.0, 0.0)
EXAM = ExamMetadata(
    subject_code="0625",
    paper_number=3,
    paper_variant=1,
    session_month="May/June",
    session_year=2020,
)


def _failed_read_in_flight(
    sm: sessionmaker[Session], *, grading: bool
) -> tuple[World, uuid.UUID, TeacherPaperRepository]:
    """A batch paper whose first cover read failed; ``grading`` puts a run on it too."""
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = seed_batch(sm, w.t1)
    if grading:
        paper = seed_teacher_paper(sm, w.t1, batch_id=batch, link_state="read_failed")
        assert repo.claim_run(paper)
    else:
        paper = seed_marked(sm, w.t1, batch, link_state="read_failed")
    return w, paper, repo


def _raw(sm: sessionmaker[Session], paper: uuid.UUID) -> sa.Row[Any]:
    with sm() as session:
        row = session.execute(
            sa.select(
                TeacherPaper.status,
                TeacherPaper.run_started_at,
                TeacherPaper.updated_at,
                TeacherPaper.link_state,
                TeacherPaper.cover_read_started_at,
            ).where(TeacherPaper.id == paper)
        ).one()
    return row


def _run_retry(
    sm: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    repo: TeacherPaperRepository,
    paper: uuid.UUID,
    token: datetime,
    extractor: FakeExtractor,
) -> None:
    """What the pool thread does for a retry, against ``extractor`` and a fake store."""
    settings = Settings()
    storage = FakeStorageBackend()
    row = repo.get(paper)
    assert row is not None
    storage.upload(settings.storage.bucket, row.storage_path, b"%PDF-1.4", "application/pdf")
    read_covers_with(monkeypatch, extractor)
    teacher_router._run_cover_retry(
        paper,
        settings,
        repo,
        storage,
        None,  # type: ignore[arg-type]
        MeteredJob.unmetered(MeteredAction.MARK_PAPER),
        token,
    )


# -- the retry never touches the run's lease ---------------------------------------------------


def test_every_write_of_a_retry_keeps_the_grading_runs_lease(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w, paper, repo = _failed_read_in_flight(sm, grading=True)
    lease = _raw(sm, paper)
    assert lease.status is UploadStatus.processing
    token = repo.run_token(paper)
    assert token is not None

    retry = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=retry) is True
    repo.set_metadata(paper, EXAM, retry_token=retry)
    assert repo.record_match(paper, NO_NAME, retry_token=retry) == "no_name"
    after = _raw(sm, paper)

    assert (after.status, after.run_started_at, after.updated_at) == (
        lease.status,
        lease.run_started_at,
        lease.updated_at,
    )
    assert repo.confirm_run(paper, token) is True  # the run still owns its row
    repo.finish(paper, _report(), run_token=token)  # and its finish still lands
    done = _raw(sm, paper)
    assert (done.status, done.link_state, done.cover_read_started_at) == (
        UploadStatus.complete,
        "no_name",
        None,
    )


def test_a_failed_retry_keeps_the_grading_runs_lease_too(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w, paper, repo = _failed_read_in_flight(sm, grading=True)
    lease = _raw(sm, paper)
    token = repo.run_token(paper)
    assert token is not None

    retry = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=retry) is True
    repo.mark_read_failed(paper, retry_token=retry)

    after = _raw(sm, paper)
    assert (after.status, after.run_started_at, after.updated_at, after.link_state) == (
        lease.status,
        lease.run_started_at,
        lease.updated_at,
        "read_failed",
    )
    assert repo.confirm_run(paper, token) is True


def test_the_run_finishing_or_a_new_claim_leaves_a_pending_retry_alone(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w, paper, repo = _failed_read_in_flight(sm, grading=True)
    first = repo.run_token(paper)
    assert first is not None
    retry = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=retry) is True

    repo.finish(paper, _report(), run_token=first)  # the run ends while the retry is out
    finished = _raw(sm, paper)
    assert (finished.status, finished.link_state) == (UploadStatus.complete, None)
    assert finished.cover_read_started_at == retry

    assert repo.claim_run(paper)  # a regrade takes the paper
    second = repo.run_token(paper)
    assert second is not None and second != first
    claimed = _raw(sm, paper)
    assert claimed.cover_read_started_at == retry

    # The retry still owns its read and stores it, whatever the runs did.
    assert repo.record_match(paper, NO_NAME, retry_token=retry) == "no_name"
    final = _raw(sm, paper)
    assert (final.link_state, final.cover_read_started_at) == ("no_name", None)
    assert final.run_started_at == claimed.run_started_at
    assert repo.confirm_run(paper, second) is True


# -- a failed read of the run does not end a live retry ----------------------------------------


def test_a_failed_cover_read_of_the_run_does_not_end_a_retry_still_inside_its_window(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w, paper, repo = _failed_read_in_flight(sm, grading=False)
    retry = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=retry) is True

    repo.mark_read_failed(paper)  # the run's read failed: it holds no marker

    pending = _raw(sm, paper)
    assert (pending.link_state, pending.cover_read_started_at) == (None, retry)
    # The retry's good read is stored, not dropped as superseded.
    assert repo.record_match(paper, NO_NAME, retry_token=retry) == "no_name"
    assert _raw(sm, paper).link_state == "no_name"


def test_a_failed_cover_read_of_the_run_lands_once_the_retry_is_lost(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w, paper, repo = _failed_read_in_flight(sm, grading=False)
    lost = datetime.now(UTC) - WINDOW - timedelta(minutes=1)
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=lost) is True

    repo.mark_read_failed(paper)

    after = _raw(sm, paper)
    assert (after.link_state, after.cover_read_started_at) == ("read_failed", None)


def test_a_failed_cover_read_of_the_run_still_lands_when_no_retry_is_pending(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = seed_marked(sm, w.t1, seed_batch(sm, w.t1), link_state=None)

    repo.mark_read_failed(paper)

    assert _raw(sm, paper).link_state == "read_failed"


# -- a superseded retry makes no paid call -----------------------------------------------------


@pytest.mark.parametrize("superseded_by", ["a read the run stored", "the teacher", "a newer retry"])
def test_a_retry_that_was_superseded_makes_no_paid_model_call(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    superseded_by: str,
) -> None:
    sm = pg_sessionmaker
    w, paper, repo = _failed_read_in_flight(sm, grading=False)
    first = datetime.now(UTC) - WINDOW - timedelta(minutes=1)  # queued behind a busy pool
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=first) is True
    if superseded_by == "a read the run stored":
        assert repo.record_match(paper, NO_NAME) == "no_name"
    elif superseded_by == "the teacher":
        repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    else:
        assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=datetime.now(UTC)) is True
    before = _raw(sm, paper)
    extractor = FakeExtractor("Amira", metadata=None)

    _run_retry(sm, monkeypatch, repo, paper, first, extractor)

    assert extractor.reads == 0
    assert _raw(sm, paper) == before


def test_a_live_retry_reads_the_cover_once_and_stores_the_match(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w, paper, repo = _failed_read_in_flight(sm, grading=False)
    retry = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=retry) is True
    extractor = FakeExtractor(None, metadata=None)

    _run_retry(sm, monkeypatch, repo, paper, retry, extractor)

    assert extractor.reads == 1
    after = _raw(sm, paper)
    assert (after.link_state, after.cover_read_started_at) == ("no_name", None)
