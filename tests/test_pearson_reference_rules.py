"""Console rules that learned about Pearson, and Cambridge behaviour pinned beside them (L9d/L9e).

Each Cambridge case here is one that held before Pearson rows existed and must hold after:
the Pearson changes are board-aware additions, never relaxations for Cambridge.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, cast, get_args

import sqlalchemy as sa
from sqlalchemy.orm import Session

from lemely.db.models.enums import SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.reference_admin.anomalies import rules
from lemely.reference_admin.anomalies.rules import clear_cache, evaluate
from lemely.reference_admin.datasets import boundaries, corpus_files, exam_dates, mark_schemes
from lemely.reference_admin.datasets.boundaries import (
    ComponentKind,
    ComponentPayload,
    Month,
    OptionKind,
    OptionPayload,
)
from lemely.reference_admin.datasets.exam_dates import ExamDateKind, ExamDatePayload
from lemely.reference_admin.sources import timetable
from tests.reference_admin_db import engine, sm  # fixtures

__all__ = ["engine", "sm"]  # fixtures used by name

NO_SESSION = cast("Session", None)
CAMBRIDGE_PDF = "https://www.cambridgeinternational.org/Images/1-june-2027-zone-3-timetable.pdf"
PEARSON_PDF = "https://qualifications.pearson.com/content/dam/pdf/Support/x.pdf"
NO_A_STAR = "a component threshold has no A*"


# --- grade boundaries -------------------------------------------------------------------------


def component(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "kind": "component",
        "board": "caie",
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2024,
        "paperNumber": 2,
        "paperVariant": 1,
        "maxMark": 100,
        "thresholds": {"C": 40, "D": 30, "E": 20},
        "verified": True,
        "sourceUrl": "https://www.cambridgeinternational.org/x.pdf",
    }
    return {**row, **changes}


def check(row: dict[str, Any]) -> list[tuple[str, str, str]]:
    findings = ComponentKind().rules(NO_SESSION, ComponentPayload.model_validate(row), None)
    return [(f.field, f.message, f.level) for f in findings]


def test_every_dataset_that_names_a_paper_shares_one_month_type_with_january() -> None:
    """Pearson's January (migration 0081) reaches mark schemes and corpus files too (T0.4a)."""
    assert get_args(Month) == ("may_june", "oct_nov", "feb_mar", "specimen", "january")
    assert {month.value for month in SessionMonth} == set(get_args(Month))
    for module in (mark_schemes, corpus_files, exam_dates):
        assert module.Month is boundaries.Month


def test_a_cambridge_row_is_judged_exactly_as_before() -> None:
    assert check(component()) == []
    assert check(component(thresholds={"A*": 60, "C": 40})) == [("thresholds", NO_A_STAR, "error")]
    assert check(component(thresholds={"C": 40, "D": 41})) == [
        ("thresholds", "C (40) is below D (41)", "error")
    ]
    assert check(component(maxMark=0, thresholds={"C": 5})) == [
        ("maxMark", "max mark must be positive", "error"),
        ("thresholds", "C is 5; must be 1..1", "error"),
    ]


def test_a_cambridge_row_may_not_name_a_january_series() -> None:
    assert check(component(sessionMonth="january")) == [
        ("sessionMonth", "only Edexcel sits a January series", "error")
    ]
    assert check(component(board="oxford_aqa", sessionMonth="january")) == check(
        component(sessionMonth="january")
    )


def test_a_pearson_higher_row_may_reach_a_star_and_is_still_checked_for_order() -> None:
    edexcel = component(board="edexcel", subjectCode="4MA1")
    assert check({**edexcel, "thresholds": {"A*": 61, "A": 47, "B": 26, "C": 16, "D": 11}}) == []
    assert check({**edexcel, "thresholds": {"A*": 30, "A": 47}}) == [
        ("thresholds", "A* (30) is below A (47)", "error")
    ]
    assert check({**edexcel, "thresholds": {"A*": 101}}) == [
        ("thresholds", "A* is 101; must be 1..100", "error")
    ]


def test_a_pearson_row_may_name_a_january_series_and_a_june_one() -> None:
    edexcel = component(board="edexcel", subjectCode="4MA1")
    assert check({**edexcel, "sessionMonth": "january"}) == []
    assert check({**edexcel, "sessionMonth": "oct_nov"}) == []


