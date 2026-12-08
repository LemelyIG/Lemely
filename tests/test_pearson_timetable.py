"""Pearson Edexcel exam timetable: reading the two views, Egypt's slots, the file (L9e).

The PDFs are not in the repo, so the reader runs on text lines laid out like Pearson's
(`pdfplumber` text of the week view and the subject view). The committed exam-date file is
checked against the console's own row model.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from lemely.reference_admin.datasets.exam_dates import ExamDateKind, ExamDatePayload
from lemely.reference_admin.sources import pearson_timetable as tt

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

IMPORTS = Path(__file__).resolve().parents[1] / "reference-imports" / "pearson"
URL = "https://qualifications.pearson.com/content/dam/pdf/Support/x.pdf"
SLOTS = tt.Slots("11:00", "15:30", 2)
TODAY = date(2026, 12, 8)

#: (printed date, exam code, component, title, slot, duration) of a main-paper summer 2027 sitting.
SUMMER = [
    ("Friday 14 May", "4MA1", "1F", "Paper 1F Foundation Tier", "Morning", "2h 00m"),
    ("Friday 14 May", "4MA1", "1H", "Paper 1H Higher Tier", "Morning", "2h 00m"),
    ("Friday 14 May", "4WM1F", "01", "Unit 1F Foundation Tier", "Morning", "2h 00m"),
    ("Friday 14 May", "4WM1H", "01", "Unit 1H Higher Tier", "Morning", "2h 00m"),
    ("Thursday 27 May", "4MA1", "2F", "Paper 2F Foundation Tier", "Afternoon", "1h 30m"),
    ("Thursday 27 May", "4MA1", "2H", "Paper 2H Higher Tier", "Morning", "2h 00m"),
    ("Thursday 27 May", "4WM2F", "01", "Unit 2F Foundation Tier", "Morning", "2h 00m"),
    ("Thursday 27 May", "4WM2H", "01", "Unit 2H Higher Tier", "Morning", "2h 00m"),
]
HEADING = "Summer 2027 Examination Timetable - FINAL"


def _kind(code: str) -> str:
    return "Linear" if code == "4MA1" else "Modular"


def lines(
    papers: Sequence[tuple[str, str, str, str, str, str]] = tuple(SUMMER),
    *,
    heading: str = HEADING,
    r_paper: bool = False,
    subject_papers: Sequence[tuple[str, str, str, str, str, str]] | None = None,
) -> list[str]:
    """A timetable's text: a cover, other subjects, the week view, then the subject view."""
    other = ("Friday 14 May 4AA1 01 Arabic Paper 1: Reading Afternoon 2h 15m",)
    week = [
        f"{day} {code} {comp} Mathematics A ({_kind(code)}) {title} {slot} {dur}"
        for day, code, comp, title, slot, dur in papers
    ]
    by_subject = papers if subject_papers is None else subject_papers
    subject = [
        f"Mathematics A ({_kind(code)}) {code} {comp} {title} {day} {slot} {dur}"
        for day, code, comp, title, slot, dur in by_subject
    ]
    cover = ["Pearson Edexcel", "Secondary Education" + (" (R Paper)" if r_paper else "")]
    if r_paper:
        cover.append(
            "Pearson Edexcel International General Certificate of Secondary Education (R Paper)"
        )
    return [
        *cover,
        "Summer 2027",
        "FINAL",
        heading,
        "Week 1",
        *other,
        *week,
        "Subject view",
        *subject,
    ]


def parse(**kwargs: Any) -> tt.ParsedTimetable:
    return tt.parse_timetable(lines(**kwargs))


# --- a clean read -----------------------------------------------------------------------------


