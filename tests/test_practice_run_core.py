"""Pure helpers behind the practice run (L3): resume, topics, mastery."""

from __future__ import annotations

from lemely.core import practice_run
from lemely.core.practice_run import covered_topics, focus_topic, mastery_ratio, resume_index


def test_resume_is_the_first_question_with_no_saved_answer() -> None:
    assert resume_index([]) == 0
    assert resume_index([False, False, False]) == 0
    assert resume_index([True, True, False, False]) == 2
    # A gap is where the student resumes, even with later questions answered.
    assert resume_index([True, False, True, False]) == 1
    assert resume_index([False, True, True]) == 0
    # Everything answered: land on the last question.
    assert resume_index([True, True]) == 1


def test_the_combo_and_check_helpers_are_gone() -> None:
    for name in ("combo_stats", "check_points", "CheckPoint"):
        assert not hasattr(practice_run, name), name


def test_focus_topic_prefers_one_included_topic_then_one_question_topic() -> None:
    assert focus_topic(["Vectors"], ["Vectors", "Algebra"]) == "Vectors"
    assert focus_topic([], ["Vectors", "Vectors", None]) == "Vectors"
    assert focus_topic([], ["Vectors", "Algebra"]) is None
    assert focus_topic(["Vectors", "Algebra"], ["Vectors"]) == "Vectors"
    assert focus_topic([], [None, None]) is None


def test_covered_topics_keeps_first_seen_order_without_blanks() -> None:
    assert covered_topics(["Magnitude", None, "Parallel", "Magnitude"]) == ("Magnitude", "Parallel")


def test_mastery_ratio_is_marks_over_maximum_or_none() -> None:
    assert mastery_ratio([]) is None
    assert mastery_ratio([(0, 0)]) is None
    assert mastery_ratio([(2, 4), (3, 4)]) == 0.625
