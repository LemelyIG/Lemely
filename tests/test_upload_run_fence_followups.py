"""The three Minor findings of the #385 run-fence review, on real Postgres.

1. ``claim_run`` stamps the moment it is admitted, not the moment its transaction began, so a
   claim that waited on the row lock neither starts life stale nor judges an already stale run live.
2. A worker's progress reset is made only while its run token still owns the paper, so a worker
   woken after a newer claim cannot wipe the newer run's board.
3. A student's exam choice (``set_exam_choice``) and a mark-scheme attach (``run_while_idle``) on a
   lost run end that run for good, so a woken old run can never mark against the changed exam.

The fence itself is in ``tests/test_upload_run_fence.py``; the claim in
``tests/test_upload_repo_claim.py``.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from lemely.core.schemas import ExamMetadata
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models.enums import UploadStatus
from lemely.db.upload_repo import RunClaimLostError, StudentUploadRepository
from tests import test_student_correct as _student_correct
from tests.marking_fixtures import holding_upload_row, wait_for_lock_waiters
from tests.test_upload_repo_claim import STALE_AFTER, _age, _row, _upload, pg_sessionmaker

# Fixtures are re-exported by attribute so pytest finds them here (as in
# tests/test_usage_student_correct.py).
client = _student_correct.client
corpus_repo = _student_correct.corpus_repo
gemini_client = _student_correct.gemini_client
settings = _student_correct.settings
__all__ = ["pg_sessionmaker"]

if TYPE_CHECKING:
    from datetime import datetime

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

_EXAM = ExamMetadata(
    subject_code="0580",
    session_month="May/June",
    session_year=2024,
    paper_number=2,
    paper_variant=1,
)


def _claim_behind_lock(
    sm: sessionmaker[Session], upload_id: uuid.UUID, stale_after: timedelta, hold_s: float
) -> tuple[StudentUploadRepository, datetime | None]:
    """Claim while another transaction holds the row; it lets go ``hold_s`` seconds later."""
    repo = StudentUploadRepository(sm)
    out: list[datetime | None] = []
    release = threading.Event()

    def holder() -> None:
        with holding_upload_row(sm, upload_id):
            release.wait(10)

    h = threading.Thread(target=holder)
    h.start()
    time.sleep(0.2)
    c = threading.Thread(
        target=lambda: out.append(repo.claim_run(upload_id, stale_after=stale_after))
    )
    c.start()
    assert wait_for_lock_waiters(sm, 1)
    time.sleep(hold_s)
    release.set()
    h.join()
    c.join()
    return repo, out[0]


# -- 1. the claim reads the clock when it is admitted --------------------------------------------


def test_a_claim_that_waited_on_the_row_lock_is_stamped_when_it_was_admitted(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """Stamped with the transaction's start, a claim that waited ``W`` s is born ``W`` s stale."""
    sm = pg_sessionmaker
    upload_id = _upload(sm)
    window = timedelta(seconds=1)

    repo, token = _claim_behind_lock(sm, upload_id, window, hold_s=2.0)

    assert token is not None
    # The brand-new run is not claimable by the next request.
    assert repo.claim_run(upload_id, stale_after=window) is None


