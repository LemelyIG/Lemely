"""Released-attempt writer, review fixes: record_match sync, finish replaces, foreign attempts,
no leaks, and the restore conflict over HTTP."""

from __future__ import annotations

import logging
import traceback
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from structlog.testing import capture_logs

from lemely.core.cover_match import MatchOutcome
from lemely.core.schemas import AccuracyReport, CorrectionResult
from lemely.db import deletion_repo as deletion_module
from lemely.db import released_attempt as released_attempt_module
from lemely.db import teacher_paper_repo as teacher_paper_module
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.deletion_repo import PaperRestoreConflictError, TeacherPaperDeletionService
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import AttemptOrigin, ReviewStatus, Role, UploadStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.released_attempt import ReleasedAttemptSyncError
from lemely.db.session import INCLUDE_DELETED
from lemely.db.teacher_paper_repo import ResultsLinkError, TeacherPaperRepository, _stored_report
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_teacher_paper_deletion_service,
)
from tests.cover_link_fixtures import repo_for, seed_world
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
)
from tests.test_attempt_repo import _report
from tests.test_released_attempt import (  # noqa: F401
    RUN_STARTED,
    _attempts_of,
    _batch,
    _history_len,
    _paper,
    _parent_of,
    _parent_sees,
    _release,
    _report_scoring,
    _row,
    _student_sees,
    attempts,
    client,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import sessionmaker

SENTINEL = "SENTINEL-ANSWER-7f3a91"


def _store(sm: sessionmaker[Session], paper: uuid.UUID, report: AccuracyReport) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(report_json=_stored_report(report))
        )


def _unread(sm: sessionmaker[Session], owner: uuid.UUID, batch: uuid.UUID) -> uuid.UUID:
    """A marked, finished paper in the batch whose cover has not been read yet."""
    return seed_teacher_paper(
        sm,
        owner,
        batch_id=batch,
        student_id=None,
        status="complete",
        link_state=None,
        report_json=_stored_report(_report()),
        run_started_at=RUN_STARTED,
    )


def _live_marks(sm: sessionmaker[Session], student: uuid.UUID) -> list[int]:
    return [a.awarded_marks for a in _attempts_of(sm, student, deleted=False)]


# -- C1: record_match ---------------------------------------------------------------


def test_demoting_a_released_papers_match_retires_the_students_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.amira)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper).values(link_state="auto")
        )
    assert repo.sync_released_attempt(paper, attempts) is not None
    assert _parent_sees(client, parent, w.amira) == 1

    state = repo.record_match(paper, MatchOutcome("weak", None, ((w.amira, 0.9),), 0.9, 0.0))

    assert state == "weak"
    assert _row(sm, paper).student_id is None
    assert _row(sm, paper).result_attempt_id is None
    assert _history_len(sm, w.amira) == 0
    assert _parent_sees(client, parent, w.amira) == 0
    assert _student_sees(client, w.amira) == 0


def test_a_late_auto_match_on_a_finished_released_paper_shows_it_to_the_student(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.omar)
    paper = _unread(sm, w.t1, _batch(sm, w.t1, released=True))

    state = repo.record_match(paper, MatchOutcome("auto", w.omar, ((w.omar, 0.95),), 0.95, 0.5))

    assert state == "auto"
    assert _history_len(sm, w.omar) == 1
    assert _parent_sees(client, parent, w.omar) == 1
    assert _student_sees(client, w.omar) == 1
    assert _row(sm, paper).result_attempt_id is not None


def test_a_clash_fallback_in_record_match_writes_no_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    holder = _paper(sm, w.t1, batch, student=w.amira)
    mine = repo.sync_released_attempt(holder, attempts)
    assert mine is not None
    second = _unread(sm, w.t1, batch)
    # Hide the holder from the pre-check so the unique index fires inside the savepoint.
    monkeypatch.setattr(
        TeacherPaperRepository, "_taken_in_batch", staticmethod(lambda *a, **k: False)
    )

    state = repo.record_match(second, MatchOutcome("auto", w.amira, ((w.amira, 0.9),), 0.9, 0.0))

    assert state == "weak"
    assert _row(sm, second).student_id is None
    assert [a.id for a in _attempts_of(sm, w.amira, deleted=False)] == [mine]


# -- C2: finish replaces ------------------------------------------------------------------


