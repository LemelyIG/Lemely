"""A retired released attempt withdraws its own open review items; reinstating it reopens them.

The items are the ones the student opens after release (a challenge, unjudged evidence). Items a
teacher already settled, items withdrawn for another reason, and the teacher's console items are
never touched, and nothing is reopened that this retirement did not withdraw.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.deletion_repo import TeacherPaperDeletionService
from lemely.db.models.attempts import QuestionResult
from lemely.db.models.enums import ReviewReason, ReviewStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.paper_result_repo import PaperResultService
from lemely.db.session import INCLUDE_DELETED
from tests.cover_link_fixtures import World, repo_for, seed_world
from tests.marking_fixtures import pg_sessionmaker  # noqa: F401
from tests.test_released_attempt import (
    _attempts_of,
    _batch,
    _paper,
    _report_scoring,
    _row,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

EARLIER = datetime(2026, 1, 1, tzinfo=UTC)


def _qr(sm: sessionmaker[Session], attempt: uuid.UUID, question: str) -> uuid.UUID:
    with sm() as session:
        return session.scalars(
            select(QuestionResult.id).where(
                QuestionResult.attempt_id == attempt, QuestionResult.question_id == question
            )
        ).one()


def _item(
    sm: sessionmaker[Session],
    attempt: uuid.UUID,
    question: str,
    reason: ReviewReason,
    status: ReviewStatus = ReviewStatus.open,
    **fields: object,
) -> uuid.UUID:
    item = ReviewQueueItem(
        attempt_id=attempt,
        question_result_id=_qr(sm, attempt, question),
        reason=reason,
        status=status,
        **fields,
    )
    with sm.begin() as session:
        session.add(item)
    return item.id


class _Seeded:
    def __init__(self, sm: sessionmaker[Session], w: World) -> None:
        self.sm = sm
        self.w = w
        self.repo = repo_for(sm)
        self.paper = _paper(sm, w.t1, _batch(sm, w.t1, released=True), student=w.amira)
        attempt = self.repo.sync_released_attempt(self.paper, AttemptRepository(sm))
        assert attempt is not None
        self.attempt = attempt
        self.challenge = _item(
            sm, attempt, "2", ReviewReason.student_challenge, assigned_teacher_id=w.t1
        )
        self.unjudged = _item(sm, attempt, "1", ReviewReason.student_evidence_unjudged)
        self.resolved = _item(
            sm,
            attempt,
            "2",
            ReviewReason.low_confidence,
            ReviewStatus.resolved,
            resolved_by=w.t1,
            resolved_at=EARLIER,
        )
        self.other_reason = _item(
            sm,
            attempt,
            "1",
            ReviewReason.student_challenge,
            ReviewStatus.withdrawn,
            withdrawn_at=EARLIER,
        )
        self.console_open = self._console(ReviewStatus.open)
        self.console_closed = self._console(ReviewStatus.dismissed)

    def _console(self, status: ReviewStatus) -> uuid.UUID:
        item = ReviewQueueItem(
            teacher_paper_id=self.paper,
            question_id="2",
            reason=ReviewReason.low_confidence
            if status is ReviewStatus.open
            else ReviewReason.random_audit,
            status=status,
        )
        with self.sm.begin() as session:
            session.add(item)
        return item.id

    def status(self, item: uuid.UUID) -> ReviewStatus:
        return self.row(item).status

    def row(self, item: uuid.UUID) -> ReviewQueueItem:
        with self.sm() as session:
            return session.scalars(
                select(ReviewQueueItem)
                .where(ReviewQueueItem.id == item)
                .execution_options(**{INCLUDE_DELETED: True})
            ).one()

    def retire(self, path: str) -> None:
        w = self.w
        if path == "regrade":
            self.repo.claim_run(self.paper)
            self.repo.finish(
                self.paper, _report_scoring(0), run_token=self.repo.run_token(self.paper)
            )
        elif path == "unlink":
            self.repo.set_student(self.paper, actor_id=w.t1, student_id=None)
        elif path == "relink":
            self.repo.set_student(self.paper, actor_id=w.t1, student_id=w.omar)
        elif path == "delete":
            TeacherPaperDeletionService(self.sm).delete(str(w.t1), str(self.paper))
        else:
            raise AssertionError(path)

    def assert_withdrawn_for_this_retirement(self) -> None:
        for item in (self.challenge, self.unjudged):
            row = self.row(item)
            assert row.status is ReviewStatus.withdrawn
            assert row.withdrawn_at is not None
        assert self.row(self.challenge).withdrawn_at == self.row(self.unjudged).withdrawn_at
        resolved = self.row(self.resolved)
        assert resolved.status is ReviewStatus.resolved
        assert resolved.resolved_by == self.w.t1
        assert resolved.withdrawn_at is None
        other = self.row(self.other_reason)
        assert other.status is ReviewStatus.withdrawn
        assert other.withdrawn_at == EARLIER


@pytest.mark.parametrize("path", ["regrade", "unlink", "relink", "delete"])
def test_retiring_a_released_attempt_withdraws_only_its_open_items(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    path: str,
) -> None:
    sm = pg_sessionmaker
    seeded = _Seeded(sm, seed_world(sm))

    seeded.retire(path)

    assert [a.id for a in _attempts_of(sm, seeded.w.amira, deleted=False)] != [seeded.attempt]
    seeded.assert_withdrawn_for_this_retirement()
    assert seeded.status(seeded.console_closed) is ReviewStatus.dismissed
    if path in {"unlink", "relink"}:  # a run recreates, and a delete withdraws, console rows
        assert seeded.status(seeded.console_open) is ReviewStatus.open


def test_restoring_the_paper_reopens_exactly_the_items_the_delete_withdrew(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    seeded = _Seeded(sm, seed_world(sm))

    seeded.retire("delete")
    TeacherPaperDeletionService(sm).restore(str(seeded.w.t1), str(seeded.paper))

    assert [a.id for a in _attempts_of(sm, seeded.w.amira, deleted=False)] == [seeded.attempt]
    for item in (seeded.challenge, seeded.unjudged):
        row = seeded.row(item)
        assert row.status is ReviewStatus.open
        assert row.withdrawn_at is None
    assert seeded.status(seeded.resolved) is ReviewStatus.resolved
    other = seeded.row(seeded.other_reason)
    assert (other.status, other.withdrawn_at) == (ReviewStatus.withdrawn, EARLIER)
    assert seeded.status(seeded.console_open) is ReviewStatus.open
    assert seeded.status(seeded.console_closed) is ReviewStatus.dismissed


def test_an_item_a_teacher_resolved_before_the_retire_stays_resolved_after_the_restore(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    seeded = _Seeded(sm, seed_world(sm))
    with sm.begin() as session:
        session.execute(
            sa.update(ReviewQueueItem)
            .where(ReviewQueueItem.id == seeded.challenge)
            .values(status=ReviewStatus.resolved, resolved_by=seeded.w.t1, resolved_at=EARLIER)
        )

    seeded.retire("delete")
    assert seeded.status(seeded.challenge) is ReviewStatus.resolved
    TeacherPaperDeletionService(sm).restore(str(seeded.w.t1), str(seeded.paper))

    assert seeded.status(seeded.challenge) is ReviewStatus.resolved
    assert seeded.status(seeded.unjudged) is ReviewStatus.open


def test_a_reinstate_leaves_items_withdrawn_at_another_instant_closed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    seeded = _Seeded(sm, seed_world(sm))
    seeded.retire("delete")
    later = datetime.now(UTC) + timedelta(seconds=5)
    with sm.begin() as session:
        session.execute(
            sa.update(ReviewQueueItem)
            .where(ReviewQueueItem.id == seeded.unjudged)
            .values(withdrawn_at=later)
        )

    TeacherPaperDeletionService(sm).restore(str(seeded.w.t1), str(seeded.paper))

    assert seeded.status(seeded.challenge) is ReviewStatus.open
    assert seeded.status(seeded.unjudged) is ReviewStatus.withdrawn


def test_after_a_regrade_the_student_can_challenge_the_new_result_again(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    seeded = _Seeded(sm, w)
    seeded.retire("regrade")
    [new] = [a.id for a in _attempts_of(sm, w.amira, deleted=False)]
    assert new != seeded.attempt

    PaperResultService(sm).send_challenge(
        w.amira,
        new,
        _qr(sm, new, "2"),
        reason="I wrote the unit and the method, so the second mark is mine. " * 3,
        compared_with_scheme=True,
    )

    with sm() as session:
        opened = session.scalars(
            select(ReviewQueueItem).where(
                ReviewQueueItem.attempt_id == new,
                ReviewQueueItem.reason == ReviewReason.student_challenge,
                ReviewQueueItem.status == ReviewStatus.open,
            )
        ).all()
    assert len(opened) == 1
    assert _row(sm, seeded.paper).result_attempt_id == new
