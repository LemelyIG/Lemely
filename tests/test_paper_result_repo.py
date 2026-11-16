"""``PaperResultService`` read side (lane L7): visibility, rows, scheme wording, history."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    GradePrediction,
    SourceBox,
    WeaknessReport,
)
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models import ParentChildLink
from lemely.db.models.attempts import Attempt, QuestionResult, Upload
from lemely.db.models.enums import ReviewReason, ReviewStatus, Role
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.paper_result_repo import (
    PaperResultNotFoundError,
    PaperResultService,
    challenge_rule,
)
from tests import test_web_review as _review
from tests.conftest import _scheme

pg_sessionmaker = _review.pg_sessionmaker
_seed_user = _review._seed_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _q(
    question_id: str,
    *,
    awarded: int,
    maximum: int,
    confidence: float,
    needs_review: bool = False,
    topic: str = "Algebra · simultaneous equations",
    feedback: str | None = "Sign error in the constant",
    marker_source: str = "ai",
) -> CorrectedQuestion:
    return CorrectedQuestion(
        question_id=question_id,
        awarded_marks=awarded,
        maximum_marks=maximum,
        confidence=ConfidenceBand.HIGH if confidence >= 0.9 else ConfidenceBand.LOW,
        confidence_score=confidence,
        needs_teacher_review=needs_review,
        student_answer=f"answer-{question_id}",
        topic=topic,
        feedback=feedback,
        marker_source=marker_source,
        matched_point_ids=[],
    )


def _report(
    questions: list[CorrectedQuestion], *, subject: str = "0580", paper: int = 2, grade: str = "B"
) -> AccuracyReport:
    correction = CorrectionResult(
        metadata=ExamMetadata(
            subject_code=subject,
            paper_number=paper,
            paper_variant=1,
            session_month="May/June",
            session_year=2024,
        ),
        questions=questions,
    )
    awarded, maximum = correction.awarded_marks, correction.maximum_marks
    return AccuracyReport(
        correction=correction,
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=GradePrediction(
            awarded_marks=awarded,
            maximum_marks=maximum,
            percentage=round(awarded / maximum * 100, 2) if maximum else 0.0,
            grade=grade,
            confidence=ConfidenceBand.LOW,
            boundary_source="global_default",
        ),
    )


def _persist(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    questions: list[CorrectedQuestion],
    *,
    recorded_at: datetime | None = None,
    with_scheme: bool = False,
    upload: bool = False,
    **report_kwargs: object,
) -> uuid.UUID:
    upload_id: uuid.UUID | None = None
    if upload:
        upload_id = uuid.uuid4()
        with sm.begin() as session:
            session.add(
                Upload(
                    id=upload_id,
                    user_id=owner,
                    storage_path=f"students/{owner}/{upload_id.hex}/scan.pdf",
                    original_filename="scan.pdf",
                    content_type="application/pdf",
                    byte_size=10,
                )
            )
    return AttemptRepository(sm).persist_correction(
        user_id=str(owner),
        report=_report(questions, **report_kwargs),  # type: ignore[arg-type]
        upload_id=upload_id,
        recorded_at=(recorded_at or datetime.now(UTC)).isoformat(),
        mark_scheme=_scheme() if with_scheme else None,
    )


def _qr(sm: sessionmaker[Session], attempt_id: uuid.UUID, question_id: str) -> uuid.UUID:
    with sm() as session:
        return session.scalars(
            sa.select(QuestionResult.id).where(
                QuestionResult.attempt_id == attempt_id, QuestionResult.question_id == question_id
            )
        ).one()


@pytest.fixture
def service(pg_sessionmaker: sessionmaker[Session]) -> PaperResultService:
    return PaperResultService(pg_sessionmaker)


def test_owner_reads_rows_in_paper_order_with_lost_marks(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    attempt = _persist(
        pg_sessionmaker,
        owner,
        [
            _q("10", awarded=1, maximum=3, confidence=0.88),
            _q("2", awarded=2, maximum=2, confidence=0.97),
            _q("1a", awarded=0, maximum=4, confidence=0.62),
        ],
    )
    view = service.get_result(owner, "student", attempt)
    assert [q.question_id for q in view.questions] == ["1a", "2", "10"]
    assert [q.lost for q in view.questions] == [4, 0, 2]
    assert view.viewer == "student"
    assert view.awarded == 3 and view.maximum == 9


def test_scheme_wording_only_on_low_confidence_losses(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    low = _persist(
        pg_sessionmaker, owner, [_q("1a", awarded=1, maximum=3, confidence=0.55)], with_scheme=True
    )
    high = _persist(
        pg_sessionmaker, owner, [_q("1a", awarded=1, maximum=3, confidence=0.82)], with_scheme=True
    )
    full = _persist(
        pg_sessionmaker, owner, [_q("1a", awarded=3, maximum=3, confidence=0.40)], with_scheme=True
    )
    assert service.get_result(owner, "student", low).questions[0].scheme_text == (
        "Correct method; Answer to 3sf; Units stated"
    )
    assert service.get_result(owner, "student", high).questions[0].scheme_text is None
    assert service.get_result(owner, "student", full).questions[0].scheme_text is None


def test_challenge_rule_turns_at_seventy_percent() -> None:
    assert challenge_rule(0.6999) == challenge_rule(0.0)
    assert challenge_rule(0.6999).confirm is False
    assert challenge_rule(0.6999).min_chars == 20
    assert challenge_rule(0.6999).needs_tick is False
    assert challenge_rule(0.70).confirm is True
    assert challenge_rule(0.70).min_chars == 40
    assert challenge_rule(0.70).needs_tick is True


def test_delta_and_first_paper_follow_the_same_subject_and_paper(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    now = datetime.now(UTC)
    first = _persist(
        pg_sessionmaker,
        owner,
        [_q("1", awarded=4, maximum=8, confidence=0.9)],
        recorded_at=now - timedelta(days=9),
    )
    _persist(  # another paper number: not "the last paper" for paper 2
        pg_sessionmaker,
        owner,
        [_q("1", awarded=1, maximum=8, confidence=0.9)],
        recorded_at=now - timedelta(days=5),
        paper=4,
    )
    latest = _persist(
        pg_sessionmaker, owner, [_q("1", awarded=6, maximum=8, confidence=0.9)], recorded_at=now
    )
    first_view = service.get_result(owner, "student", first)
    latest_view = service.get_result(owner, "student", latest)
    assert first_view.is_first_paper is True
    assert first_view.previous_awarded is None
    assert latest_view.is_first_paper is False
    assert latest_view.previous_awarded == 4


def test_has_crop_needs_a_box_and_an_upload(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    boxed = _q("1", awarded=1, maximum=3, confidence=0.6)
    boxed.source_box = SourceBox(page=0, box=[100, 100, 300, 400])
    with_upload = _persist(pg_sessionmaker, owner, [boxed], upload=True)
    no_upload = _persist(pg_sessionmaker, owner, [boxed.model_copy()])
    assert service.get_result(owner, "student", with_upload).questions[0].has_crop is True
    assert service.get_result(owner, "student", no_upload).questions[0].has_crop is False


def test_pending_teacher_comes_from_an_open_marker_review(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    attempt = _persist(
        pg_sessionmaker, owner, [_q("1", awarded=1, maximum=3, confidence=0.3, needs_review=True)]
    )
    assert service.get_result(owner, "student", attempt).questions[0].pending_teacher is True


def test_linked_parent_reads_without_student_only_fields(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    parent = _seed_user(pg_sessionmaker, Role.parent)
    with pg_sessionmaker.begin() as session:
        session.add(ParentChildLink(parent_id=parent, child_id=owner))
    attempt = _persist(
        pg_sessionmaker, owner, [_q("1a", awarded=1, maximum=3, confidence=0.55)], with_scheme=True
    )
    view = service.get_result(parent, "parent", attempt)
    assert view.viewer == "parent"
    assert view.reviewer is None
    assert all(q.self_reviewable is False for q in view.questions)


@pytest.mark.parametrize("who", ["other_student", "other_parent", "teacher"])
def test_anyone_else_gets_the_same_not_found(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService, who: str
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    attempt = _persist(pg_sessionmaker, owner, [_q("1", awarded=1, maximum=3, confidence=0.6)])
    role = {"other_student": Role.student, "other_parent": Role.parent, "teacher": Role.teacher}[
        who
    ]
    caller = _seed_user(pg_sessionmaker, role)
    with pytest.raises(PaperResultNotFoundError) as exc:
        service.get_result(caller, role.value, attempt)
    assert str(exc.value) == "No such paper"


def test_a_soft_deleted_attempt_is_not_found(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    attempt = _persist(pg_sessionmaker, owner, [_q("1", awarded=1, maximum=3, confidence=0.6)])
    with pg_sessionmaker.begin() as session:
        session.get(Attempt, attempt).deleted_at = datetime.now(UTC)  # type: ignore[union-attr]
    with pytest.raises(PaperResultNotFoundError):
        service.get_result(owner, "student", attempt)


def test_malformed_ids_are_not_found(service: PaperResultService) -> None:
    with pytest.raises(PaperResultNotFoundError):
        service.get_result(uuid.uuid4(), "student", "not-a-uuid")


def test_reviewer_prefers_the_class_for_this_subject(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    other_teacher = _seed_user(pg_sessionmaker, Role.teacher, display_name="Mr. Adel")
    maths_teacher = _seed_user(pg_sessionmaker, Role.teacher, display_name="Ms. Hanna")
    classes = ClassService(pg_sessionmaker)
    for teacher, name, code in [
        (other_teacher, "9A Physics", "0625"),
        (maths_teacher, "10B", "0580"),
    ]:
        cls = classes.create_class(teacher, name, subject_code=code)
        assert cls.join_code is not None
        classes.join_by_code(owner, cls.join_code)
    attempt = _persist(pg_sessionmaker, owner, [_q("1", awarded=1, maximum=3, confidence=0.6)])
    reviewer = service.get_result(owner, "student", attempt).reviewer
    assert reviewer is not None
    assert (reviewer.teacher_name, reviewer.class_name) == ("Ms. Hanna", "10B")


def test_crop_source_scopes_the_question_to_the_attempt(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    boxed = _q("1", awarded=1, maximum=3, confidence=0.6)
    boxed.source_box = SourceBox(page=1, box=[100, 100, 300, 400])
    attempt = _persist(pg_sessionmaker, owner, [boxed], upload=True)
    other = _persist(pg_sessionmaker, owner, [boxed.model_copy()], upload=True)
    path, box = service.get_crop_source(
        owner, "student", attempt, _qr(pg_sessionmaker, attempt, "1")
    )
    assert path.startswith(f"students/{owner}/")
    assert (box.page, box.box) == (1, [100, 100, 300, 400])
    with pytest.raises(PaperResultNotFoundError):
        service.get_crop_source(owner, "student", attempt, _qr(pg_sessionmaker, other, "1"))


def test_crop_source_denies_strangers_and_deleted_attempts(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    stranger = _seed_user(pg_sessionmaker, Role.student)
    unlinked_parent = _seed_user(pg_sessionmaker, Role.parent)
    boxed = _q("1", awarded=1, maximum=3, confidence=0.6)
    boxed.source_box = SourceBox(page=0, box=[100, 100, 300, 400])
    attempt = _persist(pg_sessionmaker, owner, [boxed], upload=True)
    qr_id = _qr(pg_sessionmaker, attempt, "1")
    for caller, role in [(stranger, "student"), (unlinked_parent, "parent")]:
        with pytest.raises(PaperResultNotFoundError):
            service.get_crop_source(caller, role, attempt, qr_id)
    with pg_sessionmaker.begin() as session:
        session.get(Attempt, attempt).deleted_at = datetime.now(UTC)  # type: ignore[union-attr]
    with pytest.raises(PaperResultNotFoundError):
        service.get_crop_source(owner, "student", attempt, qr_id)


def test_challenge_state_reads_the_queue_row(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    from lemely.db.models.challenges import MarkChallenge

    owner = _seed_user(pg_sessionmaker, Role.student)
    attempt = _persist(pg_sessionmaker, owner, [_q("1", awarded=1, maximum=4, confidence=0.82)])
    qr_id = _qr(pg_sessionmaker, attempt, "1")
    with pg_sessionmaker.begin() as session:
        item = ReviewQueueItem(
            attempt_id=attempt, question_result_id=qr_id, reason=ReviewReason.student_challenge
        )
        session.add(item)
        session.flush()
        session.add(
            MarkChallenge(
                attempt_id=attempt,
                question_result_id=qr_id,
                student_id=owner,
                review_queue_id=item.id,
                reason="x" * 40,
                confidence_at_send=0.82,
            )
        )
        item_id = item.id
    assert service.get_result(owner, "student", attempt).questions[0].challenge.state == "open"  # type: ignore[union-attr]
    with pg_sessionmaker.begin() as session:
        session.get(ReviewQueueItem, item_id).status = ReviewStatus.resolved  # type: ignore[union-attr]
        session.get(QuestionResult, qr_id).teacher_awarded_marks = 3  # type: ignore[union-attr]
    view = service.get_result(owner, "student", attempt)
    assert view.questions[0].challenge.state == "changed"  # type: ignore[union-attr]
    assert view.challenges_used == 1
