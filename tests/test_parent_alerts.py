"""The "something to look at" trigger: pure, no database."""

from __future__ import annotations

from lemely.core.history import PaperRecord
from lemely.core.parent_alerts import LOOK_AT_DROP_POINTS, LOOK_AT_HISTORY_PAPERS, look_at_reason
from lemely.core.schemas import ExamMetadata, WeakArea


def _rec(pct: float, code: str = "0625", grade_bearing: bool = True) -> PaperRecord:
    return PaperRecord(
        student_id="s",
        metadata=ExamMetadata(
            subject_code=code,
            paper_number=1,
            paper_variant=2,
            session_month="May/June",
            session_year=2020,
        ),
        awarded_marks=int(pct),
        maximum_marks=100,
        percentage=pct,
        grade="B" if grade_bearing else "",
        weak_areas=[
            WeakArea(topic="t", lost_marks=1, maximum_marks=10, accuracy=0.5, question_ids=["1"])
        ],
        recorded_at="2026-11-01T10:00:00+00:00",
        origin="past_paper" if grade_bearing else "quiz",
    )


def test_constants_are_the_proposed_trigger() -> None:
    assert LOOK_AT_DROP_POINTS == 15.0
    assert LOOK_AT_HISTORY_PAPERS == 3


def test_fires_at_exactly_fifteen_points_below_the_mean() -> None:
    prev = [_rec(80), _rec(70), _rec(75)]  # mean 75
    assert look_at_reason(prev, _rec(60)) is True


def test_does_not_fire_at_fourteen_points() -> None:
    prev = [_rec(80), _rec(70), _rec(75)]
    assert look_at_reason(prev, _rec(61)) is False


def test_needs_exactly_three_previous_papers() -> None:
    assert look_at_reason([_rec(80), _rec(80)], _rec(10)) is False
    assert look_at_reason([_rec(80)] * 4, _rec(10)) is False  # caller passes the last three only


def test_other_subject_or_non_grade_bearing_previous_papers_do_not_count() -> None:
    prev = [_rec(80), _rec(80), _rec(80, code="0580")]
    assert look_at_reason(prev, _rec(10)) is False
    quiz = [_rec(80), _rec(80), _rec(80, grade_bearing=False)]
    assert look_at_reason(quiz, _rec(10)) is False


def test_a_latest_that_is_not_grade_bearing_never_fires() -> None:
    assert look_at_reason([_rec(80)] * 3, _rec(10, grade_bearing=False)) is False


def test_an_improvement_never_fires() -> None:
    assert look_at_reason([_rec(40)] * 3, _rec(90)) is False
