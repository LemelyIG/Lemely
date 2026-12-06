"""PR #385 review round: repository and service fixes (cover link, release, lease, crops).

Real Postgres (throwaway database). Each test names the review thread it pins.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from lemely.core.cover_match import MatchOutcome, RosterCandidate, claimed_student, decide
from lemely.db import teacher_paper_repo, upload_batch_repo
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.orgs import SchoolClass
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.released_attempt import ReleasedAttemptRetryError
from lemely.db.teacher_paper_repo import ResultsLinkError
from lemely.db.upload_repo import StudentUploadRepository
from lemely.web.services.cover_link import read_and_match
from tests.cover_link_fixtures import repo_for, seed_world
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
    seed_user,
    wait_for_lock_waiters,
)
from tests.test_teacher_cover_job import EXAM, FakeExtractor
from tests.test_teacher_paper_link import _attempt, _class
from tests.test_teacher_paper_repo import _report

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _batch(sm: sessionmaker[Session], owner: uuid.UUID) -> uuid.UUID:
    bid = uuid.uuid4()
    with sm.begin() as session:
        session.add(TeacherUploadBatch(id=bid, uploaded_by=owner))
    return bid


def _auto(student: uuid.UUID, score: float = 0.95) -> MatchOutcome:
    return MatchOutcome("auto", student, ((student, score),), score, 0.5)


# -- cover_link.py: duplicate auto-matches resolve in one transaction (thread 131) ------------


def test_a_failed_sibling_write_cannot_leave_two_papers_linked_to_one_student(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The new paper's weak save and the holder's demotion commit together or not at all."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    first = seed_teacher_paper(sm, w.t1, batch_id=batch)
    second = seed_teacher_paper(sm, w.t1, batch_id=batch)
    repo = repo_for(sm)
    assert repo.record_match(first, _auto(w.amira, 0.97)) == "auto"

    real = repo.record_match

    def record_match(paper_id: uuid.UUID, outcome: MatchOutcome) -> str | None:
        if paper_id == first:  # a separate write to the earlier paper fails
            raise RuntimeError("the earlier paper's write failed")
        return real(paper_id, outcome)

    repo.record_match = record_match  # type: ignore[method-assign]
    read_and_match(
        second,
        Path("scan.pdf"),
        repo=repo,
        extractor=FakeExtractor("Amira Hassan"),  # type: ignore[arg-type]
        known=EXAM,
    )

    rows = {p: repo.get(p) for p in (first, second)}
    assert all(r is not None for r in rows.values())
    states = {p: (r.link_state, r.student_id) for p, r in rows.items() if r is not None}
    assert states[first] == ("weak", None)
    assert states[second] == ("weak", None)


# -- cover_link.py: the detected exam survives a failed metadata write (review body 84-85) ----


def test_a_failed_exam_write_still_marks_against_the_exam_the_cover_showed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = seed_teacher_paper(sm, w.t1, batch_id=_batch(sm, w.t1))
    repo = repo_for(sm)

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("metadata write failed")

    repo.set_metadata = boom  # type: ignore[method-assign]
    got = read_and_match(
        paper,
        Path("scan.pdf"),
        repo=repo,
        extractor=FakeExtractor("Amira Hassan", metadata=EXAM),  # type: ignore[arg-type]
        known=None,
    )
    assert got == EXAM


# -- cover_match.py: letters normalisation dropped must not decide a link (review body 67) ----


def test_names_that_differ_only_in_letters_normalisation_dropped_are_not_auto_linked() -> None:
    wang_alex = uuid.uuid4()
    outcome = decide("王 Alex", [RosterCandidate(wang_alex, "李 Alex")])
    assert outcome.state != "auto"
    assert outcome.student_id is None


def test_a_complete_exact_match_still_auto_links() -> None:
    sid = uuid.uuid4()
    outcome = decide("José García", [RosterCandidate(sid, "Jose Garcia")])
    assert (outcome.state, outcome.student_id) == ("auto", sid)


def test_a_name_that_lost_letters_never_claims_a_student() -> None:
    sid = uuid.uuid4()
    outcome = decide("王 Alex", [RosterCandidate(sid, "李 Alex")])
    assert outcome.state == "weak"
    assert claimed_student(outcome.state, outcome.candidates) is None


# -- teacher_paper_repo.py: cover-only writes keep the grading lease (thread 962) -------------


def _dead_run(
    sm: sessionmaker[Session], owner: uuid.UUID, batch: uuid.UUID, **fields: Any
) -> tuple[uuid.UUID, datetime]:
    """A paper whose grading run died: ``processing`` with a clock past the stale window."""
    old = datetime.now(UTC) - timedelta(hours=1)
    paper = seed_teacher_paper(
        sm,
        owner,
        batch_id=batch,
        status="processing",
        run_started_at=old,
        created_at=old,
        updated_at=old,
        **fields,
    )
    return paper, old


def _clock(sm: sessionmaker[Session], paper: uuid.UUID) -> datetime:
    with sm() as session:
        return session.execute(
            sa.select(TeacherPaper.updated_at).where(TeacherPaper.id == paper)
        ).scalar_one()


def test_retrying_a_cover_read_does_not_refresh_a_dead_runs_lease(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, old = _dead_run(sm, w.t1, _batch(sm, w.t1), link_state="read_failed")
    repo = repo_for(sm)
    assert repo.reset_cover_read(paper, actor_id=w.t1) is True
    assert _clock(sm, paper) == old
    assert repo.claim_run(paper) is True  # the regrade the teacher asks for next is admitted


def test_a_failed_cover_read_does_not_refresh_a_dead_runs_lease(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, old = _dead_run(sm, w.t1, _batch(sm, w.t1))
    repo_for(sm).mark_read_failed(paper)
    assert _clock(sm, paper) == old


def test_a_cover_match_does_not_refresh_a_dead_runs_lease(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    paper, old = _dead_run(sm, w.t1, batch)
    other = seed_teacher_paper(sm, w.t1, batch_id=batch)
    repo = repo_for(sm)
    assert repo.record_match(paper, _auto(w.amira)) == "auto"
    assert _clock(sm, paper) == old
    # The demotion of a holder is a cover write too.
    assert repo.record_match(other, _auto(w.amira)) == "weak"
    assert _clock(sm, paper) == old


def test_a_manual_link_change_does_not_refresh_a_dead_runs_lease(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, old = _dead_run(sm, w.t1, _batch(sm, w.t1))
    repo = repo_for(sm)
    repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    assert _clock(sm, paper) == old
    repo.set_student(paper, actor_id=w.t1, student_id=None)
    assert _clock(sm, paper) == old


def test_caching_the_exam_a_cover_read_found_does_not_refresh_a_dead_runs_lease(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, old = _dead_run(sm, w.t1, _batch(sm, w.t1))
    repo_for(sm).set_metadata(paper, EXAM)
    assert _clock(sm, paper) == old


# -- upload_batch_repo.py: readiness is checked under the lock that closes the batch (121) ----


def test_a_first_release_with_nothing_ready_closes_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    batches = upload_batch_repo.UploadBatchRepository(sm)
    with pytest.raises(upload_batch_repo.NothingToReleaseError):
        batches.release(batch, actor_id=w.t1, ready=lambda: False)
    with sm() as session:
        assert session.get(TeacherUploadBatch, batch).released_at is None  # type: ignore[union-attr]
    # An empty answer never blocks the repeat call of a released batch.
    released = batches.release(batch, actor_id=w.t1, ready=lambda: True)
    assert released.released_at is not None
    again = batches.release(batch, actor_id=w.t1, ready=lambda: False)
    assert again.released_at == released.released_at


def test_release_checks_readiness_while_it_holds_the_batch_lock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A second tab declining a link waits for the release instead of slipping in before it."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    paper = seed_teacher_paper(sm, w.t1, batch_id=batch)
    repo = repo_for(sm)
    declined = threading.Event()

    def other_tab() -> None:
        repo.set_student(paper, actor_id=w.t1, student_id=None)
        declined.set()

    worker = threading.Thread(target=other_tab, daemon=True)
    seen: dict[str, bool] = {}

    def ready() -> bool:
        worker.start()
        seen["blocked"] = not declined.wait(0.7)
        return True

    upload_batch_repo.UploadBatchRepository(sm).release(batch, actor_id=w.t1, ready=ready)
    worker.join(15)
    assert seen["blocked"] is True
    assert declined.is_set()


# -- upload_repo.py: the run lease is measured after the admission lock wait (review body 409) ----

_LEASE = timedelta(seconds=1)


def _claim_after_waiting_for_the_progress_lock(
    sm: sessionmaker[Session], upload: uuid.UUID
) -> tuple[int | None, datetime]:
    """Run ``claim_run`` while another transaction holds the progress row for longer than the lease.

    Returns the claim's answer and the wall-clock moment the lock was released.
    """
    repo = StudentUploadRepository(sm)
    answer: dict[str, int | None] = {}
    worker = threading.Thread(
        target=lambda: answer.update(attempt=repo.claim_run(upload, stale_after=_LEASE)),
        daemon=True,
    )
    with sm.begin() as holder:
        holder.execute(
            sa.select(MarkingProgress.paper_id)
            .where(MarkingProgress.paper_id == upload)
            .with_for_update()
        )
        worker.start()
        assert wait_for_lock_waiters(sm, 1)
        time.sleep(_LEASE.total_seconds() + 0.6)
        released = datetime.now(UTC)
    worker.join(15)
    assert not worker.is_alive()
    return answer["attempt"], released


def _upload_clock(sm: sessionmaker[Session], upload: uuid.UUID) -> datetime:
    with sm() as session:
        return session.execute(sa.select(Upload.updated_at).where(Upload.id == upload)).scalar_one()


def _upload_with_a_progress_row(sm: sessionmaker[Session]) -> uuid.UUID:
    """An idle upload whose progress row exists, so admission has a row to wait on."""
    upload = seed_upload(sm, seed_user(sm))
    repo = StudentUploadRepository(sm)
    assert repo.claim_run(upload, stale_after=timedelta(minutes=20)) == 1
    repo.set_status(upload, UploadStatus.failed)
    return upload


def test_a_claim_that_waited_for_the_progress_lock_stamps_the_time_it_was_admitted(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """``now()`` is the transaction start, so a long wait left a lease already past its window."""
    sm = pg_sessionmaker
    upload = _upload_with_a_progress_row(sm)
    attempt, released = _claim_after_waiting_for_the_progress_lock(sm, upload)
    assert attempt == 2
    assert _upload_clock(sm, upload) >= released - timedelta(milliseconds=50)


def test_a_run_that_went_stale_during_the_progress_lock_wait_can_be_taken_over(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    upload = _upload_with_a_progress_row(sm)
    with sm.begin() as session:  # a live run, 0.4 s into a 1 s lease when the claim begins
        session.execute(
            sa.update(Upload)
            .where(Upload.id == upload)
            .values(
                status=UploadStatus.processing, updated_at=sa.func.now() - timedelta(seconds=0.4)
            )
        )
    attempt, _released = _claim_after_waiting_for_the_progress_lock(sm, upload)
    assert attempt == 2


# -- teacher_paper_repo.py: the finish fallback leaves a non-batch results link alone (746) ----


def test_the_finish_fallback_keeps_the_student_link_of_a_paper_outside_a_batch(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    teacher, student = seed_user(sm, Role.teacher), seed_user(sm, Role.student)
    attempt = _attempt(sm, student)
    paper = seed_teacher_paper(sm, teacher, student_id=student, result_attempt_id=attempt)
    repo = repo_for(sm)
    assert repo.claim_run(paper) is True

    def abort(*_args: object, **_kwargs: object) -> bool:
        raise ReleasedAttemptRetryError("the copy aborted")

    monkeypatch.setattr(teacher_paper_repo, "sync_keeping_the_marking", abort)
    repo.finish(paper, _report(), run_token=repo.run_token(paper))

    row = repo.get(paper)
    assert row is not None
    assert row.status is UploadStatus.complete
    assert (row.student_id, row.result_attempt_id) == (student, attempt)


# -- teacher_paper_repo.py: a class link is checked and written in one transaction (762) ------


def _link_in_thread(
    sm: sessionmaker[Session], paper: uuid.UUID, klass: uuid.UUID
) -> tuple[threading.Thread, dict[str, BaseException | None]]:
    outcome: dict[str, BaseException | None] = {"error": None}

    def run() -> None:
        try:
            repo_for(sm).link_class_exam(paper, class_id=klass, exam_key="0580:2024:m")
        except BaseException as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    return worker, outcome


def test_a_class_reassigned_while_it_is_being_linked_is_refused(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, other = seed_user(sm, Role.teacher), seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, teacher)
    klass = _class(sm, teacher)
    with sm.begin() as holder:
        holder.execute(
            sa.update(SchoolClass).where(SchoolClass.id == klass).values(teacher_id=other)
        )
        worker, outcome = _link_in_thread(sm, paper, klass)
        wait_for_lock_waiters(sm, 1, timeout=3.0)
    worker.join(15)
    assert isinstance(outcome["error"], ResultsLinkError)
    row = repo_for(sm).get(paper)
    assert row is not None
    assert row.result_class_id is None


def test_a_class_deleted_while_it_is_being_linked_is_a_link_error_not_a_database_error(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher = seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, teacher)
    klass = _class(sm, teacher)
    with sm.begin() as holder:
        holder.execute(sa.delete(SchoolClass).where(SchoolClass.id == klass))
        worker, outcome = _link_in_thread(sm, paper, klass)
        wait_for_lock_waiters(sm, 1, timeout=3.0)
    worker.join(15)
    assert isinstance(outcome["error"], ResultsLinkError)


# -- teacher_paper_repo.py: a group's papers and release state share one snapshot (534-540) ---


def test_a_release_committing_mid_read_cannot_show_a_released_group_without_its_copies(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The reader sees the release and the copies it wrote together, or neither."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    batch = _batch(sm, w.t1)
    attempt = _attempt(sm, w.amira)
    paper = seed_teacher_paper(
        sm, w.t1, batch_id=batch, status=UploadStatus.complete, student_id=w.amira
    )
    repo = repo_for(sm)
    engine = sm.kw["bind"]
    statements: list[str] = []

    def release_after_the_papers_are_read(*args: Any, **_kwargs: Any) -> None:
        statements.append(args[2])
        if len(statements) != 2:
            return
        with sm.begin() as session:  # a release and its copy sync, committed together
            session.execute(
                sa.update(TeacherUploadBatch)
                .where(TeacherUploadBatch.id == batch)
                .values(released_at=sa.func.now(), released_by=w.t1)
            )
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == paper)
                .values(result_attempt_id=attempt)
            )

    event.listen(engine, "after_cursor_execute", release_after_the_papers_are_read)
    try:
        (group,) = repo.recent_groups(viewer_id=w.t1, viewer_role=Role.teacher, limit=5)
    finally:
        event.remove(engine, "after_cursor_execute", release_after_the_papers_are_read)

    (row,) = group.papers
    assert len(statements) >= 2
    assert not (group.released and row.result_attempt_id is None)