def test_an_option_row_follows_the_same_january_rule_and_keeps_its_a_star() -> None:
    option: dict[str, Any] = {
        "kind": "option",
        "board": "caie",
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2024,
        "optionCode": "42",
        "componentNumbers": [2, 4],
        "maxMarkAfterWeighting": 200,
        "thresholds": {"A*": 150, "A": 130},
        "parseIncomplete": False,
        "sourceUrl": "https://www.cambridgeinternational.org/x.pdf",
    }

    def findings(row: dict[str, Any]) -> list[tuple[str, str]]:
        model = OptionPayload.model_validate(row)
        return [(f.field, f.message) for f in OptionKind().rules(NO_SESSION, model, None)]

    assert findings(option) == []
    assert findings({**option, "sessionMonth": "january"}) == [
        ("sessionMonth", "only Edexcel sits a January series")
    ]
    assert (
        findings({**option, "board": "edexcel", "subjectCode": "4MA1", "sessionMonth": "january"})
        == []
    )


def test_an_edexcel_row_with_a_cambridge_subject_gets_neither_january_nor_a_star() -> None:
    # The board column alone must not unlock Pearson-only rules: 0580 is a Cambridge code.
    cambridge_code = component(board="edexcel", subjectCode="0580")
    assert check({**cambridge_code, "sessionMonth": "january"}) == [
        ("sessionMonth", "only Edexcel sits a January series", "error")
    ]
    assert check({**cambridge_code, "thresholds": {"A*": 60, "C": 40}}) == [
        ("thresholds", NO_A_STAR, "error")
    ]
    option = OptionPayload.model_validate(
        {
            "kind": "option",
            "board": "edexcel",
            "subjectCode": "0580",
            "sessionMonth": "january",
            "sessionYear": 2024,
            "optionCode": "42",
            "componentNumbers": [2, 4],
            "maxMarkAfterWeighting": 200,
            "thresholds": {"A": 130},
            "parseIncomplete": False,
            "sourceUrl": "https://www.cambridgeinternational.org/x.pdf",
        }
    )
    assert [(f.field, f.message) for f in OptionKind().rules(NO_SESSION, option, None)] == [
        ("sessionMonth", "only Edexcel sits a January series")
    ]


def test_a_pearson_subject_code_is_matched_in_any_case() -> None:
    edexcel = component(board="edexcel", subjectCode="4ma1")
    assert check({**edexcel, "sessionMonth": "january", "thresholds": {"A*": 61, "C": 16}}) == []


# --- exam dates -------------------------------------------------------------------------------


def exam_date(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2027,
        "paperNumber": 1,
        "paperVariant": "12",
        "zone": "3",
        "examDate": "2027-04-28",
        "startsAtLocal": None,
        "durationMinutes": 90,
        "source": CAMBRIDGE_PDF,
    }
    return {**row, **changes}


def dates(row: dict[str, Any]) -> list[tuple[str, str]]:
    findings = ExamDateKind().rules(NO_SESSION, ExamDatePayload.model_validate(row), None)
    return [(f.field, f.message) for f in findings]


CAMBRIDGE_ONLY = "the source must be an https URL on cambridgeinternational.org"
PEARSON_ONLY = "the source must be an https URL on qualifications.pearson.com"


def test_a_cambridge_exam_date_is_judged_exactly_as_before() -> None:
    assert dates(exam_date()) == []
    assert dates(exam_date(source="https://example.test/x.pdf")) == [("source", CAMBRIDGE_ONLY)]
    assert dates(exam_date(source="http://www.cambridgeinternational.org/x.pdf")) == [
        ("source", CAMBRIDGE_ONLY)
    ]
    assert dates(exam_date(source="https://evil.test/cambridgeinternational.org")) == [
        ("source", CAMBRIDGE_ONLY)
    ]


def test_a_pearson_source_is_not_accepted_for_a_cambridge_subject() -> None:
    assert dates(exam_date(source=PEARSON_PDF)) == [("source", CAMBRIDGE_ONLY)]


def test_the_existing_cambridge_source_predicate_still_refuses_pearson() -> None:
    assert exam_dates.source_is_cambridge(CAMBRIDGE_PDF)
    assert not exam_dates.source_is_cambridge(PEARSON_PDF)


def test_a_cambridge_exam_date_may_not_name_a_january_series() -> None:
    assert dates(exam_date(sessionMonth="january", examDate="2027-01-12")) == [
        ("sessionMonth", "only Edexcel sits a January series")
    ]


def pearson_date(**changes: Any) -> dict[str, Any]:
    base = exam_date(
        subjectCode="4MA1",
        paperVariant="1F",
        examDate="2027-05-14",
        startsAtLocal="11:00",
        durationMinutes=120,
        source=PEARSON_PDF,
    )
    return {**base, **changes}


