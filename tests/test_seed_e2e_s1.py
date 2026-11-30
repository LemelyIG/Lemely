"""The S1 result student of ``scripts/seed_e2e.py`` (lane L7, Task 7).

``web/e2e/paper-result-s1.spec.ts`` opens this account's one paper, challenges
the confident loss and reads the scheme wording on the low-confidence one. The
pure tests pin the paper's shape; the Postgres test proves the seeded paper is
actually challengeable once the seed has settled the rows persisting it opens.
It runs on the throwaway database ``pg_sessionmaker`` creates and drops, never
the shared one.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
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
from lemely.db.student_profile_repo import StudentProfileService
from scripts.seed_e2e import (
    S1_HIGH_CONFIDENCE_SCORE,
    SUBJECT_CODE,
    s1_report,
    seed_s1_student,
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
        assert (
            questions["1"].awarded_marks,
            questions["1"].maximum_marks,
            questions["1"].confidence_score,
        ) == (2, 2, 0.97)
        assert (
            questions["2"].awarded_marks,
            questions["2"].maximum_marks,
            questions["2"].confidence_score,
        ) == (1, 3, 0.55)
        assert (
            questions["3"].awarded_marks,
            questions["3"].maximum_marks,
            questions["3"].confidence_score,
        ) == (1, 4, 0.82)
        assert (report.correction.awarded_marks, report.correction.maximum_marks) == (4, 9)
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
        assert by_id["1"].confidence_score == 0.97
        assert by_id["1"].confidence_score >= REVIEW_CONFIDENCE_THRESHOLD
        assert by_id["2"].confidence_score == 0.55
        assert by_id["2"].confidence_score < LOW_CONFIDENCE
        assert by_id["3"].confidence_score == 0.82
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


_SEED_TS = Path(__file__).resolve().parents[1] / "web" / "e2e" / "seed.ts"
_TS_FIELD = re.compile(r"^\s{2}(?P<name>\w+)(?P<optional>\??):")
_TS_DOC = re.compile(r"^\s*/\*\*(?P<text>.*)\*/\s*$")


def _interface_fields(source: str, interface: str) -> list[tuple[str, bool, str]]:
    """``(name, optional, doc)`` for each field of one ``interface`` in ``seed.ts``.

    ``doc`` is the single-line ``/** ... */`` comment directly above the field,
    or ``""``. Enough for the two flat interfaces read below; it is not a
    TypeScript parser.
    """
    body = re.search(rf"^export interface {interface}\b[^{{]*\{{\n(.*?)\n\}}$", source, re.M | re.S)
    assert body is not None, f"interface {interface} not found in {_SEED_TS}"
    fields: list[tuple[str, bool, str]] = []
    doc = ""
    for line in body.group(1).splitlines():
        doc_match = _TS_DOC.match(line)
        field_match = _TS_FIELD.match(line)
        if doc_match:
            doc = doc_match.group("text")
        elif field_match:
            fields.append((field_match.group("name"), bool(field_match.group("optional")), doc))
            doc = ""
    return fields


def _seed_ts_student_keys(section: str) -> set[str]:
    """The keys a ``SeedStudent`` carries under ``students.<x>``, read from ``seed.ts``.

    Every required field of ``SeedStudent`` and its base ``SeedAccount``, plus
    each optional field whose doc says it is "only present on" ``section``.
    """
    source = _SEED_TS.read_text(encoding="utf-8")
    fields = _interface_fields(source, "SeedAccount") + _interface_fields(source, "SeedStudent")
    return {name for name, optional, doc in fields if not optional or f"`{section}`" in doc}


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


def _challenge_question_3(
    sm: sessionmaker[Session],
    classes: ClassService,
    student: uuid.UUID,
    teacher: uuid.UUID,
    class_id: uuid.UUID,
    attempt: uuid.UUID,
) -> PaperResultView:
    """Settle the marker rows, then send the spec's challenge on question 3."""
    settle_s1_review_rows(ReviewService(sm, classes), teacher, class_id, attempt)
    service = PaperResultService(sm)
    question = _by_id(service.get_result(student, "student", attempt))["3"]
    return service.send_challenge(
        student,
        attempt,
        question.question_result_id,
        reason="I wrote g/cm3 on the line under my answer, see Q3.",
        compared_with_scheme=True,
    )


