"""A restore that cannot write the student's copy keeps a retryable reference to the retired one.

PR #385 review item (deletion_repo.py, restore fallback): when reinstating a released copy keeps
failing, the restore brings the paper back and clears ``result_attempt_id``. The original attempt
stayed retired and the retry wrote a new one from the stored report, so the student's overrides,
reviews and open items on the old attempt were lost. The fix persists the retired attempt in
``teacher_papers.retired_attempt_id`` (migration 0075). A retry reinstates exactly that attempt
while the student and the stored report are unchanged. A changed student, a finished run or an
unlink leaves it retired and drops the reference.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from structlog.testing import capture_logs

from lemely.db import deletion_repo as deletion_module
from lemely.db import released_attempt as released_attempt_module
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.deletion_repo import TeacherPaperDeletionService
from lemely.db.models.attempts import Attempt
from lemely.db.models.enums import ReviewReason, ReviewStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.session import INCLUDE_DELETED
from tests.marking_fixtures import pg_sessionmaker  # noqa: F401
from tests.test_released_attempt import (  # noqa: F401
    _attempts_of,
    _report_scoring,
    _row,
    attempts,
)
from tests.test_released_attempt_guards import (
    _abort_calls,
    _released_with_old_result,
    _sql_error_once,
    _store,
)
from tests.test_released_attempt_items import _item

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _live(sm: sessionmaker[Session], student: uuid.UUID) -> list[uuid.UUID]:
    return [a.id for a in _attempts_of(sm, student, deleted=False)]


def _item_status(sm: sessionmaker[Session], item: uuid.UUID) -> ReviewStatus:
    with sm() as session:
        return session.scalars(
            sa.select(ReviewQueueItem.status).where(ReviewQueueItem.id == item)
        ).one()


class _Deferred:
    """A released paper whose delete retired its copy and whose restore could not reinstate it."""

    def __init__(
        self,
        sm: sessionmaker[Session],
        attempts: AttemptRepository,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
        *,
        how: str = "deadlock",
    ) -> None:
        self.sm = sm
        self.attempts = attempts
        self.teacher, self.student, self.repo, self.paper = _released_with_old_result(sm, attempts)
        old = _row(sm, self.paper).result_attempt_id
        assert old is not None
        self.old = old
        # The student opened a challenge on the copy before it was deleted.
        self.challenge = _item(sm, old, "2", ReviewReason.student_challenge)
        self.service = TeacherPaperDeletionService(sm)
        self.service.delete(str(self.teacher), str(self.paper))
        assert _item_status(sm, self.challenge) is ReviewStatus.withdrawn
        if how == "deadlock":
            _abort_calls(
                monkeypatch,
                "reinstate_attempt",
                deletion_module,
                released_attempt_module,
                times=99,
            )
        else:
            _sql_error_once(monkeypatch, "reinstate_attempt", deadlock=False)
        with capture_logs() as logs:
            self.service.restore(str(self.teacher), str(self.paper))
        assert [e["paper_id"] for e in logs if e["event"] == "released_attempt_sync_failed"] == [
            str(self.paper)
        ]
        monkeypatch.undo()

    @property
    def row(self) -> TeacherPaper:
        return _row(self.sm, self.paper)

    def retry(self) -> uuid.UUID | None:
        return self.repo.sync_released_attempt(self.paper, self.attempts)


@pytest.mark.parametrize("how", ["deadlock", "sql"])
def test_the_retry_after_a_deferred_restore_reinstates_the_original_copy(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch, how=how)
    assert d.row.deleted_at is None
    assert _live(sm, d.student) == []

    assert d.retry() == d.old

    assert _live(sm, d.student) == [d.old]
    assert _item_status(sm, d.challenge) is ReviewStatus.open  # the student's own item is back
    row = d.row
    assert row.result_attempt_id == d.old
    assert row.retired_attempt_id is None  # spent: nothing is left to retry


@pytest.mark.parametrize("how", ["deadlock", "sql"])
def test_a_deferred_restore_keeps_the_reference_and_clears_the_pointer(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    d = _Deferred(pg_sessionmaker, attempts, monkeypatch, how=how)
    row = d.row
    assert row.result_attempt_id is None  # the student sees nothing meanwhile
    assert row.retired_attempt_id == d.old


def test_retry_reinstates_the_last_result_during_an_unfinished_regrade(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)
    assert d.repo.claim_run(d.paper)
    assert d.retry() == d.old
    assert _live(sm, d.student) == [d.old]


def test_a_second_retry_after_the_reinstate_writes_nothing_new(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)
    assert d.retry() == d.old
    assert d.retry() == d.old
    assert len(_attempts_of(sm, d.student)) == 1


def test_a_changed_student_leaves_the_original_copy_retired_and_drops_the_reference(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)
    other = _another_student(sm, d)
    d.repo.set_student(d.paper, actor_id=d.teacher, student_id=other)

    assert _live(sm, d.student) == []  # the first student's copy stays retired
    assert len(_live(sm, other)) == 1
    assert d.row.retired_attempt_id is None
    assert _item_status(sm, d.challenge) is ReviewStatus.withdrawn


def _another_student(sm: sessionmaker[Session], d: _Deferred) -> uuid.UUID:
    """A student of the teacher's other than the paper's, from the seeded world."""
    with sm() as session:
        rows = session.execute(
            sa.select(ClassEnrollment.student_id)
            .join(SchoolClass, SchoolClass.id == ClassEnrollment.class_id)
            .where(SchoolClass.teacher_id == d.teacher, ClassEnrollment.student_id != d.student)
        ).scalars()
        return next(iter(rows))


def test_a_returning_student_does_not_get_the_old_copy_back_once_it_was_dropped(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)
    other = _another_student(sm, d)
    d.repo.set_student(d.paper, actor_id=d.teacher, student_id=other)
    d.repo.set_student(d.paper, actor_id=d.teacher, student_id=d.student)

    live = _live(sm, d.student)
    assert len(live) == 1
    assert live != [d.old]
    assert _item_status(sm, d.challenge) is ReviewStatus.withdrawn


def test_a_report_changed_by_an_old_revision_does_not_reinstate_stale_marks(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)
    _store(sm, d.paper, _report_scoring(2))  # old code did not know about the reference
    new = d.retry()
    assert new is not None and new != d.old
    assert [a.awarded_marks for a in _attempts_of(sm, d.student, deleted=False)] == [3]
    assert _item_status(sm, d.challenge) is ReviewStatus.withdrawn


def test_a_finished_run_leaves_the_original_copy_retired_and_shows_the_new_marks(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)

    d.repo.finish(d.paper, _report_scoring(2), run_token=d.repo.run_token(d.paper))

    (new,) = _attempts_of(sm, d.student, deleted=False)
    assert new.id != d.old
    assert new.awarded_marks == 3
    assert d.row.retired_attempt_id is None
    assert d.row.result_attempt_id == new.id
    assert _item_status(sm, d.challenge) is ReviewStatus.withdrawn


def test_declining_the_link_drops_the_reference(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)
    d.repo.set_student(d.paper, actor_id=d.teacher, student_id=None)

    assert d.row.retired_attempt_id is None
    assert _live(sm, d.student) == []
    assert d.retry() is None
    assert _live(sm, d.student) == []


def test_a_reference_to_a_purged_copy_is_dropped_and_the_copy_is_written_again(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    d = _Deferred(sm, attempts, monkeypatch)
    with sm.begin() as session:
        session.execute(sa.text("SET LOCAL session_replication_role = replica"))
        session.execute(sa.delete(Attempt).where(Attempt.id == d.old))

    written = d.retry()

    assert written is not None
    assert written != d.old
    assert _live(sm, d.student) == [written]
    assert d.row.retired_attempt_id is None


def test_a_copy_the_student_deleted_themselves_is_not_kept_for_the_retry(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a retirement made by the paper's own delete is kept: the student's choice stands."""
    sm = pg_sessionmaker
    teacher, student, repo, paper = _released_with_old_result(sm, attempts)
    old = _row(sm, paper).result_attempt_id
    assert old is not None
    with sm.begin() as session:
        session.execute(
            sa.update(Attempt).where(Attempt.id == old).values(deleted_at=sa.func.now())
        )
    service = TeacherPaperDeletionService(sm)
    service.delete(str(teacher), str(paper))
    _abort_calls(
        monkeypatch, "reinstate_attempt", deletion_module, released_attempt_module, times=99
    )
    service.restore(str(teacher), str(paper))
    monkeypatch.undo()

    assert _row(sm, paper).retired_attempt_id is None
    with sm() as session:
        kept = session.scalars(
            sa.select(Attempt.deleted_at)
            .where(Attempt.id == old)
            .execution_options(**{INCLUDE_DELETED: True})
        ).one()
    assert kept is not None