def test_a_clean_timetable_yields_every_mathematics_paper_with_date_slot_and_duration() -> None:
    parsed = parse()
    assert parsed.problems == ()
    assert (parsed.series, parsed.year, parsed.status, parsed.r_paper) == (
        "may_june",
        2027,
        "FINAL",
        False,
    )
    papers = {(p.subject_code, p.label): p for p in parsed.papers}
    assert len(papers) == 8
    paper = papers["4MA1", "2F"]
    assert (paper.paper_number, paper.tier, paper.reserve) == (2, "F", False)
    assert (paper.exam_date, paper.slot, paper.duration_minutes) == (
        date(2027, 5, 27),
        "Afternoon",
        90,
    )
    unit = papers["4WM", "1H"]
    assert (unit.paper_number, unit.exam_date) == (1, date(2027, 5, 14))


def test_the_other_subjects_rows_are_not_judged() -> None:
    parsed = parse()
    assert all(p.subject_code in {"4MA1", "4WM"} for p in parsed.papers)


def test_the_provisional_november_title_is_read_in_its_own_word_order() -> None:
    heading = "Examination Timetable November 2027 - PROVISIONAL"
    papers = [
        ("Wednesday 03 November", "4MA1", "1F", "Paper 1F Foundation Tier", "Morning", "2h 00m")
    ]
    parsed = parse(heading=heading, papers=papers)
    assert parsed.problems == ()
    assert (parsed.series, parsed.year, parsed.status) == ("oct_nov", 2027, "PROVISIONAL")
    assert parsed.papers[0].exam_date == date(2027, 11, 3)


def test_an_r_paper_timetable_reads_the_reserve_papers() -> None:
    papers = [
        ("Friday 14 May", "4MA1", "1FR", "Paper 1FR Foundation Tier", "Morning", "2h 00m"),
        ("Friday 14 May", "4WM1H", "01R", "Unit 1HR Higher Tier", "Morning", "2h 00m"),
    ]
    parsed = parse(papers=papers, r_paper=True)
    assert parsed.problems == ()
    assert parsed.r_paper
    assert {(p.subject_code, p.label, p.reserve) for p in parsed.papers} == {
        ("4MA1", "1FR", True),
        ("4WM", "1HR", True),
    }


# --- what is refused --------------------------------------------------------------------------


def _refused(parsed: tt.ParsedTimetable, fragment: str) -> None:
    assert parsed.papers == ()
    assert any(fragment in problem.message for problem in parsed.problems), parsed.problems


def test_a_paper_missing_from_the_subject_view_refuses_the_document() -> None:
    _refused(parse(subject_papers=SUMMER[1:]), "only one of the week and subject views")


def test_views_that_disagree_on_the_date_refuse_the_document() -> None:
    changed = [("Friday 14 May", *SUMMER[0][1:]), *SUMMER[1:]]
    swapped = [("Thursday 27 May", *SUMMER[0][1:]), *SUMMER[1:]]
    _refused(parse(papers=changed, subject_papers=swapped), "disagree")


def test_views_that_disagree_on_the_slot_or_duration_refuse_the_document() -> None:
    afternoon = [(*SUMMER[0][:4], "Afternoon", SUMMER[0][5]), *SUMMER[1:]]
    _refused(parse(subject_papers=afternoon), "disagree")
    shorter = [(*SUMMER[0][:5], "1h 30m"), *SUMMER[1:]]
    _refused(parse(subject_papers=shorter), "disagree")


def test_a_weekday_that_is_wrong_for_the_date_refuses_the_document() -> None:
    wrong = [("Saturday 14 May", *SUMMER[0][1:]), *SUMMER[1:]]
    parsed = parse(papers=wrong, subject_papers=wrong)
    _refused(parsed, "is a Friday in 2027")


def test_a_date_outside_the_series_window_refuses_the_document() -> None:
    september = [("Wednesday 01 September", *SUMMER[0][1:]), *SUMMER[1:]]
    _refused(parse(papers=september, subject_papers=september), "outside the series window")


def test_a_paper_printed_twice_in_a_view_refuses_the_document() -> None:
    _refused(parse(papers=[*SUMMER, SUMMER[0]]), "printed twice")