def test_the_spec_s_challenge_on_question_3_lands_in_the_s1_teacher_s_queue(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    student, teacher, class_id, attempt, classes = _paper_in_a_class(pg_sessionmaker)
    view = _challenge_question_3(pg_sessionmaker, classes, student, teacher, class_id, attempt)

    assert _by_id(view)["3"].challenge is not None
    assert _by_id(view)["3"].challenge.state == "open"  # type: ignore[union-attr]
    open_rows = _open_rows(pg_sessionmaker, attempt)
    assert [r.reason for r in open_rows] == [ReviewReason.student_challenge]
    assert open_rows[0].assigned_teacher_id == teacher

    # A second teacher who owns a class of their own, with a student and an open
    # challenge in it. An empty queue for them could mean "owns no classes";
    # with a populated one, only the class scoping can keep the S1 challenge out.
    other_student, other_teacher, other_class_id, other_attempt, other_classes = _paper_in_a_class(
        pg_sessionmaker
    )
    _challenge_question_3(
        pg_sessionmaker, other_classes, other_student, other_teacher, other_class_id, other_attempt
    )
    assert [r.reason for r in _open_rows(pg_sessionmaker, other_attempt)] == [
        ReviewReason.student_challenge
    ]
    review_service = ReviewService(pg_sessionmaker, classes)

    # Tenancy positive: each owning teacher's list_queue holds exactly their own
    # challenge, unfiltered and filtered by their own class.
    teacher_page = review_service.list_queue(teacher, Role.teacher)
    assert [r.attempt_id for r in teacher_page.rows] == [attempt]
    assert teacher_page.total == 1
    own_filtered = review_service.list_queue(teacher, Role.teacher, class_id=class_id)
    assert [r.attempt_id for r in own_filtered.rows] == [attempt]

    # Tenancy negative: the other teacher sees their own challenge and never the
    # S1 one, unfiltered and when narrowed to the S1 class (a class they do not
    # own yields no rows, not an error).
    other_page = review_service.list_queue(other_teacher, Role.teacher)
    assert [r.attempt_id for r in other_page.rows] == [other_attempt]
    assert other_page.total == 1
    assert attempt not in {r.attempt_id for r in other_page.rows}

    other_filtered = review_service.list_queue(other_teacher, Role.teacher, class_id=class_id)
    assert other_filtered.rows == []
    assert other_filtered.total == 0

    other_own = review_service.list_queue(other_teacher, Role.teacher, class_id=other_class_id)
    assert [r.attempt_id for r in other_own.rows] == [other_attempt]


def test_seed_s1_student_leaves_zero_open_low_confidence_rows_and_matches_contract(
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The seed wiring test: running ``seed_s1_student`` leaves zero open
    low_confidence rows on the persisted attempt and returns a ``students.s1``
    payload matching the TypeScript ``SeedStudent`` contract exactly."""
    student_uid = _seed_user(pg_sessionmaker, Role.student, display_name="S1 Student")
    teacher_uid = _seed_user(pg_sessionmaker, Role.teacher, display_name="S1 Teacher")
    classes = ClassService(pg_sessionmaker)
    attempts = AttemptRepository(pg_sessionmaker)
    reviews = ReviewService(pg_sessionmaker, classes)
    profiles = StudentProfileService(pg_sessionmaker)

    student_account = {
        "userId": str(student_uid),
        "email": "s1-tag123@e2e.lemely.local",
        "password": "Seed-tag123-Aa1!",
        "displayName": "S1 Student",
        "accessToken": "tok-s1",
    }
    teacher_account = {
        "userId": str(teacher_uid),
        "email": "s1-teacher-tag123@e2e.lemely.local",
        "password": "Seed-tag123-Aa1!",
        "displayName": "S1 Teacher",
        "accessToken": "tok-s1-teacher",
    }

    payload = seed_s1_student(
        student=student_account,
        teacher=teacher_account,
        run_tag="tag123",
        recorded_at=datetime.now(UTC),
        class_service=classes,
        attempt_repo=attempts,
        review_service=reviews,
        student_profile_service=profiles,
    )

    attempt_id = uuid.UUID(payload["s1AttemptId"])

    # 1. Zero open low_confidence rows afterwards
    with pg_sessionmaker() as session:
        open_low_conf = list(
            session.scalars(
                sa.select(ReviewQueueItem).where(
                    ReviewQueueItem.attempt_id == attempt_id,
                    ReviewQueueItem.status == ReviewStatus.open,
                    ReviewQueueItem.reason == ReviewReason.low_confidence,
                )
            )
        )
    assert open_low_conf == []
    assert _open_rows(pg_sessionmaker, attempt_id) == []

    # 2. students.s1 payload has the exact keys the TS contract reads, taken from
    # web/e2e/seed.ts rather than restated here.
    expected_keys = _seed_ts_student_keys("students.s1")
    assert {"userId", "accessToken", "s1AttemptId"} <= expected_keys
    assert set(payload.keys()) == expected_keys
    assert payload["userId"] == str(student_uid)
    assert payload["expectedAtRiskReasons"] == []
    assert uuid.UUID(payload["s1AttemptId"]) == attempt_id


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
