"""A released copy keeps integrity wording out of self-review and the review queue, paper or not.

Two rules, both for the student's copy of a released teacher paper:

* A flagged question is closed to self-review while the paper exists (its stored report says so)
  and after the marking teacher's account is purged and the paper cascades away (the copy's own
  stored reason says so).
* A student's challenge on the copy reaches every teacher who rosters the student without the
  integrity wording ("plagiarism (score 0.94)"), in the queue list, its search and the detail.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import select

from lemely.core.schemas import has_integrity_finding, student_safe_review_reason
from lemely.db.attempt_repo import (
    AttemptRepository,
    self_review_withheld,
    self_review_withheld_ids,
)
from lemely.db.class_repo import ClassService
from lemely.db.models.attempts import QuestionResult
from lemely.db.models.enums import ReviewReason, ReviewStatus, UploadStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.users import User
from lemely.db.review_repo import ReviewService
from lemely.db.teacher_paper_repo import _stored_report
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.web.deps import get_review_service
from tests.cover_link_fixtures import repo_for, seed_world
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper, seed_upload  # noqa: F401
from tests.test_released_attempt import RUN_STARTED, _batch
from tests.test_released_self_review import (  # noqa: F401
    FLAGGED,
    OTHER,
    _boundaries,
    _flagged_question,
    _offered,
    _refused,
    _released_copy,
)
from tests.test_self_review_repo import _low, _question, _report, _scheme
from tests.test_web_student_paper_reason import (
    OTHER_REASON,
    _as,
    _questions,
    _teach_amira_too,
)
from tests.test_web_student_paper_reason import _released_copy as _released_copy_two_flagged
from tests.test_web_student_paper_reason import client as teacher_client  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture
def review_client(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    teacher_client: TestClient,  # noqa: F811
) -> Iterator[TestClient]:
    sm = pg_sessionmaker
    teacher_client.app.dependency_overrides[get_review_service] = lambda: ReviewService(  # type: ignore[union-attr]
        sm, ClassService(sm), GradeBoundaryStore(sm)
    )
    yield teacher_client


def _purge(sm: sessionmaker[Session], teacher: uuid.UUID) -> None:
    """Delete the marking teacher's users row: the real cascade removes their papers.

    The teacher's classes go first, as the purge does: a class restricts its teacher's delete.
    """
    with sm.begin() as session:
        classes = select(SchoolClass.id).where(SchoolClass.teacher_id == teacher)
        session.execute(sa.delete(ClassEnrollment).where(ClassEnrollment.class_id.in_(classes)))
        session.execute(sa.delete(SchoolClass).where(SchoolClass.teacher_id == teacher))
        session.execute(sa.delete(User).where(User.id == teacher))


def _paper_rows(sm: sessionmaker[Session]) -> int:
    with sm() as session:
        return session.scalar(select(sa.func.count()).select_from(TeacherPaper)) or 0


def _challenge(sm: sessionmaker[Session], attempt: uuid.UUID, question: str) -> uuid.UUID:
    with sm() as session:
        qr_id = session.scalars(
            select(QuestionResult.id).where(
                QuestionResult.attempt_id == attempt, QuestionResult.question_id == question
            )
        ).one()
    item = ReviewQueueItem(
        attempt_id=attempt,
        question_result_id=qr_id,
        reason=ReviewReason.student_challenge,
        status=ReviewStatus.open,
    )
    with sm.begin() as session:
        session.add(item)
    return item.id


# -- SI1: the paper is gone ----------------------------------------------------------------------


def test_a_flagged_question_stays_closed_after_the_marking_teacher_is_purged(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _paper, attempt = _released_copy(sm, w)
    _purge(sm, w.t1)
    assert _paper_rows(sm) == 0, "the purge cascades the paper away"

    assert _offered(sm, w.amira, attempt) == {FLAGGED: False, OTHER: True}
    _refused(sm, w.amira, attempt)


def test_a_mixed_reason_stays_closed_after_a_purge(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _paper, attempt = _released_copy(sm, w, doubt=True)
    _purge(sm, w.t1)

    assert _offered(sm, w.amira, attempt)[FLAGGED] is False
    _refused(sm, w.amira, attempt)


@pytest.mark.parametrize("purged", [False, True])
def test_a_repeated_question_id_is_closed_alike_in_the_list_and_the_submit(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    purged: bool,
) -> None:
    """A paper may repeat a question id. Flagged once, both rows are closed, paper or not."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    report = _report(
        [_flagged_question(), _question(FLAGGED, matched=["p1"], maximum=2), _low(OTHER)]  # type: ignore[list-item]
    )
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
    if purged:
        _purge(sm, w.t1)
        assert _paper_rows(sm) == 0

    with sm() as session:
        twins = list(
            session.scalars(
                select(QuestionResult).where(
                    QuestionResult.attempt_id == attempt, QuestionResult.question_id == FLAGGED
                )
            )
        )
        assert len(twins) == 2
        listed = self_review_withheld_ids(session, attempt)
        for twin in twins:
            assert twin.id in listed, "the list offers a question the submit refuses"
            assert self_review_withheld(twin)


