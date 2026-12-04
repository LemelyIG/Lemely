"""Pure tests for :mod:`lemely.core.parent_topics` (lane L11)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from lemely.core.history import PaperRecord
from lemely.core.parent_topics import PracticeTally, rank_topics
from lemely.core.schemas import ExamMetadata, WeakArea

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


def _area(topic: str, lost: int, maximum: int = 10) -> WeakArea:
    return WeakArea(
        topic=topic,
        lost_marks=lost,
        maximum_marks=maximum,
        accuracy=1 - lost / maximum,
        question_ids=["1"],
    )


def _rec(
    *areas: WeakArea,
    days_ago: int,
    subject: str = "0580",
    paper: int = 4,
    variant: int = 2,
    origin: str = "past_paper",
) -> PaperRecord:
    is_quiz = origin != "past_paper"
    return PaperRecord(
        student_id="s",
        metadata=ExamMetadata(
            subject_code=subject,
            paper_number=1 if is_quiz else paper,
            paper_variant=1 if is_quiz else variant,
            session_month="Specimen" if is_quiz else "May/June",
            session_year=None if is_quiz else 2024,
        ),
        awarded_marks=50,
        maximum_marks=80,
        percentage=62.5,
        grade="" if is_quiz else "B",
        weak_areas=list(areas),
        recorded_at=(NOW - timedelta(days=days_ago)).isoformat(),
        origin=origin,  # type: ignore[arg-type]
    )


def test_ranks_by_marks_lost_on_the_last_three_papers_only() -> None:
    records = [
        _rec(_area("Algebra", 9), days_ago=40),  # 4th newest: outside the basis
        _rec(_area("Vectors", 2), _area("Algebra", 1), days_ago=30),
        _rec(_area("Vectors", 3), days_ago=20),
        _rec(_area("Vectors", 4), _area("Algebra", 2), days_ago=10),
    ]
    ranked = rank_topics(records, now=NOW)
    assert [(t.topic, t.lost_marks) for t in ranked] == [("Vectors", 9), ("Algebra", 3)]
    assert ranked[0].basis_papers == 3


def test_per_paper_losses_are_newest_first_and_name_the_paper() -> None:
    records = [
        _rec(_area("Vectors", 2), days_ago=30, variant=3),
        _rec(_area("Vectors", 4), days_ago=10, variant=2),
    ]
    vectors = rank_topics(records, now=NOW)[0]
    assert [(p.paper_id, p.lost_marks) for p in vectors.papers] == [("0580/42", 4), ("0580/43", 2)]


def test_trend_compares_the_last_two_records_carrying_the_topic() -> None:
    better = rank_topics(
        [_rec(_area("T", 6), days_ago=20), _rec(_area("T", 3), days_ago=10)], now=NOW
    )[0]
    worse = rank_topics(
        [_rec(_area("T", 3), days_ago=20), _rec(_area("T", 6), days_ago=10)], now=NOW
    )[0]
    same = rank_topics(
        [_rec(_area("T", 3), days_ago=20), _rec(_area("T", 3), days_ago=10)], now=NOW
    )[0]
    single = rank_topics([_rec(_area("T", 3), days_ago=10)], now=NOW)[0]
    assert (better.trend, worse.trend, same.trend, single.trend) == (
        "better",
        "worse",
        "same",
        "same",
    )


def test_practice_counts_this_weeks_quizzes_on_the_topic_and_sums_marks() -> None:
    records = [
        _rec(_area("Vectors", 4), days_ago=10),
        _rec(_area("Vectors", 1, maximum=5), days_ago=2, origin="quiz"),
        _rec(_area("Vectors", 1, maximum=4), days_ago=6, origin="quiz"),
        _rec(_area("Vectors", 0, maximum=5), days_ago=9, origin="quiz"),  # older than 7 days
        _rec(_area("Algebra", 2), days_ago=1, origin="quiz"),  # other topic
    ]
    vectors = next(t for t in rank_topics(records, now=NOW) if t.topic == "Vectors")
    assert vectors.practice == PracticeTally(count=2, awarded_marks=7, maximum_marks=9)


def test_perfect_quiz_without_weaknesses_counts_toward_practice() -> None:
    quiz = _rec(days_ago=1, origin="quiz").model_copy(update={"attempt_id": "quiz"})
    paper = _rec(_area("Vectors", 4), days_ago=10)
    ranked = rank_topics(
        [paper, quiz],
        now=NOW,
        practice_evidence={"quiz": {"Vectors": PracticeTally(1, 6, 6)}},
    )
    assert ranked[0].practice == PracticeTally(1, 6, 6)


def test_quiz_only_subject_falls_back_to_any_origin_records() -> None:
    records = [_rec(_area("Waves", 3), days_ago=3, subject="0625", origin="quiz")]
    ranked = rank_topics(records, now=NOW)
    assert [(t.subject_code, t.topic, t.lost_marks) for t in ranked] == [("0625", "Waves", 3)]


def test_topics_with_no_lost_marks_in_the_basis_are_left_out() -> None:
    records = [_rec(_area("Vectors", 0), _area("Algebra", 2), days_ago=5)]
    assert [t.topic for t in rank_topics(records, now=NOW)] == ["Algebra"]


def test_ties_break_by_subject_then_topic_across_subjects() -> None:
    records = [
        _rec(_area("Waves", 4), days_ago=5, subject="0625"),
        _rec(_area("Vectors", 4), _area("Algebra", 4), days_ago=5, subject="0580"),
    ]
    assert [(t.subject_code, t.topic) for t in rank_topics(records, now=NOW)] == [
        ("0580", "Algebra"),
        ("0580", "Vectors"),
        ("0625", "Waves"),
    ]


def test_no_records_ranks_nothing() -> None:
    assert rank_topics([], now=NOW) == []
