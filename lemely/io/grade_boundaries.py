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
series with no boundary document) is estimated rather than left ungraded
(:func:`lookup_boundaries`): from the nearest published series of the same
syllabus, component and variant on either side (:func:`estimate_boundaries`);
failing that, from the paper's other variants; failing that, from the average of
every Cambridge paper. Pearson's variant is a tier (Foundation, Higher), so a tiered
syllabus never leaves its own tier. Only when nothing at all exists is a grade
``"unavailable"``.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import mean
from typing import TYPE_CHECKING, Literal, NamedTuple

import sqlalchemy as sa

from lemely.db.models.academic import Subject
from lemely.db.models.enums import BoundarySource as StoredBoundarySource
from lemely.db.models.enums import ExamBoard, SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.db.pearson_paper import is_pearson_subject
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
    "January": "j",
}

# The reverse mapping, keyed on the ORM enum, for building keys from stored rows.
_SESSION_CODE_BY_MONTH: dict[SessionMonth, str] = {
    SessionMonth.may_june: "m",
    SessionMonth.oct_nov: "w",
    SessionMonth.feb_mar: "s",
    SessionMonth.specimen: "sp",
    SessionMonth.january: "j",
}

_MONTH_BY_LABEL: dict[str, SessionMonth] = {
    "May/June": SessionMonth.may_june,
    "Oct/Nov": SessionMonth.oct_nov,
    "Feb/Mar": SessionMonth.feb_mar,
    "Specimen": SessionMonth.specimen,
    "January": SessionMonth.january,
}

# Where each series falls in the year, in months. Only the order and the gaps between
# series matter: a boundary is interpolated by how far the missing series sits from each
# neighbour. Specimen carries no real session and has no place.
_MONTH_NUMBER: dict[SessionMonth, int] = {
    SessionMonth.january: 1,
    SessionMonth.feb_mar: 3,
    SessionMonth.may_june: 6,
    SessionMonth.oct_nov: 11,
}

#: What :meth:`GradeBoundaryStore.resolve` reports, best first: a published series; an
#: estimate from the neighbouring series (of this variant, or of a sibling variant); the
#: average of every Cambridge paper (``global_default``); or nothing at all
#: (``unavailable``: an empty map, so the mark stands without a grade).
BoundarySource = Literal["exact", "interpolated", "global_default", "unavailable"]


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
    #: The variant is part of the key, so a tiered syllabus's tiers never blend.
    series: dict[tuple[str, int, int], list[PublishedSeries]]
    #: Syllabuses whose ``paper_variant`` is a tier of the paper (Pearson's Foundation and
    #: Higher: different papers, not interchangeable variants). They are estimated from
    #: their own tier's series only.
    tiered: frozenset[str]
    #: The average over every Cambridge row, for a paper nothing else can answer for.
    global_default: dict[str, float]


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


def build_reference(
    rows: Iterable[ComponentThreshold], tiered_subjects: Iterable[str] = ()
) -> Reference:
    """Index verified rows by series, and average them into the global default.

    An unverified row (``verified=False``) is a real transcription whose PDF
    could not be read; ``component_thresholds`` stores it as coverage awaiting
    verification, but nothing may cite Cambridge as its source
    (``lemely/db/models/thresholds.py``). Letting it be exact, a neighbour an
    estimate leans on, or part of the average would report a guess as the
    published boundary -- so unverified rows are skipped here entirely. A series whose
    only row is unverified is a series nobody published, and is estimated like any other.

    A verified row with an empty threshold map is skipped too: it would shadow the
    series with an empty ``exact`` entry and return a grade set of {} as ``"exact"``.

    A syllabus is tiered when its board is not Cambridge (``tiered_subjects`` names the
    ones the catalogue says so about; a row's own board adds to them) or when its code is
    one of Pearson's (:func:`lemely.db.pearson_paper.is_pearson_subject`: the board column
    defaults to Cambridge and a catalogue row can be missing, so the code decides too). Its
    rows stay out of the global average, which would blend one tier into another.
    """
    kept = [row for row in rows if row.verified and row.thresholds]
    tiered = frozenset(tiered_subjects) | {
        r.subject_code
        for r in kept
        if r.board != ExamBoard.caie or is_pearson_subject(r.subject_code)
    }
    exact: dict[str, dict[str, float]] = {}
    series: dict[tuple[str, int, int], list[PublishedSeries]] = {}
    everything: dict[str, list[float]] = defaultdict(list)
    for row in kept:
        pct = _percentages(row.thresholds, row.max_mark)
        code = _SESSION_CODE_BY_MONTH[row.session_month]
        exact[
            _key(row.subject_code, code, row.session_year, row.paper_number, row.paper_variant)
        ] = pct
        position = series_position(row.session_month, row.session_year)
        if position is not None:
            component = (row.subject_code, row.paper_number, row.paper_variant)
            series.setdefault(component, []).append(PublishedSeries(position, pct))
        if row.subject_code in tiered:
            continue
        for grade, value in pct.items():
            everything[grade].append(value)
    for published in series.values():
        published.sort(key=lambda s: s.position)
    global_default = {g: round(mean(v), 2) for g, v in everything.items()}
    return Reference(exact, series, tiered, global_default)