def test_a_title_that_disagrees_with_the_code_refuses_the_document() -> None:
    wrong_tier = [(*SUMMER[0][:3], "Paper 1F Higher Tier", *SUMMER[0][4:]), *SUMMER[1:]]
    _refused(parse(papers=wrong_tier, subject_papers=wrong_tier), "tier")
    wrong_paper = [(*SUMMER[0][:3], "Paper 1H Higher Tier", *SUMMER[0][4:]), *SUMMER[1:]]
    _refused(parse(papers=wrong_paper, subject_papers=wrong_paper), "does not match")
    odd = [(*SUMMER[0][:2], "2F", *SUMMER[0][3:]), *SUMMER[1:]]
    _refused(parse(papers=odd, subject_papers=odd), "does not match")


def test_a_reserve_paper_in_a_main_timetable_refuses_the_document() -> None:
    reserve = [("Friday 14 May", "4MA1", "1FR", "Paper 1FR Foundation Tier", "Morning", "2h 00m")]
    _refused(parse(papers=reserve), "R-paper flag")


def test_a_title_that_is_missing_or_ambiguous_refuses_the_document() -> None:
    text = lines()
    missing = [line for line in text if line != HEADING]
    parsed = tt.parse_timetable(missing)
    _refused(parsed, "not unambiguous")
    assert parsed.series is None
    two = [*text, "November 2026 Examination Timetable - FINAL"]
    _refused(tt.parse_timetable(two), "not unambiguous")


def test_a_document_with_no_mathematics_paper_is_refused() -> None:
    parsed = tt.parse_timetable([HEADING, "Friday 14 May 4AA1 01 Arabic Paper 1 Morning 2h 15m"])
    _refused(parsed, "no Mathematics A paper")


# --- Egypt's slots ----------------------------------------------------------------------------


def test_egypts_row_in_the_may_june_document_gives_the_two_clock_times() -> None:
    row = ["Egypt Africa 2:00 9.00 11.00 13.30 15.30", "Algeria Africa 0:00 9.00 9.00 13.30 13.30"]
    assert tt.parse_egypt_slots(row) == SLOTS


def test_egypts_row_in_the_november_document_is_read_with_the_uk_morning_cell_apart() -> None:
    assert tt.parse_egypt_slots(["Egypt Africa 2.00 11.00 13.30 15.30"]) == SLOTS


def test_a_release_time_after_the_row_is_ignored() -> None:
    assert tt.parse_egypt_slots(["Egypt Africa 2:00 9.00 11.00 13.30 15.30 17.30"]) == SLOTS


@pytest.mark.parametrize(
    "row",
    [
        "Egypt Africa 2:00 9.00 12.00 13.30 15.30",  # morning is not 9:00 + 2 h
        "Egypt Africa 2:00 9.00 11.00 13.30 16.30",  # afternoon is not 13:30 + 2 h
        "Egypt Africa 2:30 9.00 11.30 13.30 16.00",  # a half-hour offset is not a zone Egypt uses
        "Egypt Africa 2:00 11.00",  # too few cells to check
    ],
)
def test_an_egypt_row_that_does_not_add_up_gives_no_slots(row: str) -> None:
    assert tt.parse_egypt_slots([row]) is None


def test_no_egypt_row_or_two_different_ones_give_no_slots() -> None:
    assert tt.parse_egypt_slots(["Algeria Africa 0:00 9.00 9.00 13.30 13.30"]) is None
    assert (
        tt.parse_egypt_slots(
            ["Egypt Africa 2:00 9.00 11.00 13.30 15.30", "Egypt Africa 3:00 9.00 12.00 13.30 16.30"]
        )
        is None
    )


# --- planning ---------------------------------------------------------------------------------