def test_finish_after_a_delete_and_restore_mid_regrade_shows_the_new_marks(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    first = repo.sync_released_attempt(paper, attempts)
    assert first is not None
    assert repo.claim_run(paper)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(w.t1), str(paper))
    service.restore(str(w.t1), str(paper))
    # Restoring with an unchanged report keeps the same attempt.
    assert [a.id for a in _attempts_of(sm, w.amira, deleted=False)] == [first]

    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))

    assert _live_marks(sm, w.amira) == [3]
    assert first in [a.id for a in _attempts_of(sm, w.amira, deleted=True)]


def test_two_finishes_on_one_claim_leave_the_last_report_visible(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    assert repo.claim_run(paper)
    repo.finish(paper, _report_scoring(1), run_token=repo.run_token(paper))
    assert _live_marks(sm, w.amira) == [2]
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    assert _live_marks(sm, w.amira) == [3]
    assert len(_attempts_of(sm, w.amira, deleted=True)) == 1


def test_finish_replaces_when_the_run_time_is_unknown(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = seed_teacher_paper(
        sm,
        w.t1,
        batch_id=_batch(sm, w.t1, released=True),
        student_id=w.amira,
        status="complete",
        link_state="confirmed",
        report_json=_stored_report(_report()),
        run_started_at=None,
    )
    assert repo.sync_released_attempt(paper, attempts) is not None
    assert _live_marks(sm, w.amira) == [1]
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    assert _live_marks(sm, w.amira) == [3]


# -- I1, I2: a student's own attempt is never ours ----------------------------------------


def _own_attempt(sm: sessionmaker[Session], student: uuid.UUID, *, upload: bool) -> uuid.UUID:
    attempt_id = uuid.uuid4()
    upload_id = seed_upload(sm, student) if upload else None
    with sm.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=student,
                upload_id=upload_id,
                subject_code="0625",
                paper_number=4,
                paper_variant=2,
                awarded_marks=30,
                maximum_marks=40,
                percentage=75.0,
                grade="B",
                recorded_at=datetime.now(UTC),
                origin=AttemptOrigin.past_paper if upload else AttemptOrigin.quiz,
            )
        )
    return attempt_id


@pytest.mark.parametrize("upload", [True, False])
@pytest.mark.parametrize("op", ["unlink", "delete", "restore", "regrade"])
def test_a_students_own_attempt_is_never_retired_or_reinstated(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    op: str,
    upload: bool,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    own = _own_attempt(sm, w.amira, upload=upload)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper).values(result_attempt_id=own)
        )
    service = TeacherPaperDeletionService(sm)
    if op == "unlink":
        repo.set_student(paper, actor_id=w.t1, student_id=None)
    elif op == "delete":
        service.delete(str(w.t1), str(paper))
    elif op == "restore":
        service.delete(str(w.t1), str(paper))
        # Never retired in between: unguarded code retires here and reinstates below.
        assert next(a for a in _attempts_of(sm, w.amira) if a.id == own).deleted_at is None
        service.restore(str(w.t1), str(paper))
    else:
        repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    mine = next(a for a in _attempts_of(sm, w.amira) if a.id == own)
    assert mine.deleted_at is None


@pytest.mark.parametrize("which", ["student", "class"])
def test_batch_papers_cannot_take_the_old_single_paper_links(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    which: str,
) -> None:
    from lemely.db.models.orgs import SchoolClass

    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    own = _own_attempt(sm, w.amira, upload=True)
    with sm.begin() as session:
        class_id = session.scalars(
            select(SchoolClass.id).where(SchoolClass.teacher_id == w.t1)
        ).first()
    assert class_id is not None
    with pytest.raises(ResultsLinkError):
        if which == "student":
            repo.link_student_paper(paper, student_id=w.amira, attempt_id=own)
        else:
            repo.link_class_exam(paper, class_id=class_id, exam_key="0580:2024:m")
    row = _row(sm, paper)
    assert row.student_id == w.amira
    assert row.result_class_id is None


# -- I5: nothing from a failed sync leaks -----------------------------------------------------


def test_a_failed_sync_raises_fixed_text_and_leaks_no_answer(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira, marked=False)
    report = _report_scoring(1, answer=SENTINEL)
    _store(sm, paper, report)

    def boom(self: AttemptRepository, session: Session, **kw: object) -> uuid.UUID:
        raise IntegrityError(
            "INSERT ... VALUES ('" + SENTINEL + "')",  # noqa: S608
            {"a": SENTINEL},
            Exception(SENTINEL),
        )

    monkeypatch.setattr(AttemptRepository, "_persist_in", boom)
    with caplog.at_level(logging.DEBUG), pytest.raises(ReleasedAttemptSyncError) as caught:
        repo.sync_released_attempt(paper, attempts)

    exc = caught.value
    rendered = "".join(traceback.format_exception(exc)) + str(exc) + repr(exc) + caplog.text
    assert SENTINEL not in rendered
    assert exc.__cause__ is None and exc.__context__ is None
    assert _attempts_of(sm, w.amira) == []


