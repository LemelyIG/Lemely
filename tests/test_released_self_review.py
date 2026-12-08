"""Self-review on a released teacher paper: an integrity-flagged question is closed to the student.

A released attempt carries no copied review rows, so the student's copy of a plagiarism-flagged
question looks like an ordinary low-marker-confidence one and would let the student self-mark it
with no evidence. The fact is read from the stored report of the teacher paper behind the attempt.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import ReviewStatus, SessionMonth, UploadStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.thresholds import ComponentThreshold
from lemely.db.self_review_repo import SelfReviewNotFoundError, SelfReviewService
from lemely.db.teacher_paper_repo import _stored_report
from lemely.io.grade_boundaries import GradeBoundaryStore, invalidate_reference_cache
from scripts.e2e_fixtures import BOUNDARY_FIXTURE_ROWS
from tests.cover_link_fixtures import World, repo_for, seed_world
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper  # noqa: F401
from tests.test_released_attempt import RUN_STARTED, _batch
from tests.test_self_review_repo import (
    _INTEGRITY_ONLY_REASON,
    _all_earned,
    _low,
    _qr_id,
    _question,
    _report,
    _scheme,
    _seed_attempt,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

FLAGGED = "1"
OTHER = "2"


@pytest.fixture(autouse=True)
def _boundaries(pg_sessionmaker: sessionmaker[Session]) -> Iterator[None]:  # noqa: F811
    """Grade boundaries in this test's own database, not the ambient one."""
    with pg_sessionmaker.begin() as session:
        session.add_all(
            ComponentThreshold(
                subject_code=subject,
                session_month=SessionMonth.may_june,
                session_year=year,
                paper_number=paper,
                paper_variant=1,
                max_mark=max_mark,
                thresholds=thresholds,
                verified=True,
                source_url=source_url,
            )
            for subject, year, paper, max_mark, thresholds, source_url in BOUNDARY_FIXTURE_ROWS
        )
    invalidate_reference_cache()
    yield
    invalidate_reference_cache()


def _flagged_question() -> object:
    return _question(
        FLAGGED,
        matched=["p1"],
        maximum=2,
        needs_review=True,
        plagiarism_flagged=True,
        review_reason=_INTEGRITY_ONLY_REASON,
    )


def _released_copy(
    sm: sessionmaker[Session], w: World, *, flagged: bool = True, doubt: bool = False
) -> tuple[uuid.UUID, uuid.UUID]:
    """A released, linked teacher paper and the student's copy of it: ``(paper, attempt)``.

    ``doubt`` also gives the flagged question a binding doubt in its reason.
    """
    first = _flagged_question() if flagged else _question(FLAGGED, matched=["p1"], maximum=2)
    if doubt:
        first = first.model_copy(  # type: ignore[attr-defined]
            update={"review_reason": f"{_INTEGRITY_ONLY_REASON} | binding unverified: check"}
        )
    report = _report([first, _low(OTHER)])  # type: ignore[list-item]
    paper = seed_teacher_paper(
        sm,
        w.t1,
        batch_id=_batch(sm, w.t1, released=True),
        student_id=w.amira,
        status=UploadStatus.complete,
        link_state="confirmed",
        report_json=_stored_report(report),
        mark_scheme_json=_scheme().model_dump(mode="json"),
        run_started_at=RUN_STARTED,
    )
    attempt = repo_for(sm).sync_released_attempt(paper, AttemptRepository(sm))
    assert attempt is not None
    return paper, attempt


def _service(sm: sessionmaker[Session]) -> SelfReviewService:
    return SelfReviewService(sm, judge=None, boundary_store=GradeBoundaryStore(sm))


def _offered(sm: sessionmaker[Session], student: uuid.UUID, attempt: uuid.UUID) -> dict[str, bool]:
    return {q.question_id: q.self_reviewable for q in _service(sm).list_questions(student, attempt)}


def _marks(sm: sessionmaker[Session], attempt: uuid.UUID) -> tuple[int, int]:
    with sm() as session:
        row = session.get(Attempt, attempt)
        assert row is not None
        selfmarked = session.scalars(
            select(sa.func.count())
            .select_from(QuestionResult)
            .where(
                QuestionResult.attempt_id == attempt,
                QuestionResult.student_selfmarked_at.isnot(None),
            )
        ).one()
        return row.awarded_marks, selfmarked


def _refused(sm: sessionmaker[Session], student: uuid.UUID, attempt: uuid.UUID) -> None:
    qr = _qr_id(sm, attempt, FLAGGED)
    for call in (
        lambda: _service(sm).get(student, attempt, qr),
        lambda: _service(sm).submit(student, attempt, qr, _all_earned(["p1", "p2"])),
    ):
        try:
            call()
        except SelfReviewNotFoundError as exc:
            assert "integrity" not in str(exc).lower()
            assert "plagiar" not in str(exc).lower()
        else:
            raise AssertionError("a flagged released question must not be open for self-review")


