"""A paper with optional questions, persisted and read back (5070 Paper 2 until 2022).

The scoring itself is pinned in ``tests/test_selection_snapshot.py``. These pin what the
database keeps and what every reader of a paper's questions does with the ones that do
not count: a teacher's review or a self-mark chooses the best questions again, and no
total, weakness, "marks to win back" or class statistic includes a question left out.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from lemely.core.analytics import predict_grade, summarize_weaknesses
from lemely.core.class_exams import QuestionCell
from lemely.core.paper_selection import OptionalSection, PaperSelection
from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    MarkerSourceValue,
)
from lemely.core.selection_snapshot import UNFIT_REVIEW_REASON, PaperSelectionSnapshot
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.models.attempts import Attempt, QuestionResult, WeaknessRecord
from lemely.db.models.enums import Role
from lemely.db.paper_result_repo import PaperResultService
from lemely.db.practice_run_repo import _mastery
from lemely.db.review_repo import ReviewService, recompute_attempt_totals
from lemely.db.self_review_repo import SelfReviewService
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_paper_result_service,
    get_review_service,
    get_self_review_service,
)
from tests import test_review_repo as _review

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from sqlalchemy.orm import Session, sessionmaker

pg_sessionmaker = _review.pg_sessionmaker
class_service = _review.class_service
review_service = _review.review_service

SECTION_A = {"1": 8, "2": 8, "3": 8, "4": 7, "5": 7, "6": 7}
SECTION_B = {"7": 10, "8": 10, "9": 10, "10": 10}
PAPER = SECTION_A | SECTION_B
SNAPSHOT = PaperSelectionSnapshot(
    PaperSelection((OptionalSection(("7", "8", "9", "10"), 3),)),
    {q: {q: m} for q, m in PAPER.items()},
)


def _question(
    question_id: str, awarded: int, *, source: MarkerSourceValue = "ai"
) -> CorrectedQuestion:
    unscored = source in {"dropped", "missing"}
    return CorrectedQuestion(
        question_id=question_id,
        awarded_marks=awarded,
        maximum_marks=PAPER[question_id],
        confidence=ConfidenceBand.LOW if unscored else ConfidenceBand.HIGH,
        confidence_score=0.0 if unscored else 0.95,
        needs_teacher_review=unscored,
        review_reason="Could not match an answer to this question" if unscored else None,
        student_answer=f"answer-{question_id}",
        topic="Section B" if question_id in SECTION_B else "Section A",
        marker_source=source,
    )


def _persist(
    sm: sessionmaker[Session],
    student: uuid.UUID,
    scores: Mapping[str, int],
    sources: Mapping[str, MarkerSourceValue] | None = None,
) -> uuid.UUID:
    questions = [
        _question(q, scores.get(q, SECTION_A.get(q, 0)), source=(sources or {}).get(q, "ai"))
        for q in PAPER
    ]
    correction = CorrectionResult(
        selection_snapshot=SNAPSHOT,
        metadata=ExamMetadata(
            subject_code="9999",  # no bundled boundaries: the default ladder applies
            paper_number=2,
            paper_variant=1,
            session_month="May/June",
            session_year=2019,
        ),
        questions=questions,
    )
    report = AccuracyReport(
        correction=correction,
        grade_prediction=predict_grade(correction),
        weaknesses=summarize_weaknesses(correction),
    )
    return AttemptRepository(sm).persist_correction(user_id=str(student), report=report)


def _rows(sm: sessionmaker[Session], attempt_id: uuid.UUID) -> dict[str, QuestionResult]:
    with sm() as session:
        rows = session.scalars(
            sa.select(QuestionResult).where(QuestionResult.attempt_id == attempt_id)
        ).all()
        session.expunge_all()
        return {qr.question_id: qr for qr in rows}


def _counted_out(rows: Mapping[str, QuestionResult]) -> list[str]:
    return sorted(q for q, qr in rows.items() if qr.not_counted)


def _seeded(
    sm: sessionmaker[Session], class_service: _review.ClassService
) -> tuple[uuid.UUID, uuid.UUID]:
    return _review._seed_teacher_with_student(sm, class_service)


# ── what is stored ────────────────────────────────────────────────────────────


def test_the_attempt_keeps_the_rubric_and_the_questions_left_out(pg_sessionmaker):
    student = _review._seed_user(pg_sessionmaker, Role.student)

    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})

    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        assert (attempt.awarded_marks, attempt.maximum_marks) == (45 + 26, 75)
        assert attempt.selection_snapshot is not None
        weak = session.scalars(
            sa.select(WeaknessRecord).where(WeaknessRecord.attempt_id == attempt_id)
        ).all()
    assert _counted_out(_rows(pg_sessionmaker, attempt_id)) == ["7"]
    assert all("7" not in record.question_ids for record in weak)


def test_a_paper_with_every_question_counted_stores_no_rubric(pg_sessionmaker):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    questions = [_review._question("1", awarded=2, maximum=3)]
    attempt_id = AttemptRepository(pg_sessionmaker).persist_correction(
        user_id=str(student), report=_review._report(questions)
    )

    with pg_sessionmaker() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        assert attempt.selection_snapshot is None
    assert _counted_out(_rows(pg_sessionmaker, attempt_id)) == []


# ── a review chooses the best questions again ────────────────────────────────


def test_a_teachers_mark_for_an_unscored_question_totals_the_paper_again(
    pg_sessionmaker, class_service, review_service
):
    teacher, student = _seeded(pg_sessionmaker, class_service)
    # Question 7's answer could not be matched to it: it is "dropped", worth zero for
    # now and queued for review. The paper still has its total.
    attempt_id = _persist(
        pg_sessionmaker, student, {"8": 5, "9": 6, "10": 7}, sources={"7": "dropped"}
    )
    with pg_sessionmaker() as session:
        before = session.get(Attempt, attempt_id)
        assert before is not None
        assert (before.awarded_marks, before.maximum_marks) == (45 + 18, 75)
        assert before.needs_teacher_review is True
    assert _counted_out(_rows(pg_sessionmaker, attempt_id)) == ["7"]
    item = next(
        i
        for i in _review._review_items_for_attempt(pg_sessionmaker, attempt_id)
        if i.question_result_id is not None
    )

    review_service.resolve(teacher, Role.teacher, item.id, override_marks=10)

    with pg_sessionmaker() as session:
        after = session.get(Attempt, attempt_id)
        assert after is not None
        assert (after.awarded_marks, after.maximum_marks) == (45 + 23, 75)
        assert after.percentage == round((45 + 23) / 75 * 100, 2)
        weak = session.scalars(
            sa.select(WeaknessRecord).where(WeaknessRecord.attempt_id == attempt_id)
        ).all()
    # Question 8 (5 of 10) is now the one left out, so it no longer counts as a weakness.
    assert _counted_out(_rows(pg_sessionmaker, attempt_id)) == ["8"]
    assert all("8" not in record.question_ids for record in weak)


def test_lowering_a_counted_question_brings_a_left_out_one_back(pg_sessionmaker):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 3})
    assert _counted_out(_rows(pg_sessionmaker, attempt_id)) == ["10"]  # best three: 8, 9, 7
    with pg_sessionmaker.begin() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        rows = list(attempt.question_results)
        next(r for r in rows if r.question_id == "8").teacher_awarded_marks = 0
        recompute_attempt_totals(session, attempt, rows, boundary_store=GradeBoundaryStore())
        assert (attempt.awarded_marks, attempt.maximum_marks) == (45 + 14, 75)

    assert _counted_out(_rows(pg_sessionmaker, attempt_id)) == ["8"]  # now 9, 7, 10 count


def test_rows_that_no_longer_fit_keep_the_plain_total_instead_of_refusing_the_review(
    pg_sessionmaker,
):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})

    with pg_sessionmaker.begin() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        rows = list(attempt.question_results)[:-1]  # a row went missing
        recompute_attempt_totals(session, attempt, rows, boundary_store=GradeBoundaryStore())
        assert attempt.maximum_marks == 75  # the stored maximum is left alone
        assert attempt.awarded_marks == sum(r.effective_marks for r in rows if not r.not_counted)
        # ... but the optional questions go to a teacher instead of being totalled in silence
        optional = [r for r in rows if r.question_id in SECTION_B]
        assert optional
        assert all(r.needs_teacher_review for r in optional)
        assert all(r.review_reason == UNFIT_REVIEW_REASON for r in optional)
        assert not any(r.review_reason for r in rows if r.question_id in SECTION_A)


def test_an_unreadable_stored_rubric_does_not_break_the_review_and_goes_to_a_teacher(
    pg_sessionmaker,
):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})

    with pg_sessionmaker.begin() as session:
        attempt = session.get(Attempt, attempt_id)
        assert attempt is not None
        attempt.selection_snapshot = {"not": "a snapshot"}
        rows = list(attempt.question_results)
        # no ValidationError out of the review; the stored maximum and the plain sum stay
        recompute_attempt_totals(session, attempt, rows, boundary_store=GradeBoundaryStore())
        assert attempt.maximum_marks == 75
        assert attempt.awarded_marks == sum(r.effective_marks for r in rows if not r.not_counted)
        # the rubric cannot be read, so nothing says which rows matter: every row is flagged
        assert all(r.needs_teacher_review for r in rows)
        assert all(UNFIT_REVIEW_REASON in (r.review_reason or "") for r in rows)


# ── every reader leaves out a question that does not count ───────────────────


def test_the_result_screen_has_nothing_to_win_back_on_a_question_left_out(pg_sessionmaker):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})

    view = PaperResultService(pg_sessionmaker).get_result(student, "student", attempt_id)

    by_id = {q.question_id: q for q in view.questions}
    assert by_id["7"].not_counted is True
    assert by_id["7"].lost == 0  # 6 marks short, but the question is not counted
    assert by_id["9"].lost == 3
    assert (view.awarded, view.maximum) == (71, 75)


def test_the_class_views_flag_a_question_left_out(pg_sessionmaker):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})
    cells_repo = ExamCellsRepository(pg_sessionmaker)

    cells = {
        c.question_id: c for c in cells_repo.cells_for_attempts([str(attempt_id)])[str(attempt_id)]
    }
    paper = {q.question_id: q for q in cells_repo.paper_questions(str(attempt_id))}

    assert [q for q, c in cells.items() if c.not_counted] == ["7"]
    assert [q for q, row in paper.items() if row.not_counted] == ["7"]


def test_the_class_question_averages_skip_a_question_left_out():
    from lemely.core.class_exams import _question_stats  # the one aggregator of cells

    def paper(awarded: int, *, not_counted: bool) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(
            cells=(
                QuestionCell("7", None, awarded, 10, str(uuid.uuid4()), not_counted=not_counted),
            )
        )

    stats = _question_stats([paper(10, not_counted=False), paper(0, not_counted=True)])  # type: ignore

    assert [(s.question_id, s.average_percent) for s in stats] == [("7", 100)]
    assert [s.not_counted for s in stats] == [False]


def test_a_question_that_no_shared_paper_counts_keeps_its_column_without_an_average():
    from types import SimpleNamespace

    from lemely.core.class_exams import _question_stats

    def paper(*cells: QuestionCell) -> object:
        return SimpleNamespace(cells=cells)

    def cell(qid: str, awarded: int, *, not_counted: bool = False) -> QuestionCell:
        return QuestionCell(
            qid, "Section B", awarded, 10, str(uuid.uuid4()), not_counted=not_counted
        )

    # One student answered 7 and 8 and left 9 out; nobody's total counts 9.
    stats = _question_stats(  # type: ignore[arg-type]
        [paper(cell("7", 10), cell("9", 2, not_counted=True)), paper(cell("8", 5))]
    )

    by_id = {s.question_id: s for s in stats}
    assert [s.question_id for s in stats] == ["7", "8", "9"]
    nine = by_id["9"]
    assert (nine.topic, nine.maximum) == ("Section B", 10)
    assert nine.not_counted is True
    assert (nine.answered_count, nine.blank_count) == (0, 0)  # nothing counted: no arithmetic
    assert by_id["7"].not_counted is False
    assert by_id["7"].average_percent == 100


def test_the_student_sees_which_questions_do_not_count(pg_sessionmaker):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})

    questions = SelfReviewService(pg_sessionmaker, judge=None).list_questions(student, attempt_id)

    assert [q.question_id for q in questions if q.not_counted] == ["7"]


def test_topic_mastery_across_attempts_skips_questions_left_out(pg_sessionmaker):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 0, "8": 10, "9": 10, "10": 10})

    with pg_sessionmaker() as session:
        mastery = _mastery(session, student, "9999", "Section B", attempt_id)

    assert mastery is not None
    assert mastery.after == 1.0  # Question 7 scored zero but does not count


# ── what the student's screens are sent ──────────────────────────────────────


@pytest.fixture
def client(pg_sessionmaker: sessionmaker[Session]) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_paper_result_service] = lambda: PaperResultService(pg_sessionmaker)
    app.dependency_overrides[get_review_service] = lambda: ReviewService(
        pg_sessionmaker, ClassService(pg_sessionmaker)
    )
    app.dependency_overrides[get_self_review_service] = lambda: SelfReviewService(
        pg_sessionmaker, judge=None
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def _as_student(client: TestClient, student: uuid.UUID) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(student), role=Role.student.value
    )


def test_the_result_screen_is_told_which_questions_do_not_count(pg_sessionmaker, client):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})
    _as_student(client, student)

    body = client.get(f"/api/attempts/{attempt_id}/result").json()

    by_id = {q["questionId"]: q for q in body["questions"]}
    assert (by_id["7"]["notCounted"], by_id["7"]["lostMarks"]) == (True, 0)
    assert "notCounted" not in by_id["9"]  # the field only appears when it is true
    assert (body["awardedMarks"], body["maxMarks"]) == (71, 75)


def test_the_self_review_list_is_told_which_questions_do_not_count(pg_sessionmaker, client):
    student = _review._seed_user(pg_sessionmaker, Role.student)
    attempt_id = _persist(pg_sessionmaker, student, {"7": 4, "8": 10, "9": 7, "10": 9})
    _as_student(client, student)

    body = client.get(f"/api/student/attempts/{attempt_id}/questions").json()

    assert [q["questionId"] for q in body if q.get("notCounted")] == ["7"]
