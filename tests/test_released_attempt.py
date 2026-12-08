"""Released-attempt writer (cover linking, Task 5).

A teacher-marked paper becomes the student's ``Attempt`` only while its batch is released, the
paper is complete and linked, and the paper is live. ``sync_released_attempt`` is the only code
that creates or retires such an attempt; link changes, finish, delete and restore all run it in
the same transaction as their own write.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from lemely.core.cover_match import MatchOutcome
from lemely.core.schemas import AccuracyReport, CorrectionResult
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.base import Base
from lemely.db.class_repo import ClassService
from lemely.db.deletion_repo import TeacherPaperDeletionService
from lemely.db.history_repo import DbHistoryStore
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import AttemptOrigin, Role, UploadStatus
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch
from lemely.db.models.users import ParentChildLink
from lemely.db.parent_repo import ParentLinkService
from lemely.db.released_attempt import ReleasedAttemptSyncError
from lemely.db.session import INCLUDE_DELETED
from lemely.db.student_profile_repo import StudentProfileService
from lemely.db.teacher_paper_repo import (
    BatchStudentTakenError,
    _stored_report,
)
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_class_service,
    get_history_store,
    get_parent_link_service,
    get_student_profile_service,
)
from tests.cover_link_fixtures import World, repo_for, seed_world
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_user,
    wait_for_lock_waiters,
)
from tests.test_attempt_repo import _report

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

RUN_STARTED = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)

_MONEY_AND_NOTICE_WORDS = ("credit", "usage", "receipt", "notification", "outbox")


def _money_and_notice_counts(sm: sessionmaker[Session]) -> dict[str, int]:
    names = sorted(t for t in Base.metadata.tables if any(w in t for w in _MONEY_AND_NOTICE_WORDS))
    assert names, "the guard would be vacuous"
    with sm() as session:
        counts: dict[str, int] = {}
        for name in names:  # names come from the metadata, never from input
            sql = sa.text(f'SELECT count(*) FROM "{name}"')  # noqa: S608
            counts[name] = int(session.scalar(sql) or 0)
        return counts


def _batch(sm: sessionmaker[Session], owner: uuid.UUID, *, released: bool) -> uuid.UUID:
    bid = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            TeacherUploadBatch(
                id=bid,
                uploaded_by=owner,
                released_at=datetime.now(UTC) if released else None,
                released_by=owner if released else None,
            )
        )
    return bid


def _release(sm: sessionmaker[Session], batch: uuid.UUID, owner: uuid.UUID) -> None:
    with sm.begin() as session:
        row = session.get(TeacherUploadBatch, batch)
        assert row is not None
        row.released_at = datetime.now(UTC)
        row.released_by = owner


def _report_scoring(second: int, *, answer: str | None = None) -> AccuracyReport:
    """The shared report with its second question marked ``second`` out of 2."""
    base = _report()
    first, other = base.correction.questions
    changes: dict[str, object] = {"awarded_marks": second}
    if answer is not None:
        changes["student_answer"] = answer
    questions = [first, other.model_copy(update=changes)]
    correction = CorrectionResult(metadata=base.correction.metadata, questions=questions)
    return AccuracyReport(
        correction=correction, weaknesses=base.weaknesses, grade_prediction=base.grade_prediction
    )


def _paper(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    batch: uuid.UUID,
    *,
    student: uuid.UUID | None,
    status: UploadStatus = UploadStatus.complete,
    marked: bool = True,
) -> uuid.UUID:
    return seed_teacher_paper(
        sm,
        owner,
        batch_id=batch,
        student_id=student,
        status=status,
        link_state="confirmed" if student else "no_match",
        report_json=_stored_report(_report()) if marked else None,
        run_started_at=RUN_STARTED,
    )


def _attempts_of(
    sm: sessionmaker[Session], student: uuid.UUID, *, deleted: bool | None = None
) -> list[Attempt]:
    stmt = (
        select(Attempt)
        .where(Attempt.user_id == student)
        .execution_options(**{INCLUDE_DELETED: True})
    )
    with sm() as session:
        rows = list(session.scalars(stmt))
    if deleted is None:
        return rows
    return [a for a in rows if (a.deleted_at is not None) is deleted]


def _row(sm: sessionmaker[Session], paper: uuid.UUID) -> TeacherPaper:
    with sm() as session:
        row = session.scalars(
            select(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .execution_options(**{INCLUDE_DELETED: True})
        ).one()
        return row


def _history_len(sm: sessionmaker[Session], student: uuid.UUID) -> int:
    return len(DbHistoryStore(sm).load(str(student)).records)


@pytest.fixture
def attempts(pg_sessionmaker: sessionmaker[Session]) -> AttemptRepository:  # noqa: F811
    return AttemptRepository(pg_sessionmaker)


# -- parent / student routes -----------------------------------------------


@pytest.fixture
def client(pg_sessionmaker: sessionmaker[Session]) -> Iterator[TestClient]:  # noqa: F811
    sm = pg_sessionmaker
    app = create_app()
    app.dependency_overrides[get_history_store] = lambda: DbHistoryStore(sm)
    app.dependency_overrides[get_class_service] = lambda: ClassService(sm)
    app.dependency_overrides[get_parent_link_service] = lambda: ParentLinkService(sm)
    app.dependency_overrides[get_student_profile_service] = lambda: StudentProfileService(sm)
    yield TestClient(app)
    app.dependency_overrides.clear()


def _as(client: TestClient, user_id: uuid.UUID, role: Role) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user_id), role=role.value
    )


def _parent_of(sm: sessionmaker[Session], child: uuid.UUID) -> uuid.UUID:
    parent = seed_user(sm, Role.parent)
    with sm.begin() as session:
        session.add(ParentChildLink(parent_id=parent, child_id=child))
    return parent


def _student_sees(client: TestClient, student: uuid.UUID) -> int:
    _as(client, student, Role.student)
    res = client.get("/api/student/standings")
    assert res.status_code == 200, res.text
    return int(res.json()["paperCount"])


def _parent_sees(client: TestClient, parent: uuid.UUID, child: uuid.UUID) -> int:
    _as(client, parent, Role.parent)
    res = client.get(f"/api/parent/children/{child}")
    assert res.status_code == 200, res.text
    return len(res.json()["recentPapers"])


# -- 1: not released -------------------------------------------------------


def test_a_linked_paper_in_an_unreleased_batch_writes_no_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.amira)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=False), student=None)
    repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    assert repo.sync_released_attempt(paper, attempts) is None
    assert _attempts_of(sm, w.amira) == []
    assert _history_len(sm, w.amira) == 0
    assert _parent_sees(client, parent, w.amira) == 0
    assert _student_sees(client, w.amira) == 0


# -- 2, 3: release, idempotency ----------------------------------------------


def test_release_shows_the_attempt_to_the_student_and_the_parent_once(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.amira)
    batch = _batch(sm, w.t1, released=False)
    paper = _paper(sm, w.t1, batch, student=w.amira)
    assert repo.sync_released_attempt(paper, attempts) is None
    _release(sm, batch, w.t1)

    first = repo.sync_released_attempt(paper, attempts)
    second = repo.sync_released_attempt(paper, attempts)

    assert first is not None
    assert second == first
    rows = _attempts_of(sm, w.amira)
    assert [a.id for a in rows] == [first]
    assert rows[0].origin is AttemptOrigin.past_paper
    assert rows[0].upload_id is None
    with sm() as session:
        results = session.scalar(
            sa.text("SELECT count(*) FROM question_results WHERE attempt_id = :a"), {"a": first}
        )
    assert results == 2
    assert _row(sm, paper).result_attempt_id == first
    assert _student_sees(client, w.amira) == 1
    assert _parent_sees(client, parent, w.amira) == 1


def test_the_attempt_carries_the_runs_time_not_the_rows_last_touch(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    paper = _paper(sm, w.t1, batch, student=w.amira)
    repo.set_stage(paper, "anything")  # an unrelated write moves updated_at
    touched = _row(sm, paper).updated_at
    assert touched > RUN_STARTED

    attempt_id = repo.sync_released_attempt(paper, attempts)

    assert attempt_id is not None
    (attempt,) = _attempts_of(sm, w.amira)
    assert attempt.recorded_at == RUN_STARTED
    assert _row(sm, paper).updated_at == touched  # the sync is not a liveness signal


def test_a_sync_does_not_make_a_dead_run_look_alive(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    paper = _paper(sm, w.t1, batch, student=w.amira)
    assert repo.sync_released_attempt(paper, attempts) is not None
    with sm.begin() as session:  # a regrade claimed it, then its worker died
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(status=UploadStatus.processing, updated_at=RUN_STARTED)
        )
    # Not complete: the last released result stays, and the sync does not touch the liveness stamp.
    assert repo.sync_released_attempt(paper, attempts) is not None
    assert _row(sm, paper).updated_at == RUN_STARTED


# -- 4, 5, 6: relink and decline -----------------------------------------------


def test_relinking_before_release_writes_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=False), student=w.amira)
    repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    assert _attempts_of(sm, w.amira) == []
    assert _attempts_of(sm, w.omar) == []


def test_relinking_after_release_moves_the_attempt_to_the_new_student(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.amira)
    omar_parent = _parent_of(sm, w.omar)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    amira_attempt = repo.sync_released_attempt(paper, attempts)
    assert amira_attempt is not None
    assert _parent_sees(client, parent, w.amira) == 1
    assert _parent_sees(client, omar_parent, w.omar) == 0

    repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    assert _parent_sees(client, omar_parent, w.omar) == 1

    assert _history_len(sm, w.amira) == 0
    assert _parent_sees(client, parent, w.amira) == 0
    assert _student_sees(client, w.amira) == 0
    (old,) = _attempts_of(sm, w.amira)
    assert old.id == amira_attempt and old.deleted_at is not None
    (new,) = _attempts_of(sm, w.omar, deleted=False)
    assert _row(sm, paper).result_attempt_id == new.id
    assert _history_len(sm, w.omar) == 1


def test_declining_after_release_retires_the_attempt_and_clears_the_pointer(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.amira)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    assert repo.sync_released_attempt(paper, attempts) is not None
    assert _parent_sees(client, parent, w.amira) == 1

    repo.set_student(paper, actor_id=w.t1, student_id=None)
    assert _parent_sees(client, parent, w.amira) == 0

    assert _history_len(sm, w.amira) == 0
    assert len(_attempts_of(sm, w.amira)) == 1  # retired, not deleted
    assert _row(sm, paper).result_attempt_id is None
    assert _attempts_of(sm, w.omar) == []


# -- 7, 8: finish and late link ------------------------------------------------


def test_a_released_batch_waits_for_the_paper_to_finish(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(
        sm,
        w.t1,
        _batch(sm, w.t1, released=True),
        student=w.amira,
        status=UploadStatus.processing,
        marked=False,
    )
    assert repo.sync_released_attempt(paper, attempts) is None
    assert _attempts_of(sm, w.amira) == []

    repo.finish(paper, _report(), run_token=repo.run_token(paper))

    (attempt,) = _attempts_of(sm, w.amira, deleted=False)
    assert _row(sm, paper).result_attempt_id == attempt.id


def test_linking_a_finished_paper_in_a_released_batch_writes_the_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=None)
    repo.set_student(paper, actor_id=w.t1, student_id=w.amira)
    attempt_id = repo.sync_released_attempt(paper, attempts)
    assert attempt_id is not None
    assert [a.id for a in _attempts_of(sm, w.amira)] == [attempt_id]


# -- 9: regrade ------------------------------------------------------------------


def test_a_regrade_replaces_the_attempt_in_the_finish_transaction(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    old = repo.sync_released_attempt(paper, attempts)
    assert old is not None

    assert repo.claim_run(paper)  # a regrade starts: new run time, status processing
    # While it runs the student still sees the previous result: the pointer is kept.
    assert _row(sm, paper).result_attempt_id == old
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))

    live = _attempts_of(sm, w.amira, deleted=False)
    assert len(live) == 1 and live[0].id != old
    assert live[0].awarded_marks == 3  # the new report's marks, not the old report's 1
    assert [a.id for a in _attempts_of(sm, w.amira, deleted=True)] == [old]
    assert _row(sm, paper).result_attempt_id == live[0].id
    assert live[0].recorded_at > RUN_STARTED


# -- 10: rollback ------------------------------------------------------------------


def test_a_failed_persist_rolls_back_the_link_and_the_old_attempt(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    old = repo.sync_released_attempt(paper, attempts)
    assert old is not None
    before_link = _row(sm, paper)

    real = AttemptRepository._persist_in

    def fail_after_writing(self: AttemptRepository, session: Session, **kw: object) -> uuid.UUID:
        real(self, session, **kw)  # type: ignore[arg-type]
        raise RuntimeError("database fault after the insert")

    monkeypatch.setattr(AttemptRepository, "_persist_in", fail_after_writing)
    with pytest.raises(ReleasedAttemptSyncError):
        repo.set_student(paper, actor_id=w.t1, student_id=w.omar)

    after = _row(sm, paper)
    assert after.student_id == w.amira
    assert after.link_state == before_link.link_state
    assert after.result_attempt_id == old
    assert [a.id for a in _attempts_of(sm, w.amira, deleted=False)] == [old]
    assert _attempts_of(sm, w.omar) == []


# -- 11: delete / restore -------------------------------------------------------------


def test_deleting_a_paper_hides_the_attempt_and_restoring_shows_it_again(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    parent = _parent_of(sm, w.amira)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    attempt_id = repo.sync_released_attempt(paper, attempts)
    assert attempt_id is not None
    service = TeacherPaperDeletionService(sm)

    service.delete(str(w.t1), str(paper))
    assert _history_len(sm, w.amira) == 0
    assert _parent_sees(client, parent, w.amira) == 0
    assert _student_sees(client, w.amira) == 0

    service.restore(str(w.t1), str(paper))
    assert [a.id for a in _attempts_of(sm, w.amira, deleted=False)] == [attempt_id]
    assert _history_len(sm, w.amira) == 1
    assert _parent_sees(client, parent, w.amira) == 1
    assert _student_sees(client, w.amira) == 1
    assert _row(sm, paper).result_attempt_id == attempt_id


def test_restore_refuses_when_another_paper_took_the_student(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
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
    repo.set_student(second, actor_id=w.t1, student_id=w.amira)  # the teacher's other choice
    (theirs,) = _attempts_of(sm, w.amira, deleted=False)

    with pytest.raises(BatchStudentTakenError):
        service.restore(str(w.t1), str(first))

    assert _row(sm, first).deleted_at is not None  # still deleted
    assert _row(sm, second).student_id == w.amira  # not displaced
    assert [a.id for a in _attempts_of(sm, w.amira, deleted=False)] == [theirs.id]
    assert _history_len(sm, w.amira) == 1


def test_a_student_who_deleted_their_attempt_does_not_get_it_back(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    attempt_id = repo.sync_released_attempt(paper, attempts)
    with sm.begin() as session:
        session.execute(
            sa.update(Attempt).where(Attempt.id == attempt_id).values(deleted_at=func.now())
        )
    assert repo.sync_released_attempt(paper, attempts) is None
    assert _history_len(sm, w.amira) == 0
    assert len(_attempts_of(sm, w.amira)) == 1


# -- 12: no money, no notices --------------------------------------------------------


def test_a_release_writes_no_credit_usage_receipt_notification_or_outbox_row(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    repo = repo_for(sm)
    paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
    before = _money_and_notice_counts(sm)
    assert repo.sync_released_attempt(paper, attempts) is not None
    repo.set_student(paper, actor_id=w.t1, student_id=w.omar)
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    service = TeacherPaperDeletionService(sm)
    service.delete(str(w.t1), str(paper))
    service.restore(str(w.t1), str(paper))
    repo.record_match(paper, MatchOutcome("weak", None, (), 0.0, 0.0))
    assert _money_and_notice_counts(sm) == before


# -- lock order ------------------------------------------------------------------------


def _paper_is_unlocked(sm: sessionmaker[Session], paper: uuid.UUID) -> bool:
    with sm() as probe:
        try:
            probe.execute(
                sa.text("SELECT id FROM teacher_papers WHERE id = :p FOR UPDATE NOWAIT"),
                {"p": paper},
            )
        except OperationalError:
            return False
        return True


@pytest.mark.parametrize(
    "op", ["sync", "finish", "delete", "restore", "set_student", "record_match"]
)
def test_every_released_attempt_writer_locks_the_batch_before_the_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,
    op: str,
) -> None:
    sm = pg_sessionmaker
    w: World = seed_world(sm)
    repo = repo_for(sm)
    batch = _batch(sm, w.t1, released=True)
    paper = _paper(sm, w.t1, batch, student=w.amira)
    assert repo.sync_released_attempt(paper, attempts) is not None
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper).values(link_state="auto")
        )
    service = TeacherPaperDeletionService(sm)
    if op == "restore":
        service.delete(str(w.t1), str(paper))
    actions = {
        "sync": lambda: repo.sync_released_attempt(paper, attempts),
        "finish": lambda: repo.finish(paper, _report(), run_token=repo.run_token(paper)),
        "delete": lambda: service.delete(str(w.t1), str(paper)),
        "restore": lambda: service.restore(str(w.t1), str(paper)),
        "set_student": lambda: repo.set_student(paper, actor_id=w.t1, student_id=w.omar),
        "record_match": lambda: repo.record_match(
            paper, MatchOutcome("weak", None, ((w.amira, 0.9),), 0.9, 0.0)
        ),
    }
    errors: list[BaseException] = []

    def run() -> None:
        try:
            actions[op]()
        except BaseException as exc:
            errors.append(exc)

    with sm.begin() as holder:
        holder.execute(
            select(TeacherUploadBatch.id).where(TeacherUploadBatch.id == batch).with_for_update()
        )
        worker = threading.Thread(target=run)
        worker.start()
        waited = wait_for_lock_waiters(sm, 1)
        unlocked = _paper_is_unlocked(sm, paper)
    worker.join(timeout=20)
    assert waited, "the writer never waited on the batch row"
    assert unlocked, "the writer took the paper row before the batch row"
    assert not worker.is_alive()
    assert errors == []
