"""CAIE grade boundary resolver, backed by ``component_thresholds``.

Was bundled static JSON; the table is the source of truth now (Task 12's
ingest wrote 1,354 component rows and 716 option rows, 2006-2026). The public
shape is unchanged — ``resolve`` still returns a ``(dict[str, float], BoundarySource)``
pair from a three-rung chain (published, interpolated, unavailable) — because
``attempts.boundary_source`` records which rung answered on every graded paper
ever recorded, and that three-way distinction is a stored fact, not an
implementation detail free to change (:func:`stored_source` maps it onto the
stored enum).

Only raw marks and ``max_mark`` are stored; percentages are computed from them
at read time (:func:`_percentages`) and never written down, so every stored
number stays one a human can check against the source PDF.

A series nobody published thresholds for (Cambridge's June 2020, or a Pearson
series with no boundary document) is not graded from some other component's
numbers. The boundaries are interpolated from the nearest published series of
the *same* syllabus, component and variant on either side (:func:`estimate_boundaries`),
and a component with no published series at all has no grade (``"unavailable"``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NamedTuple

import sqlalchemy as sa

from lemely.db.models.enums import BoundarySource as StoredBoundarySource
from lemely.db.models.enums import SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.db.session import get_sessionmaker
from lemely.io.reference_version import VersionedCache
from lemely.runtime.errors import EmptyGradeBoundaryStoreError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.schemas import ExamMetadata

# Maps ExamMetadata.session_month values to the short session code used in boundary keys.
_SESSION_CODE: dict[str, str] = {
    "May/June": "m",
    "Oct/Nov": "w",
    "Feb/Mar": "s",
    "Specimen": "sp",
}

# The reverse mapping, keyed on the ORM enum, for building keys from stored rows.
_SESSION_CODE_BY_MONTH: dict[SessionMonth, str] = {
    SessionMonth.may_june: "m",
    SessionMonth.oct_nov: "w",
    SessionMonth.feb_mar: "s",
    SessionMonth.specimen: "sp",
}

_MONTH_BY_LABEL: dict[str, SessionMonth] = {
    "May/June": SessionMonth.may_june,
    "Oct/Nov": SessionMonth.oct_nov,
    "Feb/Mar": SessionMonth.feb_mar,
    "Specimen": SessionMonth.specimen,
}

# Where each series falls in the year, in months. Only the order and the gaps between
# series matter: a boundary is interpolated by how far the missing series sits from each
# neighbour. Specimen carries no real session and has no place.
_MONTH_NUMBER: dict[SessionMonth, int] = {
    SessionMonth.feb_mar: 3,
    SessionMonth.may_june: 6,
    SessionMonth.oct_nov: 11,
}

#: What :meth:`GradeBoundaryStore.resolve` reports: a published series, one estimated from
#: its neighbours, or a component with nothing published to estimate from (no grade).
BoundarySource = Literal["exact", "interpolated", "unavailable"]


def _key(subject_code: str, code: str, year: int, paper_number: int, paper_variant: int) -> str:
    return f"{subject_code}_{code}{year % 100:02d}_p{paper_number}{paper_variant}"


def _make_key(metadata: ExamMetadata) -> str | None:
    """Derive the exact boundary lookup key from ExamMetadata.

    Returns None when session_year is None (caller skips exact lookup).
    Specimen papers have no real session boundaries; they always return None.

    Example: subject_code='0625', session_month='May/June', session_year=2020,
             paper_number=1, paper_variant=2 → '0625_m20_p12'
    """
    if metadata.session_year is None:
        return None
    if metadata.session_month == "Specimen":
        return None
    return _key(
        metadata.subject_code,
        _SESSION_CODE[metadata.session_month],
        metadata.session_year,
        metadata.paper_number,
        metadata.paper_variant,
    )


def raw_to_percentage(raw: dict[str, int | float], max_mark: int | float) -> dict[str, float]:
    """Convert raw mark thresholds to percentages.

    Args:
        raw: Grade → raw mark threshold mapping.
        max_mark: Maximum marks for the paper.

    Returns:
        Grade → percentage threshold mapping.

    Raises:
        ValueError: When max_mark <= 0.
    """
    if max_mark <= 0:
        raise ValueError(f"max_mark must be positive, got {max_mark}")
    return {grade: (mark / max_mark) * 100.0 for grade, mark in raw.items()}


def _percentages(thresholds: dict[str, int], max_mark: int) -> dict[str, float]:
    """Raw marks → percentages.

    Derived at read time, never stored, so every stored number stays one a
    human can check against the PDF.

    Raises:
        ValueError: When ``max_mark`` is not positive. A zero divides by zero;
            a negative value produces a nonsensical (and, for a negative raw
            mark ratio, grade-inflating) percentage. ``raw_to_percentage``
            already guards this for its own callers; this is the same guard
            for the read path that builds the exact/default maps.
    """
    if max_mark <= 0:
        raise ValueError(f"max_mark must be positive, got {max_mark}")
    return {grade: round((mark / max_mark) * 100.0, 2) for grade, mark in thresholds.items()}


@dataclass(frozen=True, slots=True)
class PublishedSeries:
    """One published series of a component: where it falls, and its boundaries as percentages."""

    position: int
    boundaries: dict[str, float]


class Reference(NamedTuple):
    """Every verified boundary set, indexed for exact lookup and for estimation."""

    exact: dict[str, dict[str, float]]
    #: ``(subject_code, paper_number, paper_variant)`` -> its published series, oldest first.
    #: The variant is part of the key, so tiers that share a paper number (Pearson's
    #: Foundation and Higher, CAIE's Core and Extended variants) never blend.
    series: dict[tuple[str, int, int], list[PublishedSeries]]


def stored_source(source: str) -> StoredBoundarySource | None:
    """What ``attempts.boundary_source`` keeps for a resolved source.

    ``"unavailable"`` gives no grade and so has no source: NULL. ``"interpolated"`` has no
    value of its own (a new enum value is a migration), so it is stored as
    ``subject_default``, which already meant "not a published boundary".
    """
    if source == "unavailable":
        return None
    if source == "interpolated":
        return StoredBoundarySource.subject_default
    return StoredBoundarySource(source)


def series_position(month: SessionMonth | None, year: int | None) -> int | None:
    """Months since year 0 at which a series falls, or ``None`` if it has no real session."""
    number = _MONTH_NUMBER.get(month) if month is not None else None
    if number is None or year is None:
        return None
    return year * 12 + number


def estimate_boundaries(
    published: Sequence[PublishedSeries], position: int | None
) -> dict[str, float] | None:
    """Boundaries for a series nobody published, from the published ones around it.

    Takes the nearest published series on each side of ``position`` and interpolates every
    grade both of them award, in proportion to how far the missing series sits from each.
    Boundaries are percentages of the component maximum, so the series are compared on a
    common scale whatever their own maximum was. A grade only one neighbour awards is not
    invented between them. With a neighbour on one side only, or neighbours that share no
    grade, the nearest single one stands. With a ``position`` that cannot be placed
    (a specimen, or no year) the latest series stands. ``None`` when nothing is published.

    Never raises, and never returns the input dicts.
    """
    if not published:
        return None
    if position is None:
        return dict(max(published, key=lambda s: s.position).boundaries)
    earlier = [s for s in published if s.position < position]
    later = [s for s in published if s.position > position]
    same = [s for s in published if s.position == position]
    if same:
        return dict(same[0].boundaries)
    before = max(earlier, key=lambda s: s.position) if earlier else None
    after = min(later, key=lambda s: s.position) if later else None
    if before is None and after is None:
        return None
    if before is None or after is None:
        only = before or after
        assert only is not None  # noqa: S101 -- one of the two is set
        return dict(only.boundaries)
    shared = before.boundaries.keys() & after.boundaries.keys()
    if not shared:
        nearer = before if position - before.position <= after.position - position else after
        return dict(nearer.boundaries)
    span = after.position - before.position
    toward_before = (after.position - position) / span
    return {
        grade: round(
            before.boundaries[grade] * toward_before
            + after.boundaries[grade] * (1.0 - toward_before),
            2,
        )
        for grade in before.boundaries
        if grade in shared
    }


def build_reference(rows: Iterable[ComponentThreshold]) -> Reference:
    """Index verified rows by series.

    An unverified row (``verified=False``) is a real transcription whose PDF
    could not be read; ``component_thresholds`` stores it as coverage awaiting
    verification, but nothing may cite Cambridge as its source
    (``lemely/db/models/thresholds.py``). Letting it be exact, or a neighbour an
    estimate leans on, would report a guess as the published boundary — so unverified
    rows are skipped here entirely. A series whose only row is unverified is a series
    nobody published, and is estimated like any other.

    A verified row with an empty threshold map is skipped too: it would shadow the
    series with an empty ``exact`` entry and return a grade set of {} as ``"exact"``.
    """
    exact: dict[str, dict[str, float]] = {}
    series: dict[tuple[str, int, int], list[PublishedSeries]] = {}
    for row in rows:
        if not row.verified or not row.thresholds:
            continue
        pct = _percentages(row.thresholds, row.max_mark)
        code = _SESSION_CODE_BY_MONTH[row.session_month]
        exact[
            _key(row.subject_code, code, row.session_year, row.paper_number, row.paper_variant)
        ] = pct
        position = series_position(row.session_month, row.session_year)
        if position is not None:
            component = (row.subject_code, row.paper_number, row.paper_variant)
            series.setdefault(component, []).append(PublishedSeries(position, pct))
    for published in series.values():
        published.sort(key=lambda s: s.position)
    return Reference(exact, series)


def lookup_boundaries(
    reference: Reference,
    *,
    subject_code: str,
    paper_number: int,
    paper_variant: int,
    month: SessionMonth | None,
    year: int | None,
) -> tuple[dict[str, float], BoundarySource]:
    """Boundaries for one series: published, estimated from its neighbours, or unavailable.

    ``paper_variant`` is whatever the syllabus keys its tier or variant on; the lookup
    only compares it for equality, which is what keeps one tier's boundaries out of another's.
    """
    if year is not None and month is not None and month != SessionMonth.specimen:
        key = _key(subject_code, _SESSION_CODE_BY_MONTH[month], year, paper_number, paper_variant)
        if key in reference.exact:
            return reference.exact[key], "exact"
    published = reference.series.get((subject_code, paper_number, paper_variant), [])
    estimate = estimate_boundaries(published, series_position(month, year))
    if estimate:
        return estimate, "interpolated"
    return {}, "unavailable"


def _load(session: Session) -> Reference:
    """Build the reference from the verified rows.

    Raises:
        EmptyGradeBoundaryStoreError: When zero verified rows exist at all — a
            fresh or unseeded database. Grading every paper against nothing would
            quietly give none of them a grade; refusing is the correct failure
            mode for a deployment that has not loaded its reference data. A single
            component with nothing published is a different thing and is not an
            error: it resolves to ``"unavailable"``.
    """
    reference = build_reference(session.scalars(sa.select(ComponentThreshold)))
    if not reference.exact:
        raise EmptyGradeBoundaryStoreError(
            "component_thresholds has no verified rows — refusing to grade against "
            "invented boundaries. Run `python scripts/ingest_thresholds.py` to ingest "
            "and verify CAIE grade thresholds before grading any paper."
        )
    return reference


_cache = VersionedCache(_load)


def invalidate_reference_cache() -> None:
    """Drop this process's cache at once. Other processes follow ``reference_version``."""
    _cache.invalidate()