def test_an_unflagged_copy_is_still_offered_after_a_purge(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _paper, attempt = _released_copy(sm, w, flagged=False)
    _purge(sm, w.t1)

    assert _offered(sm, w.amira, attempt) == {FLAGGED: True, OTHER: True}


def test_an_upload_less_attempt_without_integrity_wording_is_unchanged(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    attempt = AttemptRepository(sm).persist_correction(
        user_id=str(w.amira),
        report=_report([_low(FLAGGED), _low(OTHER)]),
        mark_scheme=_scheme(),
    )

    assert _offered(sm, w.amira, attempt) == {FLAGGED: True, OTHER: True}


def test_a_flagged_question_of_a_students_own_upload_is_unchanged(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    upload = seed_upload(sm, w.amira, status=UploadStatus.complete)
    flagged = _question(
        FLAGGED,
        matched=["p1"],
        maximum=2,
        needs_review=True,
        plagiarism_flagged=True,
        review_reason="plagiarism (score 0.94)",
    )
    attempt = AttemptRepository(sm).persist_correction(
        user_id=str(w.amira),
        report=_report([flagged, _low(OTHER)]),  # type: ignore[list-item]
        upload_id=upload,
        mark_scheme=_scheme(),
    )

    assert _offered(sm, w.amira, attempt) == {FLAGGED: True, OTHER: True}


# -- SI3: a challenge on the copy shows no integrity wording to any teacher ----------------------


@pytest.mark.parametrize(
    ("viewer", "purged"),
    [("marking_teacher", False), ("other_teacher", False), ("other_teacher", True)],
)
def test_a_challenge_on_a_released_copy_shows_no_integrity_wording_in_the_queue(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    review_client: TestClient,
    viewer: str,
    purged: bool,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _teach_amira_too(sm, w)
    attempt = _released_copy_two_flagged(sm, w)
    plain = _challenge(sm, attempt, "1")
    mixed = _challenge(sm, attempt, "2")
    if purged:
        _purge(sm, w.t1)
    _as(review_client, w.t1 if viewer == "marking_teacher" else w.t2)

    listing = review_client.get("/api/teacher/review")
    assert listing.status_code == 200, listing.text
    assert listing.json()["items"], "the challenges are visible to this teacher"
    assert "plagiar" not in listing.text.lower()
    assert "0.94" not in listing.text
    for item in (plain, mixed):
        detail = review_client.get(f"/api/teacher/review/{item}")
        assert detail.status_code == 200, detail.text
        assert "plagiar" not in detail.text.lower()
        assert "0.94" not in detail.text
    by_id = {i["itemId"]: i for i in listing.json()["items"]}
    assert by_id[str(plain)]["reviewReason"] is None
    assert by_id[str(mixed)]["reviewReason"] == OTHER_REASON
    assert review_client.get(f"/api/teacher/review/{mixed}").json()["reviewReason"] == OTHER_REASON


def test_the_queue_search_cannot_find_the_integrity_wording_on_a_released_copy(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    review_client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    attempt = _released_copy_two_flagged(sm, w)
    _challenge(sm, attempt, "1")
    _challenge(sm, attempt, "2")
    _as(review_client, w.t1)

    for query in ("plagiarism", "0.94"):
        result = review_client.get("/api/teacher/review", params={"q": query}).json()
        assert result["items"] == []
        assert result["total"] == 0
    found = review_client.get("/api/teacher/review", params={"q": "hard to read"}).json()["items"]
    assert len(found) == 1


def test_a_challenge_on_a_students_own_upload_keeps_its_wording(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    review_client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    upload = seed_upload(sm, w.amira, status=UploadStatus.complete)
    attempt = AttemptRepository(sm).persist_correction(
        user_id=str(w.amira),
        report=_report(_questions()),  # type: ignore[arg-type]
        upload_id=upload,
        mark_scheme=_scheme(),
    )
    item = _challenge(sm, attempt, "1")
    _as(review_client, w.t1)

    detail = review_client.get(f"/api/teacher/review/{item}")

    assert detail.status_code == 200, detail.text
    assert "plagiarism (score 0.94)" in detail.json()["reviewReason"]


def _with_reason(sm: sessionmaker[Session], item: uuid.UUID, reason: ReviewReason) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(ReviewQueueItem).where(ReviewQueueItem.id == item).values(reason=reason)
        )


def test_unjudged_evidence_on_a_released_copy_shows_no_integrity_wording(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    review_client: TestClient,
) -> None:
    """Both kinds of row a student opens are stripped alike, in the detail and the list."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    attempt = _released_copy_two_flagged(sm, w)
    item = _challenge(sm, attempt, "1")
    _with_reason(sm, item, ReviewReason.student_evidence_unjudged)
    _as(review_client, w.t1)

    detail = review_client.get(f"/api/teacher/review/{item}")
    listing = review_client.get("/api/teacher/review")

    assert detail.status_code == 200, detail.text
    assert listing.status_code == 200, listing.text
    for text in (detail.text, listing.text):
        assert "plagiar" not in text.lower()
        assert "0.94" not in text
    assert detail.json()["reviewReason"] is None


@pytest.mark.parametrize(
    "reason", [ReviewReason.plagiarism_flag, ReviewReason.low_confidence, ReviewReason.manual]
)
def test_a_marker_row_on_an_upload_less_attempt_keeps_its_wording(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    review_client: TestClient,
    reason: ReviewReason,
) -> None:
    """Only the rows a student opens are stripped. The marker's own rows read as stored."""
    sm = pg_sessionmaker
    w = seed_world(sm)
    attempt = _released_copy_two_flagged(sm, w)
    item = _challenge(sm, attempt, "1")
    _with_reason(sm, item, reason)
    _as(review_client, w.t1)

    detail = review_client.get(f"/api/teacher/review/{item}")

    assert detail.status_code == 200, detail.text
    assert "plagiarism (score 0.94)" in detail.json()["reviewReason"]


@pytest.mark.parametrize(
    "reason",
    [
        None,
        "",
        "low confidence",
        "plagiarism (score 0.94)",
        "plagiarism (score 0.94) | Answer hard to read",
        "Answer hard to read | ai_detection (score 0.5)",
    ],
)
def test_one_definition_of_integrity_wording(reason: str | None) -> None:
    assert has_integrity_finding(reason) == (
        bool(reason) and student_safe_review_reason(reason) != reason
    )
