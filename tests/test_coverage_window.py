"""The exam series Lemely marks: a per-subject window and the two sentences outside it (L3)."""

from __future__ import annotations

from datetime import date

import pytest

from lemely.core import coverage_window as cw
from lemely.db.catalogue_repo import PAPER_REFUSAL_MESSAGES

TODAY = date(2026, 12, 8)


#: The IGCSE sciences, IGCSE Mathematics and the Pearson mathematics subjects start in 2016
#: (owner, 2026-12-12 ingestion run, T0.3a). O Level Chemistry keeps its 2023 launch start
#: (owner decision 149). Every other subject keeps the window that starts in 2019.
FROM_2016 = ("0580", "0610", "0620", "0625", "4MA1", "4WM")
LATER_START = ("5070",)
FROM_2019 = ("0606", "9709")


def test_the_table_names_exactly_the_subjects_that_start_elsewhere() -> None:
    assert cw.FIRST_YEAR_BY_SUBJECT == {
        "0580": 2016,
        "0610": 2016,
        "0620": 2016,
        "0625": 2016,
        "4MA1": 2016,
        "4WM": 2016,
        "5070": 2023,
    }


@pytest.mark.parametrize("code", FROM_2016)
def test_the_sciences_and_mathematics_start_in_2016(code: str) -> None:
    assert cw.first_year(code) == 2016


def test_every_pearson_mathematics_profile_starts_in_2016() -> None:
    # A Pearson subject added later (International Advanced Level, GCE AS/A Level) is in the
    # 2016 backfill too: naming its profile without naming it in the table fails here.
    from lemely.io.det.profiles import _REGISTRY

    pearson = {code for code, profile in _REGISTRY.items() if profile.level == "pearson"}
    assert pearson >= {"4MA1", "4WM"}
    for code in pearson:
        assert cw.first_year(code) == 2016, code


@pytest.mark.parametrize("code", LATER_START)
def test_o_level_chemistry_starts_in_2023(code: str) -> None:
    assert cw.first_year(code) == 2023


@pytest.mark.parametrize("code", [*FROM_2019, "never-heard-of-it"])
def test_every_other_subject_starts_in_2019(code: str) -> None:
    assert cw.first_year(code) == 2019


