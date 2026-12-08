"""The exam series Lemely marks: a per-subject window and the two sentences outside it (L3)."""

from __future__ import annotations

from datetime import date

import pytest

from lemely.core import coverage_window as cw

TODAY = date(2026, 12, 8)


def test_every_subject_starts_in_2019() -> None:
    assert cw.first_year("0580") == 2019
    assert cw.first_year("0610") == 2019
    assert cw.first_year("never-heard-of-it") == 2019


def test_a_subject_can_start_later(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(cw.FIRST_YEAR_BY_SUBJECT, "0610", 2023)
    assert cw.first_year("0610") == 2023
    assert cw.first_year("0580") == 2019
    assert cw.classify("0610", "caie", "may_june", 2022, today=TODAY) == "too_old"
    assert cw.classify("0580", "caie", "may_june", 2022, today=TODAY) == "in_window"


@pytest.mark.parametrize(
    ("month", "year", "verdict"),
    [
        ("oct_nov", 2018, "too_old"),
        ("may_june", 2018, "too_old"),
        ("feb_mar", 2019, "in_window"),
        ("may_june", 2019, "in_window"),
        ("oct_nov", 2025, "in_window"),
        ("feb_mar", 2026, "in_window"),
        ("may_june", 2026, "in_window"),
        ("oct_nov", 2026, "too_new"),
        ("may_june", 2027, "too_new"),
    ],
)
def test_the_window_runs_from_2019_to_the_latest_published_series(
    month: str, year: int, verdict: str
) -> None:
    assert cw.classify("0580", "caie", month, year, today=TODAY) == verdict


@pytest.mark.parametrize(
    ("month", "year", "first_day"),
    [
        ("feb_mar", 2025, date(2025, 6, 1)),
        ("may_june", 2025, date(2025, 9, 1)),
        ("oct_nov", 2025, date(2026, 2, 1)),
    ],
)
def test_a_series_is_published_on_the_d15_date_and_not_a_day_before(
    month: str, year: int, first_day: date
) -> None:
    before = date.fromordinal(first_day.toordinal() - 1)
    assert cw.classify("0580", "caie", month, year, today=before) == "too_new"
    assert cw.classify("0580", "caie", month, year, today=first_day) == "in_window"


def test_the_end_of_the_window_rolls_with_the_calendar() -> None:
    assert cw.classify("0580", "caie", "oct_nov", 2026, today=date(2027, 1, 31)) == "too_new"
    assert cw.classify("0580", "caie", "oct_nov", 2026, today=date(2027, 2, 1)) == "in_window"


def test_the_default_entry_holds_pearsons_newest_series_back() -> None:
    # Owner confirmation pending (2026-12-08): flipping it is this one entry, and this one pin.
    assert cw.NOT_PUBLIC_FROM == {"edexcel": (2026, "may_june")}


def test_pearson_newest_series_count_as_too_new_until_the_entry_is_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Centre-restricted: published on the calendar, but not for the public.
    monkeypatch.setattr(cw, "NOT_PUBLIC_FROM", {"edexcel": (2026, "may_june")})
    assert cw.classify("4MA1", "edexcel", "may_june", 2026, today=TODAY) == "too_new"
    assert cw.classify("4MA1", "edexcel", "oct_nov", 2026, today=TODAY) == "too_new"
    assert cw.classify("4MA1", "edexcel", "oct_nov", 2025, today=TODAY) == "in_window"
    assert cw.classify("0580", "caie", "may_june", 2026, today=TODAY) == "in_window"
    # One data entry to flip.
    monkeypatch.setattr(cw, "NOT_PUBLIC_FROM", {})
    assert cw.classify("4MA1", "edexcel", "may_june", 2026, today=TODAY) == "in_window"


def test_a_session_the_board_never_published_is_not_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cw.is_unpublished("0580", "s20") is False
    monkeypatch.setattr(cw, "NOT_PUBLISHED", frozenset({("0580", "s20")}))
    assert cw.is_unpublished("0580", "s20") is True
    assert cw.is_unpublished("0610", "s20") is False


def test_each_sentence_is_its_own_and_names_no_missing_data() -> None:
    old = cw.refusal("0580", "caie", "May/June", 2018, today=TODAY)
    new = cw.refusal("0580", "caie", "Oct/Nov", 2026, today=TODAY)
    assert old == "We mark papers from 2019 onwards. Try a more recent paper."
    assert new == "The mark scheme for this paper isn't out yet. Try again after it's published."
    assert {old, new} <= cw.WINDOW_REFUSAL_MESSAGES
    for sentence in (old, new):
        assert sentence is not None
        assert "no mark scheme" not in sentence.lower()
        assert "went wrong" not in sentence.lower()


def test_the_old_sentence_names_the_subjects_own_first_year(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(cw.FIRST_YEAR_BY_SUBJECT, "0610", 2023)
    assert cw.refusal("0610", "caie", "May/June", 2020, today=TODAY) == (
        "We mark papers from 2023 onwards. Try a more recent paper."
    )


def test_every_sentence_a_subject_could_be_told_is_a_known_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The progress screen shows a stored refusal only if its text is one of these.
    monkeypatch.setitem(cw.FIRST_YEAR_BY_SUBJECT, "0610", 2023)
    told = cw.refusal("0610", "caie", "May/June", 2020, today=TODAY)
    assert told in cw.window_refusal_messages()
    assert cw.window_refusal_messages() >= cw.WINDOW_REFUSAL_MESSAGES


@pytest.mark.parametrize(
    ("month", "year"),
    [("Specimen", 2018), ("Specimen", 2030), ("May/June", None)],
)
def test_what_cannot_be_placed_in_a_series_is_never_refused(month: str, year: int | None) -> None:
    assert cw.refusal("0580", "caie", month, year, today=TODAY) is None


def test_a_paper_inside_the_window_is_never_refused() -> None:
    assert cw.refusal("0580", "caie", "May/June", 2023, today=TODAY) is None
    assert cw.refusal("0580", None, "May/June", 2023, today=TODAY) is None