def test_a_failed_ledger_row_logs_no_parameters(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    from structlog.testing import capture_logs

    from lemely.core.loose_schemas import MarkScheme  # noqa: F401
    from lemely.db import attempt_repo

    sm = pg_sessionmaker
    w = seed_world(sm)
    report = _report_scoring(1)
    original = attempt_repo._safe_derive_point_rows

    def poisoned(cq: object, scheme: object, qr_id: uuid.UUID) -> list[dict[str, object]]:
        rows = original(cq, scheme, qr_id)  # type: ignore[arg-type]
        rows.append(
            {
                "mark_point_id": "x",
                "ordinal": 0,
                "point_text": f"{SENTINEL}\x00",
                "tariff": 1,
                "awarded": True,
            }
        )
        return rows

    attempt_repo._safe_derive_point_rows = poisoned  # type: ignore[assignment]
    try:
        with capture_logs() as logs, sm.begin() as session:
            attempts._persist_in(
                session,
                owner=w.amira,
                correction=report.correction,
                weaknesses=report.weaknesses,
                prediction=report.grade_prediction,
                origin=AttemptOrigin.past_paper,
                upload_id=None,
                recorded_at=None,
            )
    finally:
        attempt_repo._safe_derive_point_rows = original  # type: ignore[assignment]
    failures = [e for e in logs if e["event"] == "question_point_write_failed"]
    assert failures, "the poisoned row never reached the savepoint"
    assert SENTINEL not in repr(failures)


# -- M4: the 409 and the IntegrityError branch ---------------------------------------------------


def test_restoring_over_a_taken_student_is_a_409_over_http(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    first = _paper(sm, w.t1, batch, student=w.amira)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(w.t1), str(first))
    second = _paper(sm, w.t1, batch, student=None)
    repo.set_student(second, actor_id=w.t1, student_id=w.amira)
    app = create_app()
    app.dependency_overrides[get_teacher_paper_deletion_service] = lambda: service
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(w.t1), role=Role.teacher.value
    )
    try:
        res = TestClient(app).post(f"/api/papers/{first}/restore")
    finally:
        app.dependency_overrides.clear()
    assert res.status_code == 409
    assert "already linked" in res.json()["detail"]
    assert _row(sm, second).student_id == w.amira
    assert _row(sm, first).deleted_at is not None


def test_a_clash_the_precheck_missed_is_still_a_conflict_and_restores_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    first = _paper(sm, w.t1, batch, student=w.amira)
    assert repo.sync_released_attempt(first, attempts) is not None
    service = TeacherPaperDeletionService(sm)
    service.delete(str(w.t1), str(first))
    second = _paper(sm, w.t1, batch, student=None)
    repo.set_student(second, actor_id=w.t1, student_id=w.amira)
    monkeypatch.setattr(deletion_module, "batch_holds_student", lambda *a, **k: False)

    with pytest.raises(PaperRestoreConflictError):
        service.restore(str(w.t1), str(first))

    assert _row(sm, first).deleted_at is not None
    assert len(_attempts_of(sm, w.amira, deleted=False)) == 1


# -- M5: rollback of finish, delete and restore ---------------------------------------------


def _fail_after(monkeypatch: pytest.MonkeyPatch, module: object, name: str) -> None:
    real = getattr(module, name)

    def wrapper(*a: object, **k: object) -> None:
        real(*a, **k)
        raise RuntimeError("database fault")

    monkeypatch.setattr(module, name, wrapper)


def test_a_failed_delete_leaves_the_paper_and_the_attempt_live(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    old = repo.sync_released_attempt(paper, attempts)
    _fail_after(monkeypatch, deletion_module, "retire_attempt")
    with pytest.raises(RuntimeError):
        TeacherPaperDeletionService(sm).delete(str(w.t1), str(paper))
    assert _row(sm, paper).deleted_at is None
    assert [a.id for a in _attempts_of(sm, w.amira, deleted=False)] == [old]


def test_a_failed_restore_leaves_the_paper_deleted_and_the_attempt_retired(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    assert repo.sync_released_attempt(paper, attempts) is not None
    service = TeacherPaperDeletionService(sm)
    service.delete(str(w.t1), str(paper))
    _fail_after(monkeypatch, released_attempt_module, "reinstate_attempt")
    with pytest.raises(RuntimeError):
        service.restore(str(w.t1), str(paper))
    assert _row(sm, paper).deleted_at is not None
    assert _attempts_of(sm, w.amira, deleted=False) == []


# -- I3: the last result stays through a rerun -------------------------------------------------


def _set_status(sm: sessionmaker[Session], paper: uuid.UUID, status: UploadStatus) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper).values(status=status)
        )


