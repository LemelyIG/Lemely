"""The S1 result student of ``scripts/seed_e2e.py`` (lane L7, Task 7).

``web/e2e/paper-result-s1.spec.ts`` opens this account's one paper, challenges
the confident loss and reads the scheme wording on the low-confidence one. The
pure tests pin the paper's shape; the Postgres test proves the seeded paper is
actually challengeable once the seed has settled the rows persisting it opens.
It runs on the throwaway database ``pg_sessionmaker`` creates and drops, never
the shared one.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.core.schemas import REVIEW_CONFIDENCE_THRESHOLD
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models.challenges import MarkChallenge
from lemely.db.models.enums import ReviewReason, ReviewStatus, Role
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.paper_result_repo import (
    LOW_CONFIDENCE,
    PaperResultService,
    PaperResultView,
    ResultQuestion,
    challenge_block,
    challenge_rule,
)
from lemely.db.review_repo import ReviewService
from scripts.seed_e2e import (
    S1_HIGH_CONFIDENCE_SCORE,
    SUBJECT_CODE,
    s1_report,
    self_review_scheme,
    settle_s1_review_rows,
)
from tests import test_web_review as _review

pg_sessionmaker = _review.pg_sessionmaker
_seed_user = _review._seed_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


class TestS1Report:
    def test_the_paper_is_four_out_of_nine_in_three_questions(self) -> None:
        report = s1_report()
        questions = {q.question_id: q for q in report.correction.questions}
        assert list(questions) == ["1", "2", "3"]
        assert [(q.awarded_marks, q.maximum_marks) for q in questions.values()] == [
            (2, 2),
            (1, 3),
            (1, 4),
        ]
        assert report.correction.awarded_marks == 4
        assert report.correction.maximum_marks == 9
        assert report.grade_prediction.awarded_marks == 4
        assert report.grade_prediction.maximum_marks == 9
        assert report.grade_prediction.grade == "D"
        assert report.correction.metadata.subject_code == SUBJECT_CODE
        assert report.correction.metadata.paper_number == 3
        assert report.correction.metadata.paper_variant == 1

    def test_no_question_asks_for_a_teacher_in_the_marker_s_own_words(self) -> None:
        for question in s1_report().correction.questions:
            assert question.needs_teacher_review is False
            assert not question.plagiarism_flagged

    def test_the_two_losses_sit_either_side_of_the_challenge_line(self) -> None:
        by_id = {q.question_id: q for q in s1_report().correction.questions}
        assert by_id["1"].confidence_score >= REVIEW_CONFIDENCE_THRESHOLD
        assert by_id["2"].confidence_score < LOW_CONFIDENCE
        assert by_id["3"].confidence_score == S1_HIGH_CONFIDENCE_SCORE
        assert by_id["3"].confidence_score >= LOW_CONFIDENCE
        assert challenge_rule(by_id["2"].confidence_score).confirm is False
        confident = challenge_rule(by_id["3"].confidence_score)
        assert (confident.confirm, confident.min_chars, confident.needs_tick) == (True, 40, True)

    def test_question_3_carries_no_scheme_points_and_question_2_does(self) -> None:
        from lemely.db.question_points import derive_point_rows

        scheme = self_review_scheme()
        by_id = {q.question_id: q for q in s1_report().correction.questions}
        assert len(derive_point_rows(by_id["2"], scheme)) == 3
        assert derive_point_rows(by_id["3"], scheme) == []


def _paper_in_a_class(
    sm: sessionmaker[Session],
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, ClassService]:
    """The student, their teacher, the class and the persisted S1 attempt."""
    student = _seed_user(sm, Role.student)
    teacher = _seed_user(sm, Role.teacher, display_name="Ms. Hanna")
    classes = ClassService(sm)
    school_class = classes.create_class(teacher, "L7 S1 Class", subject_code=SUBJECT_CODE)
    assert school_class.join_code is not None
    classes.join_by_code(student, school_class.join_code)
    attempt = AttemptRepository(sm).persist_correction(
        user_id=str(student),
        report=s1_report(),
        recorded_at=datetime.now(UTC).isoformat(),
        mark_scheme=self_review_scheme(),
    )
    return student, teacher, school_class.class_id, attempt, classes


def _by_id(view: PaperResultView) -> dict[str, ResultQuestion]:
    return {q.question_id: q for q in view.questions}


def _open_rows(sm: sessionmaker[Session], attempt: uuid.UUID) -> list[ReviewQueueItem]:
    with sm() as session:
        return list(
            session.scalars(
                sa.select(ReviewQueueItem).where(
                    ReviewQueueItem.attempt_id == attempt,
                    ReviewQueueItem.status == ReviewStatus.open,
                )
            )
        )


def test_persisting_the_paper_blocks_both_losses_until_the_seed_settles_them(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """Why ``settle_s1_review_rows`` exists: sub-0.90 marks open ``low_confidence``
    rows, and an open marker row makes the question ``pending_teacher`` (no
    challenge). Without the settle step the spec's Q3 challenge is refused."""
    student, teacher, class_id, attempt, classes = _paper_in_a_class(pg_sessionmaker)
    service = PaperResultService(pg_sessionmaker)

    before = service.get_result(student, "student", attempt)
    assert {q.question_id: q.pending_teacher for q in before.questions} == {
        "1": False,
        "2": True,
        "3": True,
    }
    assert {r.reason for r in _open_rows(pg_sessionmaker, attempt)} == {ReviewReason.low_confidence}
    assert challenge_block(_by_id(before)["3"], before) == "pending_teacher"

    settled = settle_s1_review_rows(
        ReviewService(pg_sessionmaker, classes), teacher, class_id, attempt
    )

    assert settled == 2
    assert _open_rows(pg_sessionmaker, attempt) == []
    after = service.get_result(student, "student", attempt)
    rows = _by_id(after)
    assert [q.pending_teacher for q in after.questions] == [False, False, False]
    assert challenge_block(rows["2"], after) is None
    assert challenge_block(rows["3"], after) is None
    # The settle is accept-as-is: no mark moves.
    assert (after.awarded, after.maximum) == (4, 9)
    assert [q.awarded for q in after.questions] == [2, 1, 1]
    # What the spec reads on screen.
    assert rows["2"].scheme_text == (
        "Correct method; Correct substitution; Answer to 2 significant figures"
    )
    assert rows["2"].self_reviewable is True
    assert rows["3"].scheme_text is None
    assert rows["3"].confidence == S1_HIGH_CONFIDENCE_SCORE
    assert after.reviewer is not None
    assert after.reviewer.teacher_id == teacher
    assert after.challenges_used == 0
    with pg_sessionmaker() as session:
        assert session.scalars(sa.select(MarkChallenge)).all() == []


