"""Grade boundaries for Pearson papers beside Cambridge's (launch lane L9a).

A January row needs a session code, or ``build_reference`` raised ``KeyError`` on the first one.
Pearson keeps the tier (Foundation, Higher, the regional R papers) in ``paper_variant``, so its
papers are never estimated across variants or from the Cambridge average: that is the tiered
rule of the estimate chain (``lemely.io.grade_boundaries``). Cambridge keys must not move.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from lemely.core.schemas import ExamMetadata
from lemely.db.models.enums import ExamBoard, SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.io.grade_boundaries import (
    _MONTH_BY_LABEL,
    _MONTH_NUMBER,
    _SESSION_CODE,
    _SESSION_CODE_BY_MONTH,
    GradeBoundaryStore,
    _make_key,
    build_reference,
    invalidate_reference_cache,
    lookup_boundaries,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker


def _meta(**kw: object) -> ExamMetadata:
    fields: dict[str, object] = {
        "subject_code": "0625",
        "paper_number": 1,
        "paper_variant": 2,
        "session_month": "May/June",
        "session_year": 2020,
    }
    fields.update(kw)
    return ExamMetadata(**fields)  # type: ignore[arg-type]


# --- keys ---------------------------------------------------------------------------------


def test_every_session_month_has_a_boundary_code() -> None:
    assert set(_SESSION_CODE_BY_MONTH) == set(SessionMonth)


def test_the_label_and_month_number_tables_know_january() -> None:
    """Without these a January paper has no position: it skips the exact lookup (PR #464
    review M1)."""
    assert _MONTH_BY_LABEL["January"] is SessionMonth.january
    assert _MONTH_NUMBER[SessionMonth.january] == 1
    assert (
        _MONTH_NUMBER[SessionMonth.january]
        < _MONTH_NUMBER[SessionMonth.feb_mar]
        < _MONTH_NUMBER[SessionMonth.may_june]
        < _MONTH_NUMBER[SessionMonth.oct_nov]
    )
    assert set(_MONTH_BY_LABEL.values()) == set(SessionMonth)
    assert set(_MONTH_NUMBER) == set(SessionMonth) - {SessionMonth.specimen}


def test_the_label_and_month_codes_agree() -> None:
    assert _SESSION_CODE["January"] == _SESSION_CODE_BY_MONTH[SessionMonth.january] == "j"


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        # Cambridge: pinned, must never move.
        ({}, "0625_m20_p12"),
        ({"session_month": "Oct/Nov", "session_year": 2019}, "0625_w19_p12"),
        ({"session_month": "Feb/Mar", "session_year": 2021}, "0625_s21_p12"),
        ({"subject_code": "0580", "paper_number": 4, "paper_variant": 3}, "0580_m20_p43"),
        # Pearson: January has its own code; the tier rides in the variant digit.
        (
            {"subject_code": "4MA1", "session_month": "January", "session_year": 2019},
            "4MA1_j19_p12",
        ),
        ({"subject_code": "4MA1", "session_year": 2025, "paper_variant": 4}, "4MA1_m25_p14"),
    ],
)
def test_exact_keys(kw: dict[str, object], expected: str) -> None:
    assert _make_key(_meta(**kw)) == expected


# --- the store ----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_reference_cache() -> Iterator[None]:
    invalidate_reference_cache()
    yield
    invalidate_reference_cache()


def _add(
    sm: sessionmaker[Session],
    *,
    subject_code: str,
    month: SessionMonth,
    year: int,
    paper: int,
    variant: int,
    max_mark: int,
    thresholds: dict[str, int],
    board: ExamBoard = ExamBoard.caie,
) -> None:
    with sm.begin() as s:
        s.add(
            ComponentThreshold(
                board=board,
                subject_code=subject_code,
                session_month=month,
                session_year=year,
                paper_number=paper,
                paper_variant=variant,
                max_mark=max_mark,
                thresholds=thresholds,
                verified=True,
                source_url="https://example.invalid/gt.pdf",
            )
        )


def _seed_pearson(sm: sessionmaker[Session]) -> None:
    # Foundation tops out at a C (grade 5); Higher runs A* to C. January rows must load.
    _add(
        sm,
        subject_code="4MA1",
        month=SessionMonth.january,
        year=2019,
        paper=1,
        variant=1,
        max_mark=100,
        thresholds={"C": 60, "D": 50, "E": 40},
        board=ExamBoard.edexcel,
    )
    _add(
        sm,
        subject_code="4MA1",
        month=SessionMonth.may_june,
        year=2019,
        paper=1,
        variant=2,
        max_mark=100,
        thresholds={"A*": 80, "A": 70, "B": 60, "C": 50},
        board=ExamBoard.edexcel,
    )
    _add(
        sm,
        subject_code="4MA1",
        month=SessionMonth.may_june,
        year=2019,
        paper=1,
        variant=4,
        max_mark=100,
        thresholds={"A*": 78, "A": 68, "B": 58, "C": 48},
        board=ExamBoard.edexcel,
    )


def test_a_january_row_loads_and_resolves_exact(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_pearson(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    boundaries, source = store.resolve(
        _meta(subject_code="4MA1", session_month="January", session_year=2019, paper_variant=1)
    )

    assert source == "exact"
    assert boundaries == {"C": 60.0, "D": 50.0, "E": 40.0}


def test_foundation_and_higher_estimates_do_not_blend(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_pearson(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    foundation, source_f = store.resolve(
        _meta(subject_code="4MA1", session_year=2030, paper_variant=1)
    )
    higher, source_h = store.resolve(_meta(subject_code="4MA1", session_year=2030, paper_variant=2))

    assert (source_f, source_h) == ("interpolated", "interpolated")
    # Foundation never offers a grade only Higher papers award.
    assert set(foundation) == {"C", "D", "E"}
    assert set(higher) == {"A*", "A", "B", "C"}
    # And each tier's estimate comes from its own papers only: Higher's C is 50, Foundation's
    # is 60, never their mean.
    assert higher["C"] == 50.0
    assert foundation["C"] == 60.0


def test_the_regional_r_paper_is_estimated_from_its_own_series(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_pearson(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    regional, source = store.resolve(_meta(subject_code="4MA1", session_year=2030, paper_variant=4))

    assert source == "interpolated"
    assert regional["A*"] == 78.0


def test_cambridge_variants_still_stand_in_for_each_other(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    for variant, mark in ((1, 40), (2, 50)):
        _add(
            migrated_sessionmaker,
            subject_code="0625",
            month=SessionMonth.may_june,
            year=2024,
            paper=2,
            variant=variant,
            max_mark=100,
            thresholds={"C": mark},
        )
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    boundaries, source = store.resolve(_meta(session_year=2030, paper_number=2, paper_variant=3))

    assert source == "interpolated"
    assert boundaries == {"C": 45.0}


# --- the boards never mix (PR #458 review S1, closed by the "unavailable" path of #464) ---


def _seed_both_boards(sm: sessionmaker[Session]) -> None:
    """One Cambridge paper graded A*-C and one Pearson paper graded 9-4."""
    _add(
        sm,
        subject_code="0625",
        month=SessionMonth.may_june,
        year=2024,
        paper=2,
        variant=1,
        max_mark=100,
        thresholds={"A*": 80, "A": 70, "B": 60, "C": 50},
    )
    _add(
        sm,
        subject_code="4MA1",
        month=SessionMonth.may_june,
        year=2024,
        paper=1,
        variant=2,
        max_mark=100,
        thresholds={"9": 85, "8": 75, "7": 65, "6": 55, "5": 45, "4": 35},
        board=ExamBoard.edexcel,
    )


def test_a_cambridge_paper_on_the_global_rung_never_gets_a_pearson_grade(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_both_boards(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    # An unknown Cambridge subject has no exact row and no estimate.
    boundaries, source = store.resolve(_meta(subject_code="9999", session_year=2024))

    assert source == "global_default"
    assert set(boundaries) == {"A*", "A", "B", "C"}
    assert not any(grade.isdigit() for grade in boundaries)


def test_a_pearson_paper_with_no_row_of_its_own_gets_no_grade_not_a_cambridge_one(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_both_boards(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    # Paper 2 has no row at all: no sibling, no global average, no grade.
    boundaries, source = store.resolve(
        _meta(subject_code="4MA1", session_year=2030, paper_number=2, paper_variant=2)
    )

    assert (boundaries, source) == ({}, "unavailable")


# --- a January paper resolves its own series, not its tier's latest (PR #464 review M1) --------


def test_a_pearson_january_row_beats_a_later_series(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    for month, year, mark in (
        (SessionMonth.january, 2019, 55),
        (SessionMonth.may_june, 2019, 50),
        (SessionMonth.oct_nov, 2019, 45),
    ):
        _add(
            migrated_sessionmaker,
            subject_code="4MA1",
            month=month,
            year=year,
            paper=1,
            variant=2,
            max_mark=100,
            thresholds={"C": mark},
            board=ExamBoard.edexcel,
        )
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    boundaries, source = store.resolve(
        _meta(subject_code="4MA1", session_month="January", session_year=2019, paper_variant=2)
    )

    assert (boundaries, source) == ({"C": 55.0}, "exact")


def test_a_pearson_january_with_no_row_is_interpolated_between_its_own_neighbours(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    # November 2018 is 2 months before January 2019 and June 2019 is 5 after it: the estimate
    # leans toward November, 80 * 5/7 + 70 * 2/7. The tier's latest series (70) is not it.
    for month, year, mark in ((SessionMonth.oct_nov, 2018, 80), (SessionMonth.may_june, 2019, 70)):
        _add(
            migrated_sessionmaker,
            subject_code="4MA1",
            month=month,
            year=year,
            paper=1,
            variant=2,
            max_mark=100,
            thresholds={"A*": mark},
            board=ExamBoard.edexcel,
        )
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    boundaries, source = store.resolve(
        _meta(subject_code="4MA1", session_month="January", session_year=2019, paper_variant=2)
    )

    assert source == "interpolated"
    assert boundaries == {"A*": pytest.approx(77.14, abs=0.01)}


# --- a Pearson code is tiered whatever the catalogue and its rows say (PR #464 review S2) -------


def _row(subject: str, variant: int, mark: int, board: ExamBoard) -> ComponentThreshold:
    return ComponentThreshold(
        board=board,
        subject_code=subject,
        session_month=SessionMonth.may_june,
        session_year=2019,
        paper_number=1,
        paper_variant=variant,
        max_mark=100,
        thresholds={"C": mark},
        verified=True,
        source_url="https://example.invalid/fixture",
    )


@pytest.mark.parametrize("subject", ["4MA1", "4WM"])
def test_a_pearson_code_with_no_catalogue_entry_and_no_rows_is_never_graded_on_cambridge(
    subject: str,
) -> None:
    reference = build_reference([_row("0580", 1, 60, ExamBoard.caie)])

    for variant in (1, 2, 3, 4):
        assert lookup_boundaries(
            reference,
            subject_code=subject,
            paper_number=1,
            paper_variant=variant,
            month=SessionMonth.may_june,
            year=2020,
        ) == ({}, "unavailable")


def test_a_pearson_row_stored_under_the_default_board_stays_out_of_the_cambridge_average() -> None:
    """The ``board`` column defaults to Cambridge; the code decides, not the column."""
    reference = build_reference(
        [_row("0580", 1, 60, ExamBoard.caie), _row("4MA1", 2, 10, ExamBoard.caie)]
    )

    assert reference.global_default == {"C": 60.0}
    assert "4MA1" in reference.tiered


def test_a_pearson_paper_nothing_answers_for_gets_no_grade_through_the_store(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Cambridge data only: a Pearson paper has no estimate, rather than borrowing A*-G."""
    _add(
        migrated_sessionmaker,
        subject_code="0625",
        month=SessionMonth.may_june,
        year=2024,
        paper=2,
        variant=1,
        max_mark=100,
        thresholds={"A*": 80, "A": 70},
    )
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)

    assert store.resolve(
        _meta(subject_code="4MA1", session_year=2030, paper_number=2, paper_variant=2)
    ) == ({}, "unavailable")