class GradeBoundaryStore:
    """Resolver for grade boundaries, backed by ``component_thresholds``.

    Chain: the series itself → an interpolation of its neighbours → nothing.
    The source tag says which: ``"exact"``, ``"interpolated"`` or ``"unavailable"``
    (an empty map: the mark stands and there is no grade).

    The boundaries are read through the process cache on every call and never
    copied onto the instance: repositories hold one store for the life of the
    process, and a copy would hide every later correction from them. The
    constructor still loads them, so an empty table refuses at construction.
    """

    def __init__(
        self,
        sessionmaker: sessionmaker[Session] | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker or get_sessionmaker()
        self._reference()

    def _reference(self) -> Reference:
        return _cache.get(self._sessionmaker)

    @property
    def exact_key_count(self) -> int:
        """How many paper variants carry a real, published boundary set.

        X-03 reports this beside the observed ``boundary_source`` distribution:
        the count says how much of the corpus could ever resolve exactly, the
        distribution says how much actually did. Exposed as a property so the
        admin surface does not reach into the loaded maps (P4.7).
        """
        return len(self._reference().exact)

    @property
    def subject_default_count(self) -> int:
        """How many (subject, paper number) pairs have a published series to estimate from."""
        return len({(subject, number) for subject, number, _ in self._reference().series})

    def resolve(self, metadata: ExamMetadata) -> tuple[dict[str, float], BoundarySource]:
        """Return (boundary_map, source_tag) for one paper's series.

        Never raises for a series that is missing: ``"interpolated"`` boundaries are
        an estimate (callers flag it as one), and ``"unavailable"`` comes with an
        empty map, which :func:`~lemely.core.analytics.predict_grade` turns into no grade.
        """
        month = _MONTH_BY_LABEL.get(metadata.session_month)
        return lookup_boundaries(
            self._reference(),
            subject_code=metadata.subject_code,
            paper_number=metadata.paper_number,
            paper_variant=metadata.paper_variant,
            month=month,
            year=metadata.session_year,
        )