def test_a_restore_that_works_leaves_no_reference(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    teacher, student, _, paper = _released_with_old_result(sm, attempts)
    old = _row(sm, paper).result_attempt_id
    service = TeacherPaperDeletionService(sm)
    service.delete(str(teacher), str(paper))
    service.restore(str(teacher), str(paper))

    assert _live(sm, student) == [old]
    assert _row(sm, paper).retired_attempt_id is None


def test_a_finish_that_cannot_write_its_copy_keeps_no_reference(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    attempts: AttemptRepository,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The report changed, so the old copy is no longer the one a retry would reinstate."""
    sm = pg_sessionmaker
    _, student, repo, paper = _released_with_old_result(sm, attempts)
    real = AttemptRepository._persist_in

    def broken(self: AttemptRepository, session: Session, **kw: object) -> uuid.UUID:
        real(self, session, **kw)  # type: ignore[arg-type]
        raise RuntimeError("database fault")

    monkeypatch.setattr(AttemptRepository, "_persist_in", broken)
    repo.finish(paper, _report_scoring(2), run_token=repo.run_token(paper))
    monkeypatch.undo()

    row = _row(sm, paper)
    assert row.result_attempt_id is None
    assert row.retired_attempt_id is None
    assert repo.sync_released_attempt(paper, attempts) is not None
    assert [a.awarded_marks for a in _attempts_of(sm, student, deleted=False)] == [3]