def test_the_spec_s_challenge_on_question_3_lands_in_the_s1_teacher_s_queue(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    student, teacher, class_id, attempt, classes = _paper_in_a_class(pg_sessionmaker)
    settle_s1_review_rows(ReviewService(pg_sessionmaker, classes), teacher, class_id, attempt)
    service = PaperResultService(pg_sessionmaker)
    question = _by_id(service.get_result(student, "student", attempt))["3"]

    view = service.send_challenge(
        student,
        attempt,
        question.question_result_id,
        reason="I wrote g/cm3 on the line under my answer, see Q3.",
        compared_with_scheme=True,
    )

    assert _by_id(view)["3"].challenge is not None
    assert _by_id(view)["3"].challenge.state == "open"  # type: ignore[union-attr]
    open_rows = _open_rows(pg_sessionmaker, attempt)
    assert [r.reason for r in open_rows] == [ReviewReason.student_challenge]
    assert open_rows[0].assigned_teacher_id == teacher


def test_settling_refuses_a_paper_that_no_longer_opens_two_rows(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """If a threshold moves and the paper stops opening exactly two marker rows,
    the seed must fail loudly instead of shipping a differently-shaped fixture."""
    _, teacher, class_id, attempt, classes = _paper_in_a_class(pg_sessionmaker)
    review = ReviewService(pg_sessionmaker, classes)
    assert settle_s1_review_rows(review, teacher, class_id, attempt) == 2

    with pytest.raises(RuntimeError, match="Expected exactly 2 open low_confidence"):
        settle_s1_review_rows(review, teacher, class_id, attempt)