def test_a_pearson_exam_date_takes_a_pearson_source_and_only_that() -> None:
    assert dates(pearson_date()) == []
    assert dates(pearson_date(subjectCode="4WM")) == []
    assert dates(pearson_date(source=CAMBRIDGE_PDF)) == [("source", PEARSON_ONLY)]
    for bad in (
        "http://qualifications.pearson.com/x.pdf",
        "https://qualifications.pearson.com.evil.test/x.pdf",
        "https://user@qualifications.pearson.com/x.pdf",
        "https://evil.test/qualifications.pearson.com",
    ):
        assert dates(pearson_date(source=bad)) == [("source", PEARSON_ONLY)], bad


def test_a_pearson_exam_date_still_gets_the_other_rules() -> None:
    assert dates(pearson_date(examDate="2028-05-14")) == [
        ("examDate", "the date falls outside the session's year")
    ]
    assert dates(pearson_date(durationMinutes=0)) == [
        ("durationMinutes", "a duration is at least one minute")
    ]


def test_a_pearson_exam_date_may_name_a_january_series() -> None:
    assert dates(pearson_date(sessionMonth="january", examDate="2027-01-12")) == []


# --- anomaly history order --------------------------------------------------------------------


def test_the_cambridge_months_keep_their_ranks_and_january_sits_before_june() -> None:
    assert rules._RANK == {"january": 0, "feb_mar": 0, "may_june": 1, "oct_nov": 2}


def _pearson_row(session: Any, month: SessionMonth, year: int, a: int) -> None:
    session.add(
        ComponentThreshold(
            board="edexcel",
            subject_code="4MA1",
            session_month=month,
            session_year=year,
            paper_number=1,
            paper_variant=2,
            max_mark=100,
            thresholds={"A": a},
            verified=True,
            source_url=PEARSON_PDF,
        )
    )


def _outliers(sm: Any) -> list[Any]:
    clear_cache()
    with sm() as session:
        result = evaluate(
            session, environment="staging", today=datetime(2026, 7, 1, tzinfo=UTC).date()
        )
        return [f for f in result.findings if f.rule == "boundary_outlier"]


def test_a_june_boundary_is_compared_with_the_january_sessions_before_it(sm: Any) -> None:
    """Without a January rank the three earlier sessions would not be found, and 58 would pass."""
    with sm.begin() as session:
        _pearson_row(session, SessionMonth.january, 2022, 50)
        _pearson_row(session, SessionMonth.may_june, 2022, 50)
        _pearson_row(session, SessionMonth.january, 2023, 50)
        _pearson_row(session, SessionMonth.may_june, 2023, 58)
    found = _outliers(sm)
    assert [f.key["sessionMonth"] for f in found] == ["may_june"]
    assert found[0].key["sessionYear"] == 2023


def test_a_january_boundary_is_itself_compared_with_the_sessions_before_it(sm: Any) -> None:
    with sm.begin() as session:
        for year in (2019, 2020, 2021):
            _pearson_row(session, SessionMonth.may_june, year, 50)
        _pearson_row(session, SessionMonth.january, 2022, 58)
    found = _outliers(sm)
    assert [f.key["sessionMonth"] for f in found] == ["january"]


def test_a_boundary_inside_the_eight_mark_band_is_not_flagged_for_a_january_row(sm: Any) -> None:
    with sm.begin() as session:
        for year in (2019, 2020, 2021):
            _pearson_row(session, SessionMonth.may_june, year, 50)
        _pearson_row(session, SessionMonth.january, 2022, 57)
    assert _outliers(sm) == []
    with sm.begin() as session:
        session.execute(sa.delete(ComponentThreshold))


# --- timetable windows ------------------------------------------------------------------------


def test_the_cambridge_session_windows_are_unchanged() -> None:
    assert timetable.session_window(SessionMonth.feb_mar, 2027) == (
        date(2027, 2, 1),
        date(2027, 3, 31),
    )
    assert timetable.session_window(SessionMonth.may_june, 2027) == (
        date(2027, 4, 1),
        date(2027, 6, 30),
    )
    assert timetable.session_window(SessionMonth.oct_nov, 2027) == (
        date(2027, 10, 1),
        date(2027, 11, 30),
    )


def test_a_january_session_has_a_window_instead_of_a_key_error() -> None:
    assert timetable.session_window(SessionMonth.january, 2023) == (
        date(2023, 1, 1),
        date(2023, 1, 31),
    )
