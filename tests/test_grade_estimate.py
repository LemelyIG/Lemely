"""A series with no published thresholds is graded from its neighbours, never invented.

Cambridge published no thresholds for June 2020, and a series can be missing for other
reasons (Pearson has no boundary documents for November 2019, June 2020, June 2021 or
November 2022). The estimate takes the nearest published series of the same syllabus,
component and variant on each side, interpolates each grade's boundary as a percentage of
the component maximum, and falls back to the nearest single side. A Cambridge paper with
no such series is estimated from its other variants, then from the average of every
Cambridge paper, so a live subject never loses a grade it had. A tiered syllabus (Pearson)
never leaves its tier: with no neighbour there is no grade. Nothing raises.
"""

from __future__ import annotations

import pytest

from lemely.db.models.enums import ExamBoard, SessionMonth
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
PEARSON = ExamBoard.edexcel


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
    board: ExamBoard = ExamBoard.caie,
) -> ComponentThreshold:
    return ComponentThreshold(
        board=board,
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
                _row("4MA1", 1, 1, JUNE, 2019, {"C": 40}, board=PEARSON),  # Foundation
                _row("4MA1", 1, 1, JUNE, 2021, {"C": 44}, board=PEARSON),
                _row("4MA1", 1, 2, JUNE, 2019, {"C": 20}, board=PEARSON),  # Higher
                _row("4MA1", 1, 2, JUNE, 2021, {"C": 24}, board=PEARSON),
                # A Cambridge paper, so a Cambridge average exists to be (not) borrowed.
                _row("0580", 1, 1, JUNE, 2019, {"C": 60}),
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

    def test_a_tier_is_not_estimated_from_the_cambridge_average(self) -> None:
        for variant in (3, 4):
            boundaries, source = lookup_boundaries(
                self._reference(),
                subject_code="4MA1",
                paper_number=1,
                paper_variant=variant,
                month=NOV,
                year=2019,
            )
            assert (boundaries, source) == ({}, "unavailable")

    def test_the_catalogue_can_name_a_tiered_syllabus_that_has_no_rows_yet(self) -> None:
        reference = build_reference(
            [_row("0580", 1, 1, JUNE, 2019, {"C": 60})], tiered_subjects=["4MA1"]
        )
        assert lookup_boundaries(
            reference,
            subject_code="4MA1",
            paper_number=1,
            paper_variant=1,
            month=JUNE,
            year=2020,
        ) == ({}, "unavailable")

    def test_a_tiers_rows_stay_out_of_the_cambridge_average(self) -> None:
        reference = build_reference(
            [
                _row("0580", 1, 1, JUNE, 2019, {"C": 60}),
                _row("4MA1", 1, 1, JUNE, 2019, {"C": 10}, board=PEARSON),
            ]
        )
        assert reference.global_default == {"C": 60.0}


class TestFallbackChain:
    """What a Cambridge paper falls back to, best first, so no live paper loses its grade."""

    def _lookup(
        self, rows: list[ComponentThreshold], *, variant: int = 1, year: int = 2020
    ) -> tuple[dict[str, float], str]:
        return lookup_boundaries(
            build_reference(rows),
            subject_code="0625",
            paper_number=2,
            paper_variant=variant,
            month=JUNE,
            year=year,
        )

    def test_a_sibling_variant_that_published_this_series_stands_in(self) -> None:
        rows = [_row("0625", 2, 2, JUNE, 2020, {"A": 60, "B": 50})]
        assert self._lookup(rows) == ({"A": 60.0, "B": 50.0}, "interpolated")

    def test_the_variants_own_neighbours_come_before_a_sibling(self) -> None:
        rows = [
            _row("0625", 2, 1, JUNE, 2019, {"A": 50}),
            _row("0625", 2, 1, JUNE, 2021, {"A": 70}),
            _row("0625", 2, 2, JUNE, 2020, {"A": 99}),
        ]
        assert self._lookup(rows) == ({"A": 60.0}, "interpolated")

    def test_siblings_that_published_this_series_are_blended(self) -> None:
        rows = [
            _row("0625", 2, 2, JUNE, 2020, {"A": 60, "B": 50}),
            _row("0625", 2, 3, JUNE, 2020, {"A": 70, "B": 52}),
        ]
        assert self._lookup(rows) == ({"A": 65.0, "B": 51.0}, "interpolated")

    def test_a_grade_only_some_siblings_award_is_left_out(self) -> None:
        rows = [
            _row("0625", 2, 2, JUNE, 2020, {"A": 60, "B": 50}),
            _row("0625", 2, 3, JUNE, 2020, {"B": 54}),
        ]
        assert self._lookup(rows) == ({"B": 52.0}, "interpolated")

    def test_a_siblings_neighbouring_series_stand_in_when_none_published_this_one(self) -> None:
        rows = [
            _row("0625", 2, 2, JUNE, 2019, {"A": 60}),
            _row("0625", 2, 2, JUNE, 2021, {"A": 70}),
        ]
        assert self._lookup(rows) == ({"A": 65.0}, "interpolated")

    def test_a_published_sibling_series_comes_before_a_siblings_neighbours(self) -> None:
        rows = [
            _row("0625", 2, 2, JUNE, 2020, {"A": 80}),
            _row("0625", 2, 3, JUNE, 2019, {"A": 10}),
            _row("0625", 2, 3, JUNE, 2021, {"A": 20}),
        ]
        assert self._lookup(rows) == ({"A": 80.0}, "interpolated")

    def test_another_papers_variants_are_not_siblings(self) -> None:
        # Paper 3 is a different paper: only the average of every paper can answer for paper 2.
        rows = [_row("0625", 3, 2, JUNE, 2020, {"C": 55})]
        assert self._lookup(rows) == ({"C": 55.0}, "global_default")

    def test_a_paper_nothing_else_answers_for_gets_the_average_of_every_paper(self) -> None:
        rows = [
            _row("0625", 3, 1, JUNE, 2019, {"A": 60, "B": 50}),
            _row("0580", 1, 1, JUNE, 2019, {"A": 80, "B": 70}),
        ]
        assert self._lookup(rows) == ({"A": 70.0, "B": 60.0}, "global_default")

    def test_the_average_leaves_out_unverified_rows(self) -> None:
        rows = [
            _row("0625", 3, 1, JUNE, 2019, {"A": 60}),
            _row("0580", 1, 1, JUNE, 2019, {"A": 99}, verified=False),
        ]
        assert self._lookup(rows) == ({"A": 60.0}, "global_default")

    def test_nothing_at_all_is_unavailable_and_does_not_raise(self) -> None:
        assert self._lookup([]) == ({}, "unavailable")
        only_another_board = [_row("4MA1", 1, 1, JUNE, 2019, {"C": 40}, board=PEARSON)]
        assert self._lookup(only_another_board) == ({}, "unavailable")

    def test_a_series_with_no_place_still_gets_a_grade(self) -> None:
        rows = [_row("0625", 2, 2, JUNE, 2019, {"A": 60})]
        boundaries, source = lookup_boundaries(
            build_reference(rows),
            subject_code="0625",
            paper_number=2,
            paper_variant=1,
            month=SessionMonth.specimen,
            year=None,
        )
        assert (boundaries, source) == ({"A": 60.0}, "interpolated")