def test_a_flagged_question_on_a_released_paper_is_closed_and_the_mark_is_unchanged(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _paper, attempt = _released_copy(sm, w)
    before = _marks(sm, attempt)

    _refused(sm, w.amira, attempt)

    assert _marks(sm, attempt) == before
    assert before[1] == 0


def test_the_student_view_does_not_offer_the_flagged_question_but_offers_the_rest(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _paper, attempt = _released_copy(sm, w)

    offered = _offered(sm, w.amira, attempt)

    assert offered[FLAGGED] is False
    assert offered[OTHER] is True
    qr = _qr_id(sm, attempt, OTHER)
    assert _service(sm).get(w.amira, attempt, qr).evidence_required is False


def test_an_unflagged_question_on_a_released_paper_is_still_offered(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _paper, attempt = _released_copy(sm, w, flagged=False)

    assert _offered(sm, w.amira, attempt) == {FLAGGED: True, OTHER: True}


def test_a_student_upload_with_the_same_flag_behaves_as_before(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    attempt = _seed_attempt(sm, w.amira, [_flagged_question(), _low(OTHER)])  # type: ignore[list-item]

    assert _offered(sm, w.amira, attempt) == {FLAGGED: True, OTHER: True}
    view = _service(sm).get(w.amira, attempt, _qr_id(sm, attempt, FLAGGED))
    assert view.evidence_required is True


def test_the_question_stays_closed_while_a_rerun_is_in_progress(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, attempt = _released_copy(sm, w)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(status=UploadStatus.processing)
        )
    assert repo_for(sm).sync_released_attempt(paper, AttemptRepository(sm)) == attempt

    assert _offered(sm, w.amira, attempt)[FLAGGED] is False
    _refused(sm, w.amira, attempt)


def test_the_question_stays_closed_after_a_failed_rerun_keeps_the_last_result(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, attempt = _released_copy(sm, w)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(status=UploadStatus.failed, error="boom")
        )
    assert repo_for(sm).sync_released_attempt(paper, AttemptRepository(sm)) == attempt

    assert _offered(sm, w.amira, attempt)[FLAGGED] is False
    _refused(sm, w.amira, attempt)


def test_a_teacher_dismissing_or_losing_the_console_row_does_not_reopen_the_question(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = seed_teacher_paper(
        sm,
        w.t1,
        batch_id=_batch(sm, w.t1, released=True),
        student_id=w.amira,
        status=UploadStatus.processing,
        link_state="confirmed",
        mark_scheme_json=_scheme().model_dump(mode="json"),
        run_started_at=RUN_STARTED,
    )
    repo = repo_for(sm)
    repo.finish(paper, _report([_flagged_question(), _low(OTHER)]), run_token=repo.run_token(paper))  # type: ignore[list-item]
    with sm() as session:
        attempt = session.scalars(
            select(TeacherPaper.result_attempt_id).where(TeacherPaper.id == paper)
        ).one()
        rows = session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.teacher_paper_id == paper)
        ).all()
    assert attempt is not None
    assert rows, "finish queues the flagged question for the teacher"

    with sm.begin() as session:
        session.execute(
            sa.update(ReviewQueueItem)
            .where(ReviewQueueItem.teacher_paper_id == paper)
            .values(status=ReviewStatus.dismissed)
        )
    assert _offered(sm, w.amira, attempt)[FLAGGED] is False

    with sm.begin() as session:
        session.execute(sa.delete(ReviewQueueItem).where(ReviewQueueItem.teacher_paper_id == paper))
    assert _offered(sm, w.amira, attempt)[FLAGGED] is False
    _refused(sm, w.amira, attempt)


def test_a_rerun_that_no_longer_flags_the_question_opens_it_on_the_new_result(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, _old = _released_copy(sm, w)

    repo_for(sm).finish(
        paper,
        _report([_question(FLAGGED, matched=["p1"], maximum=2), _low(OTHER)]),
        run_token=repo_for(sm).run_token(paper),
    )
    with sm() as session:
        new = session.scalars(
            select(TeacherPaper.result_attempt_id).where(TeacherPaper.id == paper)
        ).one()
    assert new is not None

    assert _offered(sm, w.amira, new) == {FLAGGED: True, OTHER: True}


def test_a_released_copy_whose_paper_cannot_be_read_is_closed_everywhere(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper, attempt = _released_copy(sm, w)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper).values(report_json={"bad": 1})
        )

    assert _offered(sm, w.amira, attempt) == {FLAGGED: False, OTHER: False}
    _refused(sm, w.amira, attempt)


def test_a_flagged_question_that_also_has_a_binding_doubt_stays_closed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _paper, attempt = _released_copy(sm, w, doubt=True)

    assert _offered(sm, w.amira, attempt)[FLAGGED] is False
    _refused(sm, w.amira, attempt)
