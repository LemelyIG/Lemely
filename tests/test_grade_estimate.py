"""A series with no published thresholds is graded from its neighbours, never invented.

Cambridge published no thresholds for June 2020, and a series can be missing for other
reasons (Pearson has no boundary documents for November 2019, June 2020, June 2021 or
November 2022). The estimate takes the nearest published series of the same syllabus,
component and variant on each side, interpolates each grade's boundary as a percentage of
the component maximum, and falls back to the nearest single side. With no neighbour there
is no grade, and nothing raises.
"""

from __future__ import annotations

import pytest

from lemely.db.models.enums import SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.io.grade_boundaries import (
    PublishedSeries,
    Reference,
    build_reference,
    estimate_boundaries,
    lookup_boundaries,
    series_position,
)

JUNE, NOV, MARCH = SessionMonth.may_june, SessionMonth.oct_nov, SessionMonth.feb_mar


def _at(month: SessionMonth, year: int, boundaries: dict[str, float]) -> PublishedSeries:
    position = series_position(month, year)
    assert position is not None
    return PublishedSeries(position, boundaries)


def _row(
    subject: str,
    number: int,
    variant: int,
    month: SessionMonth,
    year: int,
    thresholds: dict[str, int],
    *,
    max_mark: int = 100,
    verified: bool = True,
) -> ComponentThreshold:
    return ComponentThreshold(
        subject_code=subject,
        session_month=month,
        session_year=year,
        paper_number=number,
        paper_variant=variant,
        max_mark=max_mark,
        thresholds=thresholds,
        verified=verified,
        source_url="https://example.invalid/fixture",
    )


class TestSeriesPosition:
    def test_series_run_in_calendar_order(self) -> None:
        positions = [
            series_position(MARCH, 2020),
            series_position(JUNE, 2020),
            series_position(NOV, 2020),
            series_position(MARCH, 2021),
        ]
        assert all(p is not None for p in positions)
        assert positions == sorted(p for p in positions if p is not None)

    def test_every_real_series_month_has_a_position(self) -> None:
        """A month added to the enum (Pearson's January) must be given a place here, or its
        rows could be graded exactly but never serve as a neighbour."""
        for month in SessionMonth:
            if month is not SessionMonth.specimen:
                assert series_position(month, 2020) is not None, month

    @pytest.mark.parametrize(
        ("month", "year"),
        [(SessionMonth.specimen, 2020), (None, 2020), (JUNE, None), (None, None)],
    )
    def test_a_series_that_cannot_be_placed_has_no_position(
        self, month: SessionMonth | None, year: int | None
    ) -> None:
        assert series_position(month, year) is None


class TestEstimateBoundaries:
    def test_june_2020_is_the_midpoint_of_june_2019_and_june_2021(self) -> None:
        published = [
            _at(JUNE, 2019, {"A": 60.0, "B": 50.0}),
            _at(JUNE, 2021, {"A": 70.0, "B": 56.0}),
        ]
        assert estimate_boundaries(published, series_position(JUNE, 2020)) == {"A": 65.0, "B": 53.0}

    def test_the_nearer_neighbour_counts_for_more(self) -> None:
        # June sits 3 months after March and 5 before November: March counts for 5/8.
        published = [_at(MARCH, 2020, {"A": 60.0}), _at(NOV, 2020, {"A": 68.0})]
        estimate = estimate_boundaries(published, series_position(JUNE, 2020))
        assert estimate == {"A": 60.0 * 5 / 8 + 68.0 * 3 / 8}

    def test_the_nearest_series_on_each_side_is_used_not_a_farther_one(self) -> None:
        published = [
            _at(NOV, 2017, {"A": 10.0}),
            _at(NOV, 2019, {"A": 60.0}),
            _at(NOV, 2020, {"A": 80.0}),
            _at(NOV, 2024, {"A": 99.0}),
        ]
        estimate = estimate_boundaries(published, series_position(JUNE, 2020))
        assert estimate is not None
        assert 60.0 < estimate["A"] < 80.0

    def test_only_an_earlier_neighbour_gives_that_neighbour(self) -> None:
        published = [_at(NOV, 2019, {"A": 60.0, "B": 50.0}), _at(JUNE, 2018, {"A": 1.0})]
        assert estimate_boundaries(published, series_position(JUNE, 2020)) == {"A": 60.0, "B": 50.0}

    def test_only_a_later_neighbour_gives_that_neighbour(self) -> None:
        published = [_at(JUNE, 2023, {"A": 61.0}), _at(JUNE, 2025, {"A": 3.0})]
        assert estimate_boundaries(published, series_position(JUNE, 2020)) == {"A": 61.0}

    def test_no_neighbour_gives_no_estimate(self) -> None:
        assert estimate_boundaries([], series_position(JUNE, 2020)) is None

    def test_a_grade_only_one_neighbour_publishes_is_left_out(self) -> None:
        """A grade awarded in one series and not the other is not invented between them."""
        published = [_at(JUNE, 2019, {"A": 70.0, "C": 50.0}), _at(JUNE, 2021, {"C": 54.0})]
        assert estimate_boundaries(published, series_position(JUNE, 2020)) == {"C": 52.0}

    def test_neighbours_with_no_grade_in_common_fall_back_to_the_nearer_one(self) -> None:
        published = [_at(NOV, 2019, {"A": 70.0}), _at(JUNE, 2022, {"C": 54.0})]
        assert estimate_boundaries(published, series_position(JUNE, 2020)) == {"A": 70.0}

    def test_the_estimate_is_rounded_to_two_places_like_a_stored_boundary(self) -> None:
        published = [_at(NOV, 2019, {"A": 60.0}), _at(NOV, 2020, {"A": 70.0})]
        estimate = estimate_boundaries(published, series_position(JUNE, 2020))
        assert estimate == {"A": 65.83}

    def test_a_series_that_cannot_be_placed_takes_the_latest_published(self) -> None:
        published = [_at(JUNE, 2019, {"A": 60.0}), _at(JUNE, 2023, {"A": 66.0})]
        assert estimate_boundaries(published, None) == {"A": 66.0}

    def test_the_inputs_are_left_alone(self) -> None:
        left = {"A": 60.0}
        published = [_at(JUNE, 2019, left)]
        estimate = estimate_boundaries(published, series_position(JUNE, 2020))
        assert estimate == {"A": 60.0}
        assert estimate is not left