def _blend(maps: Sequence[dict[str, float]]) -> dict[str, float]:
    """The mean of boundary maps, over the grades every one of them awards.

    With no grade in common, the first map stands (callers order them nearest first).
    """
    shared = set(maps[0]).intersection(*maps[1:])
    if not shared:
        return dict(maps[0])
    return {grade: round(mean(m[grade] for m in maps), 2) for grade in maps[0] if grade in shared}


def _from_other_variants(
    reference: Reference,
    subject_code: str,
    paper_number: int,
    paper_variant: int,
    when: tuple[str, int] | None,
    position: int | None,
) -> dict[str, float] | None:
    """Boundaries for a paper from its sibling variants, nearest variant number first.

    This series (``when``: session code and year) if a sibling published it, else the
    siblings' neighbouring series. ``None`` when the paper has no other variant.
    """
    siblings = sorted(
        (
            variant
            for (subject, number, variant) in reference.series
            if subject == subject_code and number == paper_number and variant != paper_variant
        ),
        key=lambda variant: (abs(variant - paper_variant), variant),
    )
    if when is not None:
        same_series = [
            reference.exact[key]
            for variant in siblings
            if (key := _key(subject_code, *when, paper_number, variant)) in reference.exact
        ]
        if same_series:
            return _blend(same_series)
    estimates = [
        estimate
        for variant in siblings
        if (
            estimate := estimate_boundaries(
                reference.series[(subject_code, paper_number, variant)], position
            )
        )
    ]
    return _blend(estimates) if estimates else None


def lookup_boundaries(
    reference: Reference,
    *,
    subject_code: str,
    paper_number: int,
    paper_variant: int,
    month: SessionMonth | None,
    year: int | None,
) -> tuple[dict[str, float], BoundarySource]:
    """Boundaries for one series, from the best source that has any.

    In order: the series itself; its variant's neighbouring series (interpolated, see
    :func:`estimate_boundaries`); the paper's other variants, in this series and then in
    their neighbouring ones; every Cambridge paper's average. ``"unavailable"`` with an
    empty map only when none of them exists.

    A tiered syllabus (Pearson: ``paper_variant`` is Foundation or Higher, different papers
    rather than variants of one) stops after its own tier's neighbours: every later rung
    would blend one tier into another.
    """
    position = series_position(month, year)
    # A series with a place has a real month and a year; published series are keyed on both.
    when = (
        (_SESSION_CODE_BY_MONTH[month], year)
        if position is not None and month is not None and year is not None
        else None
    )
    if when is not None:
        key = _key(subject_code, *when, paper_number, paper_variant)
        if key in reference.exact:
            return reference.exact[key], "exact"
    estimate = estimate_boundaries(
        reference.series.get((subject_code, paper_number, paper_variant), []), position
    )
    if estimate:
        return estimate, "interpolated"
    if subject_code in reference.tiered or is_pearson_subject(subject_code):
        return {}, "unavailable"
    sibling = _from_other_variants(
        reference, subject_code, paper_number, paper_variant, when, position
    )
    if sibling:
        return sibling, "interpolated"
    if reference.global_default:
        return reference.global_default, "global_default"
    return {}, "unavailable"


def _load(session: Session) -> Reference:
    """Build the reference from the verified rows.

    Raises:
        EmptyGradeBoundaryStoreError: When zero verified rows exist at all -- a
            fresh or unseeded database. Grading every paper against nothing would
            quietly give none of them a grade; refusing is the correct failure
            mode for a deployment that has not loaded its reference data. A single
            component with nothing published is a different thing and is not an
            error: it is estimated, or resolves to ``"unavailable"``.
    """
    other_boards = session.scalars(sa.select(Subject.code).where(Subject.board != ExamBoard.caie))
    reference = build_reference(session.scalars(sa.select(ComponentThreshold)), other_boards)
    if not reference.exact:
        raise EmptyGradeBoundaryStoreError(
            "component_thresholds has no verified rows -- refusing to grade against "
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

    Chain, best first (:func:`lookup_boundaries`): the series itself, an interpolation of
    its neighbours, a sibling variant's boundaries, the average of every Cambridge paper.
    The source tag says which: ``"exact"``, ``"interpolated"``, ``"global_default"``, or
    ``"unavailable"`` when none exists (an empty map: the mark stands and there is no grade).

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
