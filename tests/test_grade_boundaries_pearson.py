"""Grade boundaries for Pearson papers beside Cambridge's (launch lane L9a).

Two faults this pins. A January row has no session code, so ``_load`` raised ``KeyError`` on
the first one. And the subject-default rung was keyed ``(subject, paper_number)``, which
blends Foundation and Higher (and the regional R papers) because Pearson keeps the tier in
``paper_variant``. Cambridge keys must not move.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from lemely.core.schemas import ExamMetadata
from lemely.db.models.enums import SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.io.grade_boundaries import (
    _MONTH_ORDER,
    _SESSION_CODE,
    _SESSION_CODE_BY_MONTH,
    GradeBoundaryStore,
    _default_key,
    _make_key,
    invalidate_reference_cache,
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


def test_every_session_month_has_a_boundary_code_and_an_order() -> None:
    assert set(_SESSION_CODE_BY_MONTH) == set(SessionMonth)
    assert set(_MONTH_ORDER) == set(SessionMonth)


def test_january_comes_first_in_the_year_and_specimen_is_never_latest() -> None:
    order = _MONTH_ORDER
    assert order[SessionMonth.specimen] < order[SessionMonth.january]
    assert (
        order[SessionMonth.january]
        < order[SessionMonth.feb_mar]
        < order[SessionMonth.may_june]
        < order[SessionMonth.oct_nov]
    )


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


@pytest.mark.parametrize(
    ("subject", "paper", "variant", "expected"),
    [
        # Cambridge: the default is per (subject, paper number), whatever the variant.
        ("0625", 1, 2, "0625_p1"),
        ("0625", 4, 1, "0625_p4"),
        ("0580", 3, 3, "0580_p3"),
        # Pearson: per paper AND tier, and R papers apart from the plain ones.
        ("4MA1", 1, 1, "4MA1_p1F"),
        ("4MA1", 1, 2, "4MA1_p1H"),
        ("4MA1", 2, 3, "4MA1_p2FR"),
        ("4WM", 2, 4, "4WM_p2HR"),
        ("4WM", 1, 2, "4WM_p1H"),
        # A Pearson variant outside the F/H/R convention never joins a tier's default.
        ("4MA1", 1, 9, "4MA1_p1_variant9"),
    ],
)
def test_default_keys(subject: str, paper: int, variant: int, expected: str) -> None:
    assert _default_key(subject, paper, variant) == expected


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
) -> None:
    with sm.begin() as s:
        s.add(
            ComponentThreshold(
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


def test_foundation_and_higher_defaults_do_not_blend(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_pearson(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)
    foundation, source_f = store.resolve(
        _meta(subject_code="4MA1", session_year=2030, paper_variant=1)
    )
    higher, source_h = store.resolve(_meta(subject_code="4MA1", session_year=2030, paper_variant=2))
    assert (source_f, source_h) == ("subject_default", "subject_default")
    # Foundation never offers a grade only Higher papers award.
    assert set(foundation) == {"C", "D", "E"}
    assert set(higher) == {"A*", "A", "B", "C"}
    # And Higher's default is built from Higher papers only: C is 50, not (60 + 50) / 2.
    assert higher["C"] == 50.0
    assert foundation["C"] == 60.0


def test_the_regional_r_paper_has_its_own_default(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_pearson(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)
    regional, source = store.resolve(_meta(subject_code="4MA1", session_year=2030, paper_variant=4))
    assert source == "subject_default"
    assert regional["A*"] == 78.0


def test_cambridge_defaults_still_group_by_paper_number_across_variants(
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
    assert source == "subject_default"
    assert boundaries == {"C": 45.0}


# --- the global default is per exam board (PR #458 review S1) -----------------------------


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
    )


def test_a_cambridge_paper_on_the_global_rung_never_gets_a_pearson_grade(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_both_boards(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)
    # An unknown Cambridge subject has no exact row and no subject default.
    boundaries, source = store.resolve(_meta(subject_code="9999", session_year=2024))
    assert source == "global_default"
    assert set(boundaries) == {"A*", "A", "B", "C"}
    assert not any(grade.isdigit() for grade in boundaries)


def test_a_pearson_paper_on_the_global_rung_never_gets_a_cambridge_grade(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_both_boards(migrated_sessionmaker)
    store = GradeBoundaryStore(sessionmaker=migrated_sessionmaker)
    # Paper 2 has no row, so it falls past its own subject default to the global rung.
    boundaries, source = store.resolve(
        _meta(subject_code="4MA1", session_year=2030, paper_number=2, paper_variant=2)
    )
    assert source == "global_default"
    assert set(boundaries) == {"9", "8", "7", "6", "5", "4"}
    assert boundaries["9"] == 85.0


def test_a_board_with_no_boundary_rows_gets_an_empty_global_default_not_the_other_boards(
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
    boundaries, source = store.resolve(
        _meta(subject_code="4MA1", session_year=2030, paper_number=2, paper_variant=2)
    )
    assert (boundaries, source) == ({}, "global_default")