class TestLookup:
    """The reference the store resolves against, built from stored rows."""

    def _reference(self) -> Reference:
        return build_reference(
            [
                _row("0625", 2, 1, JUNE, 2019, {"A": 60, "B": 50}),
                _row("0625", 2, 1, JUNE, 2021, {"A": 70, "B": 56}),
                _row("0625", 3, 1, JUNE, 2019, {"C": 55}),
            ]
        )

    def test_a_published_series_is_exact(self) -> None:
        boundaries, source = lookup_boundaries(
            self._reference(),
            subject_code="0625",
            paper_number=2,
            paper_variant=1,
            month=JUNE,
            year=2019,
        )
        assert (boundaries, source) == ({"A": 60.0, "B": 50.0}, "exact")

    def test_s20_gets_a_grade_from_s19_and_s21(self) -> None:
        boundaries, source = lookup_boundaries(
            self._reference(),
            subject_code="0625",
            paper_number=2,
            paper_variant=1,
            month=JUNE,
            year=2020,
        )
        assert source == "interpolated"
        assert boundaries == {"A": 65.0, "B": 53.0}

    def test_a_series_with_neighbours_on_one_side_only_still_gets_a_grade(self) -> None:
        boundaries, source = lookup_boundaries(
            self._reference(),
            subject_code="0625",
            paper_number=2,
            paper_variant=1,
            month=JUNE,
            year=2026,
        )
        assert source == "interpolated"
        assert boundaries == {"A": 70.0, "B": 56.0}

    def test_no_neighbours_at_all_gives_no_boundaries_and_does_not_raise(self) -> None:
        # Paper 3 variant 2 was never published, and nor was any paper of another syllabus.
        for code, number, variant in (("0625", 3, 2), ("0580", 2, 1), ("9999", 1, 1)):
            boundaries, source = lookup_boundaries(
                self._reference(),
                subject_code=code,
                paper_number=number,
                paper_variant=variant,
                month=JUNE,
                year=2020,
            )
            assert (boundaries, source) == ({}, "unavailable")

    def test_an_unverified_row_is_never_a_neighbour(self) -> None:
        reference = build_reference(
            [
                _row("0625", 2, 1, JUNE, 2019, {"A": 60}),
                _row("0625", 2, 1, JUNE, 2021, {"A": 99}, verified=False),
            ]
        )
        boundaries, source = lookup_boundaries(
            reference,
            subject_code="0625",
            paper_number=2,
            paper_variant=1,
            month=JUNE,
            year=2020,
        )
        assert (boundaries, source) == ({"A": 60.0}, "interpolated")

    def test_boundaries_are_scaled_to_each_series_maximum(self) -> None:
        """A series with a different maximum is compared as a percentage, not as raw marks."""
        reference = build_reference(
            [
                _row("0580", 1, 2, MARCH, 2019, {"C": 28}, max_mark=56),  # 50 percent
                _row("0580", 1, 2, MARCH, 2021, {"C": 40}, max_mark=80),  # 50 percent
            ]
        )
        boundaries, _ = lookup_boundaries(
            reference,
            subject_code="0580",
            paper_number=1,
            paper_variant=2,
            month=MARCH,
            year=2020,
        )
        assert boundaries == {"C": 50.0}


class TestPearsonTiersNeverBlend:
    """4MA1/4XMA1 key the tier in paper_variant: F=1, H=2, FR=3, HR=4."""

    def _reference(self) -> Reference:
        return build_reference(
            [
                _row("4MA1", 1, 1, JUNE, 2019, {"C": 40}),  # Foundation
                _row("4MA1", 1, 1, JUNE, 2021, {"C": 44}),
                _row("4MA1", 1, 2, JUNE, 2019, {"C": 20}),  # Higher
                _row("4MA1", 1, 2, JUNE, 2021, {"C": 24}),
            ]
        )

    @pytest.mark.parametrize(("variant", "expected"), [(1, 40.83), (2, 20.83)])
    def test_november_2019_is_estimated_within_its_own_tier(
        self, variant: int, expected: float
    ) -> None:
        # No boundary document exists for November 2019: the tier's own neighbours stand in
        # (19 months to June 2021, 5 back to June 2019).
        boundaries, source = lookup_boundaries(
            self._reference(),
            subject_code="4MA1",
            paper_number=1,
            paper_variant=variant,
            month=NOV,
            year=2019,
        )
        assert source == "interpolated"
        assert boundaries["C"] == pytest.approx(expected, abs=0.01)

    def test_a_tier_with_no_published_series_borrows_nothing_from_another(self) -> None:
        for variant in (3, 4):  # FR and HR
            assert lookup_boundaries(
                self._reference(),
                subject_code="4MA1",
                paper_number=1,
                paper_variant=variant,
                month=NOV,
                year=2019,
            ) == ({}, "unavailable")