def test_a_run_that_went_stale_while_the_claim_waited_is_taken_over(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """Judged at the start of the wait, a run that is stale by admission is refused as live."""
    sm = pg_sessionmaker
    upload_id = _upload(sm, status=UploadStatus.processing)
    window = timedelta(seconds=1)
    _age(sm, upload_id, timedelta(seconds=0.5))

    _repo, token = _claim_behind_lock(sm, upload_id, window, hold_s=2.0)

    assert token is not None


# -- 2. a worker's progress reset is fenced by the run token -------------------------------------


def test_a_late_reset_of_a_superseded_run_leaves_the_newer_runs_board(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    sm = pg_sessionmaker
    repo, progress = StudentUploadRepository(sm), MarkingProgressRepository(sm)
    upload_id = _upload(sm)
    old = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert old is not None
    _age(sm, upload_id, STALE_AFTER + timedelta(minutes=1))
    new = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert new is not None and new != old
    new_attempt = repo.begin_progress_attempt(upload_id, new, owner_kind="student")
    assert new_attempt is not None
    progress.set_stage(upload_id, "scheme", attempt=new_attempt)

    assert repo.begin_progress_attempt(upload_id, old, owner_kind="student") is None

    snap = progress.get(upload_id)
    assert snap is not None
    assert (snap.attempt, snap.stage) == (new_attempt, "scheme")


def test_the_owning_run_begins_a_fresh_attempt_each_time(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    sm = pg_sessionmaker
    repo, progress = StudentUploadRepository(sm), MarkingProgressRepository(sm)
    upload_id = _upload(sm)
    token = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert token is not None

    first = repo.begin_progress_attempt(upload_id, token, owner_kind="student")
    progress.set_stage(upload_id, "scheme", attempt=first)
    second = repo.begin_progress_attempt(upload_id, token, owner_kind="student")

    assert (first, second) == (1, 2)
    snap = progress.get(upload_id)
    assert snap is not None
    assert (snap.attempt, snap.stage) == (2, None)


def test_a_run_claimed_over_before_its_worker_starts_leaves_the_newer_board(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route's worker resets the board only while its claim stands (finding 2, end to end)."""
    api, _, upload_repo = client
    paper_id = uuid.UUID(_student_correct._upload_scan(api))
    progress = MarkingProgressRepository(pg_sessionmaker)
    board = progress.reset(paper_id, owner_kind="student")
    progress.set_stage(paper_id, "scheme", attempt=board)
    real_claim = upload_repo.claim_run

    def claimed_then_taken_over(upload_id: uuid.UUID, **kw: Any) -> datetime | None:
        token = real_claim(upload_id, **kw)
        # The claim goes quiet for the whole window, and a newer run takes the paper over.
        _age(pg_sessionmaker, upload_id, STALE_AFTER + timedelta(minutes=1))
        assert real_claim(upload_id, **kw) is not None
        return token

    monkeypatch.setattr(upload_repo, "claim_run", claimed_then_taken_over)

    api.post("/api/student/correct", json={"paperId": str(paper_id)})

    snap = progress.get(paper_id)
    assert snap is not None
    assert (snap.attempt, snap.stage) == (board, "scheme")


# -- 3. an exam choice ends the lost run it found ------------------------------------------------


def _lost_run(sm: sessionmaker[Session]) -> tuple[StudentUploadRepository, uuid.UUID, datetime]:
    """An upload whose run claimed it and then went quiet for longer than the window."""
    repo = StudentUploadRepository(sm)
    upload_id = _upload(sm)
    token = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert token is not None
    _age(sm, upload_id, STALE_AFTER + timedelta(minutes=1))
    return repo, upload_id, token


def test_a_lost_run_woken_after_the_exam_choice_cannot_mark_against_the_old_exam(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The race of the review: the old run sleeps past the window, the choice lands, it wakes."""
    sm = pg_sessionmaker
    repo, upload_id, token = _lost_run(sm)

    assert repo.set_exam_choice(upload_id, _EXAM, stale_after=STALE_AFTER)

    assert not repo.confirm_run(upload_id, token), "the lost run still owns the paper"
    with pytest.raises(RunClaimLostError):
        repo.require_run(upload_id, token)
    # The run is over, and the paper is free for the one that reads the chosen exam.
    row = _row(sm, upload_id)
    assert (row.status, row.run_started_at) == (UploadStatus.failed, None)
    assert repo.get_metadata(upload_id) == _EXAM
    fresh = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert fresh is not None and fresh != token


def test_a_lost_run_woken_after_a_scheme_attach_cannot_mark_against_the_old_scheme(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    sm = pg_sessionmaker
    repo, upload_id, token = _lost_run(sm)
    ran: list[bool] = []

    assert repo.run_while_idle(upload_id, stale_after=STALE_AFTER, action=lambda: ran.append(True))

    assert ran == [True]
    assert not repo.confirm_run(upload_id, token), "the lost run still owns the paper"
    row = _row(sm, upload_id)
    assert (row.status, row.run_started_at) == (UploadStatus.failed, None)


def test_a_claim_waits_for_a_scheme_attach_that_ended_a_lost_run(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The attach still holds the row, so a claim cannot slip in between the end and the write."""
    sm = pg_sessionmaker
    repo, upload_id, token = _lost_run(sm)
    attached = threading.Event()
    release = threading.Event()
    claimed: list[datetime | None] = []

    def action() -> None:
        attached.set()
        release.wait(10)

    attach = threading.Thread(
        target=lambda: repo.run_while_idle(upload_id, stale_after=STALE_AFTER, action=action)
    )
    attach.start()
    assert attached.wait(10)
    claim = threading.Thread(
        target=lambda: claimed.append(repo.claim_run(upload_id, stale_after=STALE_AFTER))
    )
    claim.start()
    assert wait_for_lock_waiters(sm, 1)
    assert claimed == []
    release.set()
    attach.join()
    claim.join()

    assert claimed and claimed[0] is not None and claimed[0] != token


@pytest.mark.parametrize("status", [UploadStatus.pending, UploadStatus.failed])
def test_an_exam_choice_leaves_a_paper_that_has_no_live_claim_as_it_was(
    pg_sessionmaker: sessionmaker[Session], status: UploadStatus
) -> None:
    sm = pg_sessionmaker
    repo = StudentUploadRepository(sm)
    upload_id = _upload(sm, status=status)
    before = _row(sm, upload_id)

    assert repo.set_exam_choice(upload_id, _EXAM, stale_after=STALE_AFTER)

    after = _row(sm, upload_id)
    assert (after.status, after.run_started_at, after.updated_at) == (
        status,
        before.run_started_at,
        before.updated_at,
    )


def test_a_live_run_keeps_its_claim_when_a_choice_is_refused(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    sm = pg_sessionmaker
    repo = StudentUploadRepository(sm)
    upload_id = _upload(sm)
    token = repo.claim_run(upload_id, stale_after=STALE_AFTER)
    assert token is not None

    assert not repo.set_exam_choice(upload_id, _EXAM, stale_after=STALE_AFTER)
    assert not repo.run_while_idle(upload_id, stale_after=STALE_AFTER, action=lambda: None)

    assert repo.confirm_run(upload_id, token)
    assert _row(sm, upload_id).status is UploadStatus.processing