def test_a_subject_can_start_later(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(cw.FIRST_YEAR_BY_SUBJECT, "9999", 2024)
    assert cw.first_year("9999") == 2024
    assert cw.first_year("0606") == 2019
    assert cw.classify("9999", "caie", "may_june", 2023, today=TODAY) == "too_old"
    assert cw.classify("0606", "caie", "may_june", 2023, today=TODAY) == "in_window"


@pytest.mark.parametrize("code", LATER_START)
@pytest.mark.parametrize(
    ("month", "year", "verdict"),
    [
        ("may_june", 2019, "too_old"),
        ("oct_nov", 2021, "too_old"),
        ("feb_mar", 2022, "too_old"),
        ("may_june", 2022, "too_old"),
        ("oct_nov", 2022, "too_old"),
        ("feb_mar", 2023, "in_window"),
        ("may_june", 2023, "in_window"),
        ("oct_nov", 2025, "in_window"),
        ("may_june", 2026, "in_window"),
        ("oct_nov", 2026, "too_new"),
    ],
)
def test_o_level_chemistry_window_runs_from_2023(
    code: str, month: str, year: int, verdict: str
) -> None:
    assert cw.classify(code, "caie", month, year, today=TODAY) == verdict


@pytest.mark.parametrize("code", LATER_START)
def test_an_o_level_chemistry_paper_before_2023_is_told_2023_onwards(code: str) -> None:
    told = "We mark papers from 2023 onwards. Try a more recent paper."
    for label, year in (("May/June", 2022), ("Oct/Nov", 2019), ("Feb/Mar", 2021)):
        assert cw.refusal(code, "caie", label, year, today=TODAY) == told
    assert cw.refusal(code, "caie", "May/June", 2023, today=TODAY) is None
    # An own scheme still lifts the too-old refusal (owner decision 147).
    assert cw.refusal(code, "caie", "May/June", 2022, today=TODAY, own_scheme=True) is None


@pytest.mark.parametrize("code", ["0580", "0610", "0620", "0625"])
def test_the_igcse_sciences_and_mathematics_mark_from_2016(code: str) -> None:
    told = "We mark papers from 2016 onwards. Try a more recent paper."
    assert cw.classify(code, "caie", "oct_nov", 2015, today=TODAY) == "too_old"
    assert cw.refusal(code, "caie", "Oct/Nov", 2015, today=TODAY) == told
    assert cw.refusal(code, "caie", "Oct/Nov", 2015, today=TODAY, own_scheme=True) is None
    for month, year in (("feb_mar", 2016), ("may_june", 2017), ("oct_nov", 2018)):
        assert cw.classify(code, "caie", month, year, today=TODAY) == "in_window"
    for label, year in (("Feb/Mar", 2016), ("May/June", 2018), ("Oct/Nov", 2022)):
        assert cw.refusal(code, "caie", label, year, today=TODAY) is None
    assert cw.classify(code, "caie", "oct_nov", 2026, today=TODAY) == "too_new"


@pytest.mark.parametrize("code", ["0606", "9709"])
def test_the_other_cambridge_subjects_keep_the_2019_window(code: str) -> None:
    told = "We mark papers from 2019 onwards. Try a more recent paper."
    assert cw.classify(code, "caie", "may_june", 2018, today=TODAY) == "too_old"
    assert cw.refusal(code, "caie", "May/June", 2018, today=TODAY) == told
    for month, year in (("feb_mar", 2019), ("may_june", 2020), ("oct_nov", 2022)):
        assert cw.classify(code, "caie", month, year, today=TODAY) == "in_window"
    assert cw.refusal(code, "caie", "May/June", 2022, today=TODAY) is None


@pytest.mark.parametrize("code", ["4MA1", "4WM"])
def test_pearson_mathematics_marks_from_2016_january_included(code: str) -> None:
    told = "We mark papers from 2016 onwards. Try a more recent paper."
    assert cw.classify(code, "edexcel", "oct_nov", 2015, today=TODAY) == "too_old"
    assert cw.refusal(code, "edexcel", "Oct/Nov", 2015, today=TODAY) == told
    for month, year in (("january", 2016), ("may_june", 2017), ("oct_nov", 2022)):
        assert cw.classify(code, "edexcel", month, year, today=TODAY) == "in_window"
    # The newest series stay held back (owner decision 123).
    assert cw.classify(code, "edexcel", "may_june", 2026, today=TODAY) == "too_new"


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
    assert cw.classify("0606", "caie", month, year, today=TODAY) == verdict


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
    # Owner decision 123: Pearson's June 2026 onward are held back.
    # Flipping it is this one entry and this one pin.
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
    monkeypatch.setattr(cw, "NOT_PUBLISHED", frozenset({("0580", "s20", None)}))
    assert cw.is_unpublished("0580", "s20") is True
    assert cw.is_unpublished("0580", "s20", "41") is True
    assert cw.is_unpublished("0610", "s20") is False


def test_the_default_entries_are_the_two_papers_no_source_has() -> None:
    # Owner decision 128. Mirrors corpus/coverage-exceptions.json on the L1 content PR (#461).
    assert set(cw.NOT_PUBLISHED) == {("0580", "s26", "41"), ("0625", "s20", "33")}
    # Decision 131: of the two, only paper 33 of 0625 will never be published.
    assert set(cw.NEVER_PUBLISHED) == {("0625", "s20", "33")}
    assert cw.NEVER_PUBLISHED <= cw.NOT_PUBLISHED


def test_a_paper_that_will_never_be_published_is_hidden_not_refused() -> None:
    named = {"paper_number": 3, "paper_variant": 3, "today": TODAY}
    assert cw.refusal("0625", "caie", "May/June", 2020, **named) is None
    assert cw.is_hidden("0625", "may_june", 2020, 3, 3) is True
    # A paper whose scheme is only not out yet is refused, not hidden.
    assert cw.is_hidden("0580", "may_june", 2026, 4, 1) is False
    assert cw.is_hidden("0625", "may_june", 2020, 3, 2) is False
    assert cw.is_hidden("0625", "may_june", None, 3, 3) is False
    assert cw.is_hidden("0625", "specimen", 2020, 3, 3) is False


def test_one_paper_no_source_has_is_told_it_is_not_out_yet() -> None:
    named = {"paper_number": 4, "paper_variant": 1, "today": TODAY}
    assert cw.refusal("0580", "caie", "May/June", 2026, **named) == cw.PAPER_TOO_NEW_MESSAGE
    # Its sibling variants, and the same paper of another session, go ahead.
    sibling = {**named, "paper_variant": 2}
    assert cw.refusal("0580", "caie", "May/June", 2026, **sibling) is None
    assert cw.refusal("0580", "caie", "May/June", 2025, **named) is None
    # A caller that does not name the paper is not refused: nothing says which paper it is.
    assert cw.refusal("0580", "caie", "May/June", 2026, today=TODAY) is None


def test_each_sentence_is_its_own_and_names_no_missing_data() -> None:
    old = cw.refusal("0606", "caie", "May/June", 2018, today=TODAY)
    new = cw.refusal("0580", "caie", "Oct/Nov", 2026, today=TODAY)
    assert old == "We mark papers from 2019 onwards. Try a more recent paper."
    assert new == "The mark scheme for this paper isn't out yet. Try again after it's published."
    assert {old, new} <= cw.WINDOW_REFUSAL_MESSAGES
    for sentence in (old, new):
        assert sentence is not None
        assert "no mark scheme" not in sentence.lower()
        assert "went wrong" not in sentence.lower()


def test_the_old_sentence_names_the_subjects_own_first_year() -> None:
    assert cw.refusal("5070", "caie", "May/June", 2020, today=TODAY) == (
        "We mark papers from 2023 onwards. Try a more recent paper."
    )
    assert cw.refusal("0606", "caie", "May/June", 2018, today=TODAY) == (
        "We mark papers from 2019 onwards. Try a more recent paper."
    )
    assert cw.refusal("0610", "caie", "May/June", 2015, today=TODAY) == (
        "We mark papers from 2016 onwards. Try a more recent paper."
    )


def test_every_sentence_a_subject_could_be_told_is_a_known_refusal() -> None:
    # The progress screen shows a stored refusal only if its text is one of these.
    for code, board, year in (
        ("5070", "caie", 2020),
        ("0610", "caie", 2015),
        ("4MA1", "edexcel", 2015),
    ):
        told = cw.refusal(code, board, "May/June", year, today=TODAY)
        assert told in cw.window_refusal_messages()
    assert cw.window_refusal_messages() >= cw.WINDOW_REFUSAL_MESSAGES


def test_the_refusal_set_holds_every_too_old_sentence_and_the_too_new_one() -> None:
    # 2023 stays even with no subject left at it but 5070: a refusal stored while 0610 started
    # in 2023 must still be shown as it was written.
    assert cw.window_refusal_messages() == frozenset(
        {
            "We mark papers from 2016 onwards. Try a more recent paper.",
            "We mark papers from 2019 onwards. Try a more recent paper.",
            "We mark papers from 2023 onwards. Try a more recent paper.",
            "The mark scheme for this paper isn't out yet. Try again after it's published.",
        }
    )


def test_the_marking_refusal_set_carries_every_too_old_sentence() -> None:
    # `marking.py` and `marking_progress.py` show a stored refusal only when its text is in this
    # set; a sentence missing here would reach the person as an unknown error.
    assert cw.window_refusal_messages() <= PAPER_REFUSAL_MESSAGES
    for year in (2016, 2019, 2023):
        assert cw.too_old_message(year) in PAPER_REFUSAL_MESSAGES


@pytest.mark.parametrize(
    ("month", "year"),
    [("Specimen", 2018), ("Specimen", 2030), ("May/June", None)],
)
def test_what_cannot_be_placed_in_a_series_is_never_refused(month: str, year: int | None) -> None:
    assert cw.refusal("0580", "caie", month, year, today=TODAY) is None


def test_a_paper_inside_the_window_is_never_refused() -> None:
    assert cw.refusal("0580", "caie", "May/June", 2023, today=TODAY) is None
    assert cw.refusal("0580", None, "May/June", 2023, today=TODAY) is None


def test_january_is_a_series_for_pearson_only() -> None:
    assert cw.months_for("edexcel") == ("january", "feb_mar", "may_june", "oct_nov")
    assert cw.months_for("caie") == ("feb_mar", "may_june", "oct_nov")
    assert cw.months_for(None) == ("feb_mar", "may_june", "oct_nov")


@pytest.mark.parametrize(
    ("year", "today", "verdict"),
    [
        (2015, TODAY, "too_old"),
        (2016, TODAY, "in_window"),
        (2023, date(2023, 3, 31), "too_new"),
        (2023, date(2023, 4, 1), "in_window"),
    ],
)
def test_a_january_series_is_judged_like_any_other(year: int, today: date, verdict: str) -> None:
    assert cw.published_on("january", 2023) == date(2023, 4, 1)
    assert cw.classify("4MA1", "edexcel", "january", year, today=today) == verdict


def test_january_sorts_before_the_other_series_of_its_year(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The restricted run starts in May/June 2026: that year's January is before it.
    monkeypatch.setattr(cw, "NOT_PUBLIC_FROM", {"edexcel": (2026, "may_june")})
    assert cw.classify("4MA1", "edexcel", "january", 2026, today=TODAY) == "in_window"
    assert cw.classify("4MA1", "edexcel", "may_june", 2026, today=TODAY) == "too_new"


def test_an_own_scheme_lifts_the_too_old_refusal_only() -> None:
    # Owner decision 147.
    assert cw.refusal("0606", "caie", "May/June", 2017, today=TODAY) == cw.PAPER_TOO_OLD_MESSAGE
    assert cw.refusal("0606", "caie", "May/June", 2017, today=TODAY, own_scheme=True) is None
    assert (
        cw.refusal("0580", "caie", "Oct/Nov", 2026, today=TODAY, own_scheme=True)
        == cw.PAPER_TOO_NEW_MESSAGE
    )
    named = {"today": TODAY, "paper_number": 4, "paper_variant": 1, "own_scheme": True}
    assert cw.refusal("0580", "caie", "May/June", 2026, **named) == cw.PAPER_TOO_NEW_MESSAGE