def test_a_final_future_main_timetable_becomes_egypt_zone_rows_with_clock_times() -> None:
    plan = tt.plan_timetable(parse(), SLOTS, URL, TODAY)
    assert plan.problems == ()
    assert plan.held_back == ()
    assert len(plan.rows) == 8
    assert plan.rows[0] == {
        "subjectCode": "4MA1",
        "sessionMonth": "may_june",
        "sessionYear": 2027,
        "paperNumber": 1,
        "paperVariant": "1F",
        "zone": "3",
        "examDate": "2027-05-14",
        "startsAtLocal": "11:00",
        "durationMinutes": 120,
        "source": URL,
    }
    afternoon = next(
        r for r in plan.rows if r["paperVariant"] == "2F" and r["subjectCode"] == "4MA1"
    )
    assert (afternoon["startsAtLocal"], afternoon["durationMinutes"]) == ("15:30", 90)


def test_a_provisional_timetable_is_held_back() -> None:
    heading = "Examination Timetable November 2027 - PROVISIONAL"
    papers = [
        ("Wednesday 03 November", "4MA1", "1F", "Paper 1F Foundation Tier", "Morning", "2h 00m")
    ]
    plan = tt.plan_timetable(parse(heading=heading, papers=papers), SLOTS, URL, TODAY)
    assert plan.rows == ()
    assert plan.held_back == ("oct_nov 2027: provisional",)


def test_the_r_paper_timetable_is_held_back_because_egypt_sits_the_main_papers() -> None:
    papers = [("Friday 14 May", "4MA1", "1FR", "Paper 1FR Foundation Tier", "Morning", "2h 00m")]
    plan = tt.plan_timetable(parse(papers=papers, r_paper=True), SLOTS, URL, TODAY)
    assert plan.rows == ()
    assert plan.held_back == ("may_june 2027: R papers, not sat in Egypt",)


def test_a_timetable_whose_window_has_passed_is_held_back() -> None:
    heading = "November 2026 Examination Timetable - FINAL"
    papers = [
        ("Wednesday 04 November", "4MA1", "1F", "Paper 1F Foundation Tier", "Morning", "2h 00m")
    ]
    parsed = parse(heading=heading, papers=papers)
    assert tt.plan_timetable(parsed, SLOTS, URL, date(2026, 12, 8)).held_back == (
        "oct_nov 2026: already sat",
    )
    during = tt.plan_timetable(parsed, SLOTS, URL, date(2026, 11, 30))
    assert len(during.rows) == 1  # the window runs to the end of November


def test_a_refused_timetable_plans_nothing_and_says_why() -> None:
    plan = tt.plan_timetable(parse(subject_papers=SUMMER[1:]), SLOTS, URL, TODAY)
    assert plan.rows == ()
    assert plan.problems


# --- the committed file -----------------------------------------------------------------------


def _file_rows() -> list[dict[str, Any]]:
    path = IMPORTS / "exam-dates-summer-2027.json"
    return cast("list[dict[str, Any]]", json.loads(path.read_text(encoding="utf-8")))


def test_the_committed_file_holds_the_summer_2027_main_papers_for_egypt() -> None:
    rows = _file_rows()
    assert len(rows) == 8
    assert {r["zone"] for r in rows} == {"3"}
    assert {(r["sessionMonth"], r["sessionYear"]) for r in rows} == {("may_june", 2027)}
    assert {r["subjectCode"] for r in rows} == {"4MA1", "4WM"}
    assert {r["paperVariant"] for r in rows} == {"1F", "1H", "2F", "2H"}
    assert {r["examDate"] for r in rows} == {"2027-05-14", "2027-05-27"}
    assert {r["startsAtLocal"] for r in rows} == {"11:00"}
    assert all(r["source"].startswith("https://qualifications.pearson.com/") for r in rows)


def test_every_committed_row_passes_the_console_rules_but_the_cambridge_only_source() -> None:
    """The console accepts only cambridgeinternational.org sources today.

    That one finding is the admin session's to relax for Pearson; every other rule must hold.
    """
    kind = ExamDateKind()
    for row in _file_rows():
        model = ExamDatePayload.model_validate(row)
        findings = kind.rules(cast("Session", None), model, None)
        assert {f.field for f in findings} <= {"source"}, (row, findings)
