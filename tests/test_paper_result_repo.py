"""``PaperResultService`` read side (lane L7): visibility, rows, scheme wording, history."""

from __future__ import annotations

import threading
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
from lemely.db.models.challenges import MarkChallenge
from lemely.db.models.enums import ReviewReason, ReviewStatus, Role
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.paper_result_repo import (
    ChallengeInvalidError,
    ChallengeRefusedError,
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


def _persist_reviewed(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    questions: list[CorrectedQuestion],
    *,
    keep_pending: tuple[str, ...] = (),
) -> uuid.UUID:
    """Persist, then settle the marker's own queue rows so the paper is challengeable.

    Persisting a sub-0.90 mark opens a ``low_confidence`` row (the marker asked a
    teacher to look), which makes the question ``pending_teacher``. A challenge is
    only open to a mark no teacher still owes a look at, so the fixture resolves
    those rows, except for the questions named in ``keep_pending``.
    """
    attempt = _persist(sm, owner, questions)
    keep = [_qr(sm, attempt, q) for q in keep_pending]
    with sm.begin() as session:
        for item in session.scalars(
            sa.select(ReviewQueueItem).where(
                ReviewQueueItem.attempt_id == attempt,
                ReviewQueueItem.status == ReviewStatus.open,
                ReviewQueueItem.question_result_id.not_in(keep),
            )
        ):
            item.status = ReviewStatus.resolved
    return attempt


def _student_in_class(sm: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    student = _seed_user(sm, Role.student)
    teacher = _seed_user(sm, Role.teacher, display_name="Ms. Hanna")
    classes = ClassService(sm)
    cls = classes.create_class(teacher, "10B", subject_code="0580")
    assert cls.join_code is not None
    classes.join_by_code(student, cls.join_code)
    return student, teacher


def test_send_challenge_opens_a_queue_row_for_the_teacher(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    student, teacher = _student_in_class(pg_sessionmaker)
    attempt = _persist_reviewed(
        pg_sessionmaker, student, [_q("1", awarded=1, maximum=4, confidence=0.82)]
    )
    qr_id = _qr(pg_sessionmaker, attempt, "1")
    view = service.send_challenge(
        student,
        attempt,
        qr_id,
        reason="  " + "I wrote the unit on the next line, see \u03c1." + "  ",
        compared_with_scheme=True,
    )
    assert view.challenges_used == 1
    assert view.questions[0].challenge is not None
    assert view.questions[0].challenge.state == "open"
    with pg_sessionmaker() as session:
        challenge = session.scalars(sa.select(MarkChallenge)).one()
        item = session.get(ReviewQueueItem, challenge.review_queue_id)
        assert challenge.reason == "I wrote the unit on the next line, see \u03c1."
        assert challenge.compared_with_scheme is True
        assert item is not None
        assert item.reason == ReviewReason.student_challenge
        assert item.assigned_teacher_id == teacher


@pytest.mark.parametrize(
    ("confidence", "reason", "tick", "ok"),
    [
        (0.82, "x" * 39, True, False),
        (0.82, "x" * 40, False, False),
        (0.82, "x" * 40, True, True),
        (0.55, "x" * 19, False, False),
        (0.55, "x" * 20, False, True),
        (0.55, " " * 30 + "x" * 5, False, False),
        (0.55, "x" * 1001, False, False),
    ],
)
def test_reason_length_and_tick_follow_confidence(
    pg_sessionmaker: sessionmaker[Session],
    service: PaperResultService,
    confidence: float,
    reason: str,
    tick: bool,
    ok: bool,
) -> None:
    student, _ = _student_in_class(pg_sessionmaker)
    attempt = _persist_reviewed(
        pg_sessionmaker, student, [_q("1", awarded=1, maximum=4, confidence=confidence)]
    )
    qr_id = _qr(pg_sessionmaker, attempt, "1")
    if ok:
        service.send_challenge(student, attempt, qr_id, reason=reason, compared_with_scheme=tick)
    else:
        with pytest.raises(ChallengeInvalidError):
            service.send_challenge(
                student, attempt, qr_id, reason=reason, compared_with_scheme=tick
            )
        with pg_sessionmaker() as session:
            assert session.scalars(sa.select(MarkChallenge)).all() == []


def test_refusals_carry_their_code(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    student, _ = _student_in_class(pg_sessionmaker)
    attempt = _persist_reviewed(
        pg_sessionmaker,
        student,
        [
            _q("1", awarded=1, maximum=4, confidence=0.55),
            _q("2", awarded=1, maximum=4, confidence=0.55),
            _q("3", awarded=1, maximum=4, confidence=0.55),
            _q("4", awarded=1, maximum=4, confidence=0.55),
            _q("5", awarded=4, maximum=4, confidence=0.55),
            _q("6", awarded=0, maximum=4, confidence=0.3, needs_review=True),
        ],
        keep_pending=("6",),
    )
    reason = "y" * 25

    def send(question_id: str) -> None:
        service.send_challenge(
            student,
            attempt,
            _qr(pg_sessionmaker, attempt, question_id),
            reason=reason,
            compared_with_scheme=False,
        )

    def refused(question_id: str) -> str:
        with pytest.raises(ChallengeRefusedError) as exc:
            send(question_id)
        return exc.value.code

    assert refused("5") == "no_loss"
    assert refused("6") == "pending_teacher"
    send("1")
    assert refused("1") == "already_sent"
    send("2")
    send("3")
    assert refused("4") == "limit"
    with pg_sessionmaker() as session:
        assert len(session.scalars(sa.select(MarkChallenge)).all()) == 3


def test_no_class_means_no_reviewer(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    student = _seed_user(pg_sessionmaker, Role.student)
    attempt = _persist_reviewed(
        pg_sessionmaker, student, [_q("1", awarded=1, maximum=4, confidence=0.55)]
    )
    with pytest.raises(ChallengeRefusedError) as exc:
        service.send_challenge(
            student,
            attempt,
            _qr(pg_sessionmaker, attempt, "1"),
            reason="z" * 25,
            compared_with_scheme=False,
        )
    assert exc.value.code == "no_reviewer"
    with pg_sessionmaker() as session:
        assert session.scalars(sa.select(MarkChallenge)).all() == []
        assert (
            session.scalars(
                sa.select(ReviewQueueItem).where(
                    ReviewQueueItem.reason == ReviewReason.student_challenge
                )
            ).all()
            == []
        )


def test_another_students_attempt_is_not_found(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    owner, _ = _student_in_class(pg_sessionmaker)
    intruder, _ = _student_in_class(pg_sessionmaker)
    attempt = _persist_reviewed(
        pg_sessionmaker, owner, [_q("1", awarded=1, maximum=4, confidence=0.55)]
    )
    with pytest.raises(PaperResultNotFoundError):
        service.send_challenge(
            intruder,
            attempt,
            _qr(pg_sessionmaker, attempt, "1"),
            reason="z" * 25,
            compared_with_scheme=False,
        )
    with pg_sessionmaker() as session:
        assert session.scalars(sa.select(MarkChallenge)).all() == []


def test_a_question_of_another_paper_is_not_found(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    student, _ = _student_in_class(pg_sessionmaker)
    mine = _persist_reviewed(
        pg_sessionmaker, student, [_q("1", awarded=1, maximum=4, confidence=0.55)]
    )
    other = _persist_reviewed(
        pg_sessionmaker, student, [_q("1", awarded=1, maximum=4, confidence=0.55)]
    )
    with pytest.raises(PaperResultNotFoundError):
        service.send_challenge(
            student,
            mine,
            _qr(pg_sessionmaker, other, "1"),
            reason="z" * 25,
            compared_with_scheme=False,
        )


def test_concurrent_sends_on_one_paper_respect_the_limit_and_uniqueness(
    pg_sessionmaker: sessionmaker[Session], service: PaperResultService
) -> None:
    student, _ = _student_in_class(pg_sessionmaker)
    attempt = _persist_reviewed(
        pg_sessionmaker,
        student,
        [_q(str(n), awarded=1, maximum=4, confidence=0.55) for n in range(1, 7)],
    )
    # Six sends race for three slots; the first two threads also race on question 1.
    targets = ["1", "1", "2", "3", "4", "5"]
    qr_ids = [_qr(pg_sessionmaker, attempt, t) for t in targets]
    barrier = threading.Barrier(len(targets))
    outcomes: list[str] = []
    guard = threading.Lock()

    def run(qr_id: uuid.UUID) -> None:
        barrier.wait(timeout=30)
        try:
            service.send_challenge(
                student, attempt, qr_id, reason="r" * 25, compared_with_scheme=False
            )
            result = "ok"
        except ChallengeRefusedError as exc:
            result = exc.code
        with guard:
            outcomes.append(result)

    threads = [threading.Thread(target=run, args=(q,)) for q in qr_ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert len(outcomes) == len(targets)
    assert outcomes.count("ok") == 3
    assert set(outcomes) <= {"ok", "limit", "already_sent"}
    with pg_sessionmaker() as session:
        rows = session.scalars(sa.select(MarkChallenge)).all()
        assert len(rows) == 3
        assert len({r.question_result_id for r in rows}) == 3
        assert all(r.review_queue_id is not None for r in rows)