@pytest.mark.parametrize("status", [UploadStatus.processing, UploadStatus.failed])
def test_the_last_result_stays_while_the_paper_reruns_or_failed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    client: TestClient,  # noqa: F811
    status: UploadStatus,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.amira)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    old = repo.sync_released_attempt(paper, attempts)
    _set_status(sm, paper, status)

    assert repo.sync_released_attempt(paper, attempts) == old
    repo.set_student(paper, actor_id=w.t1, student_id=w.amira)  # the same student again

    assert [a.id for a in _attempts_of(sm, w.amira, deleted=False)] == [old]
    assert _row(sm, paper).result_attempt_id == old
    assert _parent_sees(client, parent, w.amira) == 1


def test_a_paper_that_is_not_complete_creates_no_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(
        sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira, status=UploadStatus.processing
    )
    assert repo.sync_released_attempt(paper, attempts) is None
    assert _attempts_of(sm, w.amira) == []


@pytest.mark.parametrize("op", ["unlink", "relink", "demote", "delete"])
def test_a_link_change_or_delete_retires_the_result_even_while_rerunning(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    op: str,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    assert repo.sync_released_attempt(paper, attempts) is not None
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(status=UploadStatus.processing, link_state="auto")
        )
    if op == "unlink":
        repo.set_student(paper, actor_id=w.t1, student_id=None)
    elif op == "relink":
        repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    elif op == "demote":
        repo.record_match(paper, MatchOutcome("weak", None, ((w.amira, 0.9),), 0.9, 0.0))
    else:
        TeacherPaperDeletionService(sm).delete(str(w.t1), str(paper))
    assert _attempts_of(sm, w.amira, deleted=False) == []
    assert _attempts_of(sm, w.omar) == []  # nothing is created until the run finishes
    if op == "relink":
        repo.claim_run(paper)
        repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
        assert _live_marks(sm, w.omar) == [3]


# -- I4: a released attempt is written without copied review items ---------------------------


def test_release_relink_and_restore_copy_no_review_items_and_change_no_console_item(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    base = _report()
    first, other = base.correction.questions
    flagged = [
        first.model_copy(update={"plagiarism_flagged": True}),
        other.model_copy(update={"plagiarism_flagged": True}),
    ]
    report = AccuracyReport(
        correction=CorrectionResult(metadata=base.correction.metadata, questions=flagged),
        weaknesses=base.weaknesses,
        grade_prediction=base.grade_prediction,
    )
    batch = _batch(sm, w.t1, released=False)
    paper = _paper(sm, w.t1, batch, student=w.amira, marked=False)
    assert repo.claim_run(paper)
    repo.finish(paper, report, run_token=repo.run_token(paper))
    with sm() as session:
        console = list(
            session.scalars(
                select(ReviewQueueItem).where(ReviewQueueItem.teacher_paper_id == paper)
            )
        )
    assert len(console) >= 2
    with sm.begin() as session:  # the teacher settled one of them before release
        session.execute(
            sa.update(ReviewQueueItem)
            .where(ReviewQueueItem.id == console[0].id)
            .values(status=ReviewStatus.dismissed)
        )
    _release(sm, batch, w.t1)
    before = _console_statuses(sm, paper)

    assert repo.sync_released_attempt(paper, attempts) is not None
    repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(w.t1), str(paper))
    service.restore(str(w.t1), str(paper))

    assert _attempts_of(sm, w.omar, deleted=False)
    with sm() as session:
        copied = session.scalar(
            select(func.count())
            .select_from(ReviewQueueItem)
            .where(ReviewQueueItem.attempt_id.is_not(None))
            .execution_options(**{INCLUDE_DELETED: True})
        )
    assert copied == 0
    assert _console_statuses(sm, paper) == before


def _console_statuses(sm: sessionmaker[Session], paper: uuid.UUID) -> dict[uuid.UUID, str]:
    with sm() as session:
        rows = session.execute(
            select(ReviewQueueItem.id, ReviewQueueItem.status).where(
                ReviewQueueItem.teacher_paper_id == paper
            )
        ).all()
    return {r.id: r.status.value for r in rows}


# -- I5: a failed student copy keeps the marking ------------------------------------------------


class _Aborted(Exception):
    sqlstate = "40P01"


