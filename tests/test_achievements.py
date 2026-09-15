"""Tests for :mod:`lemely.core.achievements` — the three honest triggers, pure.

Each rule gets a positive, a negative, and an idempotence case (calling the
pure function twice on the same input yields the same candidates — actual
insert-idempotency against the DB is `tests/test_achievement_repo.py`'s job).
"""

from __future__ import annotations

from datetime import date

from lemely.core.achievements import (
    GradedPaper,
    WeeklyRank,
    comeback_candidates,
    subject_mastery_candidates,
    weekly_top3_candidate,
)

# ---------------------------------------------------------------------------
# subject_mastery
# ---------------------------------------------------------------------------


def test_subject_mastery_fires_once_at_the_third_a_grade_paper() -> None:
    papers = [
        GradedPaper("0625", "A", date(2026, 1, 1)),
        GradedPaper("0625", "A*", date(2026, 1, 8)),
        GradedPaper("0625", "A", date(2026, 1, 15)),
    ]
    candidates = subject_mastery_candidates(papers)
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.kind == "subject_mastery"
    assert candidate.subject_code == "0625"
    assert candidate.period_key == "2026-01-15"
    assert candidate.evidence["grades"] == ["A", "A*", "A"]
    assert candidate.evidence["recorded_ats"] == ["2026-01-01", "2026-01-08", "2026-01-15"]


def test_subject_mastery_does_not_fire_on_two_a_grades_or_a_mixed_subject() -> None:
    only_two = [
        GradedPaper("0625", "A", date(2026, 1, 1)),
        GradedPaper("0625", "A", date(2026, 1, 8)),
    ]
    assert subject_mastery_candidates(only_two) == []

    mixed_grades = [
        GradedPaper("0625", "A", date(2026, 1, 1)),
        GradedPaper("0625", "B", date(2026, 1, 8)),
        GradedPaper("0625", "A", date(2026, 1, 15)),
    ]
    assert subject_mastery_candidates(mixed_grades) == []

    different_subjects = [
        GradedPaper("0625", "A", date(2026, 1, 1)),
        GradedPaper("0620", "A", date(2026, 1, 8)),
        GradedPaper("0625", "A", date(2026, 1, 15)),
    ]
    assert subject_mastery_candidates(different_subjects) == []


def test_subject_mastery_a_fourth_a_paper_does_not_re_earn_it() -> None:
    papers = [
        GradedPaper("0625", "A", date(2026, 1, 1)),
        GradedPaper("0625", "A*", date(2026, 1, 8)),
        GradedPaper("0625", "A", date(2026, 1, 15)),
        GradedPaper("0625", "A", date(2026, 1, 22)),
    ]
    candidates = subject_mastery_candidates(papers)
    assert len(candidates) == 1
    assert candidates[0].period_key == "2026-01-15"


def test_subject_mastery_a_dip_then_recovery_earns_it_again_with_a_new_key() -> None:
    papers = [
        GradedPaper("0625", "A", date(2026, 1, 1)),
        GradedPaper("0625", "A", date(2026, 1, 8)),
        GradedPaper("0625", "A", date(2026, 1, 15)),
        GradedPaper("0625", "C", date(2026, 1, 22)),
        GradedPaper("0625", "A", date(2026, 1, 29)),
        GradedPaper("0625", "A", date(2026, 2, 5)),
        GradedPaper("0625", "A*", date(2026, 2, 12)),
    ]
    candidates = subject_mastery_candidates(papers)
    period_keys = [c.period_key for c in candidates]
    assert period_keys == ["2026-01-15", "2026-02-12"]


def test_subject_mastery_is_idempotent_on_repeated_calls() -> None:
    papers = [
        GradedPaper("0625", "A", date(2026, 1, 1)),
        GradedPaper("0625", "A*", date(2026, 1, 8)),
        GradedPaper("0625", "A", date(2026, 1, 15)),
    ]
    assert subject_mastery_candidates(papers) == subject_mastery_candidates(papers)


# ---------------------------------------------------------------------------
# weekly_top3
# ---------------------------------------------------------------------------


def test_weekly_top3_fires_when_ranked_in_the_top_three() -> None:
    boards = [
        WeeklyRank("global", None, 2, date(2026, 9, 7), date(2026, 9, 13)),
    ]
    candidate = weekly_top3_candidate(boards)
    assert candidate is not None
    assert candidate.kind == "weekly_top3"
    assert candidate.subject_code is None
    assert candidate.period_key == "2026-09-07"
    assert candidate.evidence == {
        "scope": "global",
        "scope_id": None,
        "week_start": "2026-09-07",
        "rank": 2,
    }


def test_weekly_top3_does_not_fire_below_rank_three_or_when_unranked() -> None:
    below_rank = [
        WeeklyRank("global", None, 4, date(2026, 9, 7), date(2026, 9, 13)),
    ]
    assert weekly_top3_candidate(below_rank) is None

    unranked = [
        WeeklyRank("global", None, None, date(2026, 9, 7), date(2026, 9, 13)),
        WeeklyRank("class", "class-1", None, date(2026, 9, 7), date(2026, 9, 13)),
    ]
    assert weekly_top3_candidate(unranked) is None


def test_weekly_top3_is_idempotent_on_repeated_calls() -> None:
    boards = [
        WeeklyRank("global", None, 1, date(2026, 9, 7), date(2026, 9, 13)),
    ]
    assert weekly_top3_candidate(boards) == weekly_top3_candidate(boards)


# ---------------------------------------------------------------------------
# comeback
# ---------------------------------------------------------------------------


def test_comeback_fires_on_a_gap_of_at_least_fourteen_days() -> None:
    dates = [date(2026, 1, 1), date(2026, 1, 17)]
    candidates = comeback_candidates(dates)
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.kind == "comeback"
    assert candidate.subject_code is None
    assert candidate.period_key == "2026-01-17"
    assert candidate.evidence == {"gap_days": 16, "returned_on": "2026-01-17"}


def test_comeback_does_not_fire_on_a_gap_under_fourteen_days() -> None:
    dates = [date(2026, 1, 1), date(2026, 1, 10)]
    assert comeback_candidates(dates) == []


def test_comeback_is_idempotent_on_repeated_calls() -> None:
    dates = [date(2026, 1, 1), date(2026, 1, 17), date(2026, 3, 1)]
    assert comeback_candidates(dates) == comeback_candidates(dates)
