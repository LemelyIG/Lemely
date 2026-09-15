"""Tests for :mod:`lemely.core.quests` — pure quest definitions and derivation (D1c)."""

from __future__ import annotations

from lemely.core.quests import (
    QUEST_DEFINITIONS,
    QUEST_XP,
    derive_progress,
    is_complete,
)


def test_exactly_three_quest_definitions_one_per_kind() -> None:
    assert len(QUEST_DEFINITIONS) == 3
    assert {d.kind for d in QUEST_DEFINITIONS} == {
        "mark_paper",
        "review_cards",
        "complete_practice",
    }


def test_copy_and_targets_match_the_spec_literally() -> None:
    by_kind = {d.kind: d for d in QUEST_DEFINITIONS}
    assert by_kind["mark_paper"].title == "Mark one paper"
    assert by_kind["mark_paper"].target == 1
    assert by_kind["mark_paper"].source == "paper_corrected"

    assert by_kind["review_cards"].title == "Review 10 flashcards"
    assert by_kind["review_cards"].target == 10
    assert by_kind["review_cards"].source == "flashcard_reviewed"

    assert by_kind["complete_practice"].title == "Finish one practice set"
    assert by_kind["complete_practice"].target == 1
    assert by_kind["complete_practice"].source == "quiz_completed"


def test_no_quest_definition_counts_quest_completed() -> None:
    """A quest's own reward can never count towards completing it (D1c behaviour 1)."""
    assert all(d.source != "quest_completed" for d in QUEST_DEFINITIONS)


def test_derive_progress_on_zero_counts() -> None:
    states = derive_progress({})
    assert len(states) == 3
    assert all(state.progress == 0 for state in states)
    assert all(not is_complete(state) for state in states)


def test_derive_progress_caps_at_target_and_never_exceeds_it() -> None:
    states = derive_progress({"paper_corrected": 5, "flashcard_reviewed": 3, "quiz_completed": 1})
    by_kind = {state.kind: state for state in states}
    assert by_kind["mark_paper"].progress == 1  # target 1, 5 events -> capped
    assert is_complete(by_kind["mark_paper"])
    assert by_kind["review_cards"].progress == 3  # target 10, 3 events -> not capped
    assert not is_complete(by_kind["review_cards"])
    assert by_kind["complete_practice"].progress == 1
    assert is_complete(by_kind["complete_practice"])


def test_derive_progress_ignores_a_quest_completed_count() -> None:
    """Even if a caller mistakenly includes it, no definition's source matches it."""
    states = derive_progress({"quest_completed": 99})
    assert all(state.progress == 0 for state in states)


def test_derive_progress_is_pure_and_deterministic() -> None:
    counts = {"paper_corrected": 1, "flashcard_reviewed": 10, "quiz_completed": 0}
    assert derive_progress(counts) == derive_progress(counts)


def test_quest_xp_constant() -> None:
    assert QUEST_XP == 20