def _fail_persist(
    monkeypatch: pytest.MonkeyPatch, *, times: int, kind: str = "runtime"
) -> list[int]:
    """Make the first ``times`` student-copy writes fail after they wrote; one-item call counter.

    ``kind``: ``runtime`` raises a plain error, ``sql`` a real database error (division by zero
    in the open transaction), ``deadlock`` a deadlock_detected error.
    """
    real = AttemptRepository._persist_in
    calls = [0]

    def flaky(self: AttemptRepository, session: Session, **kw: object) -> uuid.UUID:
        calls[0] += 1
        attempt_id = real(self, session, **kw)  # type: ignore[arg-type]
        if calls[0] <= times:
            if kind == "deadlock":
                raise OperationalError("UPDATE ...", {}, _Aborted())
            if kind == "sql":
                session.execute(sa.text("SELECT 1/0"))
            raise RuntimeError("database fault")
        return attempt_id

    monkeypatch.setattr(AttemptRepository, "_persist_in", flaky)
    return calls


def _released_with_old_result(
    sm: sessionmaker[Session],
    attempts: AttemptRepository,  # noqa: F811
) -> tuple[uuid.UUID, uuid.UUID, TeacherPaperRepository, uuid.UUID]:
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    old = repo.sync_released_attempt(paper, attempts)
    assert old is not None
    return w.t1, w.amira, repo, paper


@pytest.mark.parametrize("kind", ["runtime", "sql"])
def test_a_failed_student_copy_keeps_the_marking_and_retry_shows_it(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    sm = pg_sessionmaker
    _, amira, repo, paper = _released_with_old_result(sm, attempts)
    parent = _parent_of(sm, amira)
    _fail_persist(monkeypatch, times=1, kind=kind)

    with capture_logs() as logs:
        repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))

    row = _row(sm, paper)
    assert row.status is UploadStatus.complete
    assert _stored_report(_report_scoring(2)) == row.report_json
    assert row.result_attempt_id is None
    assert _attempts_of(sm, amira, deleted=False) == []
    assert _student_sees(client, amira) == 0
    assert _parent_sees(client, parent, amira) == 0
    (line,) = [e for e in logs if e["event"] == "released_attempt_sync_failed"]
    assert line["paper_id"] == str(paper)
    assert set(line) <= {"event", "log_level", "paper_id"}

    assert repo.sync_released_attempt(paper, attempts) is not None  # the retry
    assert _live_marks(sm, amira) == [3]
    assert _parent_sees(client, parent, amira) == 1


def test_a_deadlock_in_the_student_copy_retries_the_finish(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    _, amira, repo, paper = _released_with_old_result(sm, attempts)
    calls = _fail_persist(monkeypatch, times=1, kind="deadlock")

    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))

    assert calls[0] == 2
    assert _live_marks(sm, amira) == [3]


def test_a_deadlock_that_never_clears_still_keeps_the_report(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    _, amira, repo, paper = _released_with_old_result(sm, attempts)
    calls = _fail_persist(monkeypatch, times=99, kind="deadlock")

    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))

    assert calls[0] == 3  # bounded
    row = _row(sm, paper)
    assert row.status is UploadStatus.complete
    assert row.report_json == _stored_report(_report_scoring(2))
    assert row.result_attempt_id is None
    assert _attempts_of(sm, amira, deleted=False) == []
    monkeypatch.undo()
    assert repo.sync_released_attempt(paper, attempts) is not None
    assert _live_marks(sm, amira) == [3]


# -- round 3: RI1, RI5, retries, deleted paper, leaks ------------------------------------------


def _sql_error_once(monkeypatch: pytest.MonkeyPatch, name: str, *, deadlock: bool) -> list[int]:
    """Make the first call of ``released_attempt.<name>`` fail with a SQL error."""
    real = getattr(released_attempt_module, name)
    calls = [0]

    def flaky(session: Session, *a: object, **k: object) -> None:
        calls[0] += 1
        if calls[0] == 1:
            if deadlock:
                raise OperationalError("UPDATE ...", {}, _Aborted())
            session.execute(sa.text("SELECT 1/0"))
        real(session, *a, **k)

    monkeypatch.setattr(released_attempt_module, name, flaky)
    return calls


