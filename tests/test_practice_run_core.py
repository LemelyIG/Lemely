"""Pure helpers behind the practice run (L3): combo, resume, topics, points, mastery."""

from __future__ import annotations

from lemely.core.practice_run import (
    CheckPoint,
    check_points,
    combo_stats,
    covered_topics,
    focus_topic,
    mastery_ratio,
    resume_index,
)


def test_combo_counts_consecutive_full_marks_and_keeps_the_best_run() -> None:
    assert combo_stats([]) == (0, 0)
    assert combo_stats([(1, 1), (2, 2), (3, 3)]) == (3, 3)
    assert combo_stats([(1, 1), (2, 2), (1, 3), (1, 1)]) == (1, 2)
    assert combo_stats([(1, 1), (0, 2)]) == (0, 1)


def test_a_zero_mark_question_never_counts_as_full() -> None:
    assert combo_stats([(0, 0)]) == (0, 0)


def test_resume_picks_the_first_unchecked_question_after_the_last_checked_one() -> None:
    assert resume_index([]) == 0
    assert resume_index([False, False, False]) == 0
    assert resume_index([True, True, False, False]) == 2
    # Q2 was skipped; the student was last on Q3, so resume moves on to Q4.
    assert resume_index([True, False, True, False]) == 3
    # Nothing after the last checked one: go back to the first gap.
    assert resume_index([True, False, True]) == 1
    # Everything checked: land on the last question.
    assert resume_index([True, True]) == 1


def test_focus_topic_prefers_one_included_topic_then_one_question_topic() -> None:
    assert focus_topic(["Vectors"], ["Vectors", "Algebra"]) == "Vectors"
    assert focus_topic([], ["Vectors", "Vectors", None]) == "Vectors"
    assert focus_topic([], ["Vectors", "Algebra"]) is None
    assert focus_topic(["Vectors", "Algebra"], ["Vectors"]) == "Vectors"
    assert focus_topic([], [None, None]) is None


def test_covered_topics_keeps_first_seen_order_without_blanks() -> None:
    assert covered_topics(["Magnitude", None, "Parallel", "Magnitude"]) == ("Magnitude", "Parallel")


def test_check_points_joins_verdicts_to_scheme_text_by_position() -> None:
    corrected = {
        "point_verdicts": [
            {"point_id": "p1", "verdict": "awarded", "note": ""},
            {"point_id": "p2", "verdict": "awarded", "note": ""},
            {"point_id": "p3", "verdict": "withheld", "note": "Give 9.22 (3 s.f.)"},
            {"point_id": "p3", "verdict": "awarded", "note": "duplicate, ignored"},
        ]
    }
    points = check_points(["2a - b = (7, 6)", "Method for magnitude", "9.22"], corrected)
    assert points == (
        CheckPoint(text="2a - b = (7, 6)", verdict="awarded", note=None),
        CheckPoint(text="Method for magnitude", verdict="awarded", note=None),
        CheckPoint(text="9.22", verdict="withheld", note="Give 9.22 (3 s.f.)"),
    )


def test_check_points_falls_back_to_matched_point_ids() -> None:
    points = check_points(["A", "B"], {"point_verdicts": [], "matched_point_ids": ["p2"]})
    assert [p.verdict for p in points] == ["withheld", "awarded"]


def test_check_points_is_empty_when_the_marker_said_nothing_per_point() -> None:
    assert check_points(["A", "B"], {"point_verdicts": [], "matched_point_ids": []}) == ()
    assert check_points(["A"], None) == ()
    assert check_points([], {"matched_point_ids": ["p1"]}) == ()


def test_mastery_ratio_is_marks_over_maximum_or_none() -> None:
    assert mastery_ratio([]) is None
    assert mastery_ratio([(0, 0)]) is None
    assert mastery_ratio([(2, 4), (3, 4)]) == 0.625