@pytest.mark.parametrize("name", ["retire_attempt", "_set_pointer"])
def test_a_sql_error_around_the_copy_is_retried_not_fatal(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    sm = pg_sessionmaker
    _, amira, repo, paper = _released_with_old_result(sm, attempts)
    calls = _sql_error_once(monkeypatch, name, deadlock=True)
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    assert calls[0] >= 2
    assert _live_marks(sm, amira) == [3]


@pytest.mark.parametrize("name", ["retire_attempt", "_set_pointer"])
def test_a_real_sql_error_around_the_copy_keeps_the_report(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    sm = pg_sessionmaker
    _, amira, repo, paper = _released_with_old_result(sm, attempts)
    _sql_error_once(monkeypatch, name, deadlock=False)
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    row = _row(sm, paper)
    assert row.status is UploadStatus.complete
    assert row.report_json == _stored_report(_report_scoring(2))
    assert _attempts_of(sm, amira, deleted=False) == []


def test_set_student_and_record_match_retry_a_deadlock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    paper = _paper(sm, w.t1, batch, student=w.amira)
    unread = _unread(sm, w.t1, batch)
    calls = _fail_persist(monkeypatch, times=1, kind="deadlock")
    repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    assert calls[0] == 2
    assert _live_marks(sm, w.omar) == [1]
    calls[0] = 0
    _fail_persist(monkeypatch, times=1, kind="deadlock")
    repo.record_match(unread, MatchOutcome("auto", w.amira, ((w.amira, 0.9),), 0.9, 0.0))
    assert _live_marks(sm, w.amira) == [1]


def _paper_with_no_copy(
    sm: sessionmaker[Session],
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[uuid.UUID, uuid.UUID, TeacherPaperRepository, uuid.UUID]:
    """A released paper whose first copy failed: complete, linked, pointer NULL."""
    t1, amira, repo, paper = _released_with_old_result(sm, attempts)
    _fail_persist(monkeypatch, times=1)
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    assert _row(sm, paper).result_attempt_id is None
    monkeypatch.undo()
    return t1, amira, repo, paper


def test_restore_retries_a_deadlock_in_the_copy(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    t1, amira, _, paper = _paper_with_no_copy(sm, attempts, monkeypatch)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    calls = _fail_persist(monkeypatch, times=1, kind="deadlock")
    service.restore(str(t1), str(paper))
    assert calls[0] == 2
    assert _live_marks(sm, amira) == [3]


def test_restore_still_restores_when_the_copy_fails_every_time(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    t1, amira, repo, paper = _paper_with_no_copy(sm, attempts, monkeypatch)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    _fail_persist(monkeypatch, times=99, kind="sql")
    with capture_logs() as logs:
        service.restore(str(t1), str(paper))
    assert _row(sm, paper).deleted_at is None
    assert _attempts_of(sm, amira, deleted=False) == []
    assert [e["paper_id"] for e in logs if e["event"] == "released_attempt_sync_failed"] == [
        str(paper)
    ]
    monkeypatch.undo()
    assert repo.sync_released_attempt(paper, attempts) is not None


def test_a_sync_on_a_deleted_paper_keeps_the_pointer_so_restore_brings_the_attempt_back(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t1, amira, repo, paper = _released_with_old_result(sm, attempts)
    old = _row(sm, paper).result_attempt_id
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    assert repo.sync_released_attempt(paper, attempts) is None
    assert _row(sm, paper).result_attempt_id == old
    service.restore(str(t1), str(paper))
    assert [a.id for a in _attempts_of(sm, amira, deleted=False)] == [old]


def test_the_failure_is_logged_after_the_marking_committed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    _, _, repo, paper = _released_with_old_result(sm, attempts)
    assert repo.claim_run(paper)
    _fail_persist(monkeypatch, times=1)
    seen: list[UploadStatus] = []
    monkeypatch.setattr(
        teacher_paper_module.log, "error", lambda *a, **k: seen.append(_row(sm, paper).status)
    )
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    assert seen == [UploadStatus.complete]


def test_a_failed_finish_leaks_no_answer_and_still_keeps_the_marking(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sm = pg_sessionmaker
    _, amira, repo, paper = _released_with_old_result(sm, attempts)

    def boom(self: AttemptRepository, session: Session, **kw: object) -> uuid.UUID:
        raise IntegrityError(
            "INSERT ... VALUES ('" + SENTINEL + "')",  # noqa: S608
            {"a": SENTINEL},
            Exception(SENTINEL),
        )

    monkeypatch.setattr(AttemptRepository, "_persist_in", boom)
    with caplog.at_level(logging.DEBUG), capture_logs() as logs:
        repo.finish(paper, _report_scoring(2, answer=SENTINEL), run_token=repo.run_token(paper))
    assert SENTINEL not in caplog.text + repr(logs)
    row = _row(sm, paper)
    assert row.error is None
    assert row.status is UploadStatus.complete


def test_a_failed_point_derivation_logs_no_exception_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.db import attempt_repo

    def boom(*a: object, **k: object) -> list[dict[str, object]]:
        raise ValueError(SENTINEL)

    monkeypatch.setattr(attempt_repo, "derive_point_rows", boom)
    question = _report().correction.questions[0]
    with capture_logs() as logs:
        assert attempt_repo._safe_derive_point_rows(question, None, uuid.uuid4()) == []
    assert SENTINEL not in repr(logs)


# -- round 3: I3 through the real fail, delete and restore ---------------------------------------


def test_the_last_result_stays_through_a_real_failure_a_delete_and_a_restore(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t1, amira, repo, paper = _released_with_old_result(sm, attempts)
    old = _row(sm, paper).result_attempt_id
    assert repo.claim_run(paper)
    repo.fail(paper, "marking failed", run_token=repo.run_token(paper))
    assert repo.sync_released_attempt(paper, attempts) == old
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    assert _attempts_of(sm, amira, deleted=False) == []
    service.restore(str(t1), str(paper))
    assert [a.id for a in _attempts_of(sm, amira, deleted=False)] == [old]


def test_a_processing_paper_in_an_unreleased_batch_writes_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(
        sm, w.t1, _batch(sm, w.t1, released=False), student=w.amira, status=UploadStatus.processing
    )
    assert repo.sync_released_attempt(paper, attempts) is None
    assert _attempts_of(sm, w.amira) == []


def test_a_sync_on_a_deleted_paper_changes_nothing_even_if_its_state_no_longer_wants_the_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    t1, amira, repo, paper = _released_with_old_result(sm, attempts)
    old = _row(sm, paper).result_attempt_id
    TeacherPaperDeletionService(sm).delete(str(t1), str(paper))
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(student_id=None)
            .execution_options(**{INCLUDE_DELETED: True})
        )
    assert repo.sync_released_attempt(paper, attempts) is None
    assert _row(sm, paper).result_attempt_id == old


# -- round 4: SI2, a raw abort anywhere in the transaction is retried --------------------------


def _abort_calls(
    monkeypatch: pytest.MonkeyPatch, name: str, *modules: object, times: int = 1
) -> list[int]:
    """Make the first ``times`` calls of ``<module>.<name>`` raise a raw deadlock error.

    Patches the name in each module that has it (the caller may import it or not). One-item
    call counter, shared by every patched module.
    """
    calls = [0]
    for module in modules:
        if not hasattr(module, name):
            continue
        real = getattr(module, name)

        def flaky(*a: object, _real: object = real, **k: object) -> object:
            calls[0] += 1
            if calls[0] <= times:
                raise OperationalError("UPDATE ...", {}, _Aborted())
            return _real(*a, **k)  # type: ignore[operator]

        monkeypatch.setattr(module, name, flaky)
    return calls


def test_restore_retries_a_raw_deadlock_when_it_reinstates_the_copy(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    t1, amira, _, paper = _released_with_old_result(sm, attempts)
    old = _row(sm, paper).result_attempt_id
    assert old is not None  # a live pointer, so restore really reaches reinstate
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    calls = _abort_calls(monkeypatch, "reinstate_attempt", deletion_module, released_attempt_module)

    service.restore(str(t1), str(paper))

    assert calls[0] == 2
    assert _row(sm, paper).deleted_at is None
    assert [a.id for a in _attempts_of(sm, amira, deleted=False)] == [old]


def test_restore_still_restores_when_the_copy_aborts_every_time(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    t1, amira, repo, paper = _released_with_old_result(sm, attempts)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    calls = _abort_calls(
        monkeypatch, "reinstate_attempt", deletion_module, released_attempt_module, times=99
    )

    with capture_logs() as logs:
        service.restore(str(t1), str(paper))

    assert calls[0] == 3  # bounded; the last tries restore the paper without the copy
    assert _row(sm, paper).deleted_at is None
    assert _row(sm, paper).result_attempt_id is None
    assert _attempts_of(sm, amira, deleted=False) == []
    assert [e["paper_id"] for e in logs if e["event"] == "released_attempt_sync_failed"] == [
        str(paper)
    ]
    monkeypatch.undo()
    assert repo.sync_released_attempt(paper, attempts) is not None
    assert _live_marks(sm, amira) == [1]


def test_delete_retries_a_raw_deadlock_when_it_retires_the_copy(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    t1, amira, _, paper = _released_with_old_result(sm, attempts)
    calls = _abort_calls(monkeypatch, "retire_attempt", deletion_module)

    TeacherPaperDeletionService(sm).delete(str(t1), str(paper))

    assert calls[0] == 2
    assert _row(sm, paper).deleted_at is not None
    assert _attempts_of(sm, amira, deleted=False) == []


def test_set_student_and_record_match_retry_a_raw_deadlock_in_the_enrolment_lock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    paper = _paper(sm, w.t1, batch, student=w.amira)
    unread = _unread(sm, w.t1, batch)

    calls = _abort_calls(monkeypatch, "_enrolled_in_uploaders_classes", teacher_paper_module)
    repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    assert calls[0] >= 2
    assert _live_marks(sm, w.omar) == [1]

    monkeypatch.undo()
    calls = _abort_calls(monkeypatch, "_enrolled_in_uploaders_classes", teacher_paper_module)
    repo.record_match(unread, MatchOutcome("auto", w.amira, ((w.amira, 0.9),), 0.9, 0.0))
    assert calls[0] >= 2
    assert _live_marks(sm, w.amira) == [1]


def test_set_student_retries_a_raw_deadlock_in_the_student_flush(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    real = Session.flush
    calls = [0]

    def flaky(self: Session, *a: object, **k: object) -> None:
        calls[0] += 1
        if calls[0] == 1:
            raise OperationalError("UPDATE ...", {}, _Aborted())
        real(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Session, "flush", flaky)

    repo_for(sm).set_student(paper, actor_id=w.t1, student_id=w.omar)

    assert calls[0] >= 2
    assert _live_marks(sm, w.omar) == [1]


def test_the_manual_sync_retries_a_deadlock(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    _, amira, repo, paper = _paper_with_no_copy(sm, attempts, monkeypatch)
    calls = _fail_persist(monkeypatch, times=1, kind="deadlock")

    assert repo.sync_released_attempt(paper, attempts) is not None

    assert calls[0] == 2
    assert _live_marks(sm, amira) == [3]


def test_restore_without_the_copy_after_the_last_deadlock_when_the_copy_never_writes(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    t1, amira, repo, paper = _paper_with_no_copy(sm, attempts, monkeypatch)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    calls = _fail_persist(monkeypatch, times=99, kind="deadlock")

    with capture_logs() as logs:
        service.restore(str(t1), str(paper))

    assert calls[0] == 3
    assert _row(sm, paper).deleted_at is None
    assert _attempts_of(sm, amira, deleted=False) == []
    assert [e["paper_id"] for e in logs if e["event"] == "released_attempt_sync_failed"] == [
        str(paper)
    ]
    monkeypatch.undo()
    assert repo.sync_released_attempt(paper, attempts) is not None


def test_retry_on_abort_retries_a_raw_abort_and_leaves_other_errors_alone() -> None:
    retry_on_abort = released_attempt_module.retry_on_abort
    calls = [0]

    def once() -> str:
        calls[0] += 1
        if calls[0] == 1:
            raise OperationalError("UPDATE ...", {}, _Aborted())
        return "done"

    assert retry_on_abort(once) == "done"
    assert calls[0] == 2

    def other() -> str:
        calls[0] += 1
        raise OperationalError("UPDATE ...", {}, Exception("not an abort"))

    calls[0] = 0
    with pytest.raises(OperationalError):
        retry_on_abort(other)
    assert calls[0] == 1


def test_retry_on_abort_gives_up_with_the_fixed_error_and_no_cause() -> None:
    calls = [0]

    def always() -> None:
        calls[0] += 1
        raise OperationalError("UPDATE ... ('" + SENTINEL + "')", {"a": SENTINEL}, _Aborted())

    with pytest.raises(released_attempt_module.ReleasedAttemptRetryError) as caught:
        released_attempt_module.retry_on_abort(always)

    assert calls[0] == 3
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert SENTINEL not in "".join(traceback.format_exception(caught.value))


def test_a_real_sql_error_when_reinstating_still_restores_the_paper_without_the_copy(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    t1, amira, repo, paper = _released_with_old_result(sm, attempts)
    service = TeacherPaperDeletionService(sm)
    service.delete(str(t1), str(paper))
    _sql_error_once(monkeypatch, "reinstate_attempt", deadlock=False)

    with capture_logs() as logs:
        service.restore(str(t1), str(paper))

    assert _row(sm, paper).deleted_at is None
    assert _row(sm, paper).result_attempt_id is None
    assert _attempts_of(sm, amira, deleted=False) == []
    assert [e["paper_id"] for e in logs if e["event"] == "released_attempt_sync_failed"] == [
        str(paper)
    ]
    monkeypatch.undo()
    assert repo.sync_released_attempt(paper, attempts) is not None
