"""CAIE grade boundary resolver, backed by ``component_thresholds``.

Was bundled static JSON; the table is the source of truth now (Task 12's
ingest wrote 1,354 component rows and 716 option rows, 2006-2026). The public
shape is deliberately unchanged — ``resolve`` still returns the same
``(dict[str, float], BoundarySource)`` pair via the same three-rung fallback
chain — because ``attempts.boundary_source`` records which rung answered on
every graded paper ever recorded, and that three-way distinction is a stored
fact, not an implementation detail free to change.

Only raw marks and ``max_mark`` are stored; percentages are computed from them
at read time (:func:`_percentages`) and never written down, so every stored
number stays one a human can check against the source PDF.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import mean
from typing import TYPE_CHECKING, Literal

import sqlalchemy as sa

from lemely.db.models.enums import ExamBoard, SessionMonth
from lemely.db.models.thresholds import ComponentThreshold
from lemely.db.pearson_paper import columns_to_paper_code, is_pearson_subject
from lemely.db.session import get_sessionmaker
from lemely.io.reference_version import VersionedCache
from lemely.runtime.errors import EmptyGradeBoundaryStoreError

if TYPE_CHECKING:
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

# Chronological order of sessions within a calendar year, for finding "the most
# recent session" a paper number was examined in. Specimen carries no real
# session and is never the most recent (see `_load`).
_MONTH_ORDER: dict[SessionMonth, int] = {
    SessionMonth.january: 0,
    SessionMonth.feb_mar: 1,
    SessionMonth.may_june: 2,
    SessionMonth.oct_nov: 3,
    SessionMonth.specimen: -1,
}

BoundarySource = Literal["exact", "subject_default", "global_default"]


def _default_key(subject_code: str, paper_number: int, paper_variant: int) -> str:
    """The subject-default bucket a paper falls into.

    Cambridge: ``(subject, paper number)``, whatever the variant: ``0625_p4``. Those keys are
    unchanged. Pearson keeps its tier (and the regional R flag) in ``paper_variant``, so a
    bucket per paper number would blend Foundation's grades 5 to 1 with Higher's 9 to 4. A
    Pearson bucket is per printed paper instead: ``4MA1_p1H``, ``4MA1_p2FR``. A Pearson
    variant outside the F/H/R encoding gets a bucket of its own and joins no tier's default.
    """
    if not is_pearson_subject(subject_code):
        return f"{subject_code}_p{paper_number}"
    try:
        label = columns_to_paper_code(paper_number, paper_variant).label
    except ValueError:
        return f"{subject_code}_p{paper_number}_variant{paper_variant}"
    return f"{subject_code}_p{label}"


def _board_of(subject_code: str) -> ExamBoard:
    """The exam board of a subject code: Pearson's codes are Edexcel, every other is Cambridge."""
    return ExamBoard.edexcel if is_pearson_subject(subject_code) else ExamBoard.caie


# (exact, subject defaults, global default per board). The global default is per board because
# the boards grade on different scales (Cambridge A*-G, Pearson 9-1): one pooled map would
# put "9".."1" beside "A*".."G".
_ReferenceTuple = tuple[
    dict[str, dict[str, float]],
    dict[str, dict[str, float]],
    dict[ExamBoard, dict[str, float]],
]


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
    code = _SESSION_CODE[metadata.session_month]
    year_suffix = str(metadata.session_year)[-2:]
    return (
        f"{metadata.subject_code}_{code}{year_suffix}"
        f"_p{metadata.paper_number}{metadata.paper_variant}"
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


def _load(session: Session) -> _ReferenceTuple:
    """Build the exact/subject-default/global-default maps from verified rows only.

    An unverified row (``verified=False``) is a real transcription whose PDF
    could not be read; ``component_thresholds`` stores it as coverage awaiting
    verification, but nothing may cite Cambridge as its source
    (``lemely/db/models/thresholds.py``). Letting it populate ``exact`` or
    either average would report a guess as ``boundary_source="exact"`` — worse
    than the fallback the chain exists to provide — so unverified rows are
    skipped here entirely. A paper whose only row is unverified falls through
    to the subject/global default instead, which is the intended behaviour.

    ``by_paper`` is keyed by :func:`_default_key`: ``(subject_code, paper_number)`` for
    Cambridge, and per printed paper (tier and R flag included) for Pearson, rather than
    just ``subject_code``, so the fallback map for a Core paper is built only from
    other Core papers. Grade vocabularies differ by tier at the same subject
    (Core C-G, Extended A*-G) — grouping by subject alone would let an
    Extended paper's A/B boundaries leak into a Core paper's fallback, which a
    Core candidate can never be awarded.

    Which GRADES a paper number's default may offer is a structural fact about
    the *current* syllabus, not something to average across two decades: CAIE
    has renumbered/retiered papers, so a given (subject, paper_number) can mean
    something different in 2014 than it does today (0625 paper 1 carried a B
    threshold only in 2014-2015, and is Core-only, C-G, every other year on
    record). The grade SET for a paper's default is therefore taken from its
    most recent session's rows only; the threshold VALUE for each grade in that
    set is still averaged across every verified row that carries it, across
    all years — only the vocabulary is year-scoped, not the arithmetic.

    Raises:
        EmptyGradeBoundaryStoreError: When zero verified rows exist at all — a
            fresh or unseeded database. Inventing a global default here (as an
            earlier version of this store did) would grade every paper against
            numbers Cambridge never published; refusing to grade is the
            correct failure mode instead.
    """
    exact: dict[str, dict[str, float]] = {}
    by_paper: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    latest_session: dict[str, tuple[int, int]] = {}
    latest_grades: dict[str, set[str]] = defaultdict(set)
    everything: dict[ExamBoard, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for row in session.scalars(sa.select(ComponentThreshold)):
        if not row.verified:
            continue
        if not row.thresholds:
            # A verified row with an empty threshold map contributes nothing but
            # an empty ``exact`` entry, which would shadow the paper's usable
            # subject default and return a grade set of {} as ``boundary_source
            # ="exact"``. Skip it so the fallback chain runs instead.
            continue
        pct = _percentages(row.thresholds, row.max_mark)
        code = _SESSION_CODE_BY_MONTH[row.session_month]
        year_suffix = row.session_year % 100
        key = f"{row.subject_code}_{code}{year_suffix:02d}_p{row.paper_number}{row.paper_variant}"
        exact[key] = pct

        paper_key = _default_key(row.subject_code, row.paper_number, row.paper_variant)
        session_key = (row.session_year, _MONTH_ORDER[row.session_month])
        board_grades = everything[_board_of(row.subject_code)]
        for grade, value in pct.items():
            by_paper[paper_key][grade].append(value)
            board_grades[grade].append(value)
        current_latest = latest_session.get(paper_key)
        if current_latest is None or session_key > current_latest:
            latest_session[paper_key] = session_key
            latest_grades[paper_key] = set(pct)
        elif session_key == current_latest:
            latest_grades[paper_key] |= set(pct)

    subject_defaults = {
        paper_key: {
            g: round(mean(v), 2) for g, v in grades.items() if g in latest_grades[paper_key]
        }
        for paper_key, grades in by_paper.items()
    }
    if not everything:
        raise EmptyGradeBoundaryStoreError(
            "component_thresholds has no verified rows — refusing to grade against "
            "invented boundaries. Run `python scripts/ingest_thresholds.py` to ingest "
            "and verify CAIE grade thresholds before grading any paper."
        )
    global_default = {
        board: {g: round(mean(v), 2) for g, v in grades.items()}
        for board, grades in everything.items()
    }
    return exact, subject_defaults, global_default


_cache = VersionedCache(_load)


def invalidate_reference_cache() -> None:
    """Drop this process's cache at once. Other processes follow ``reference_version``."""
    _cache.invalidate()


class GradeBoundaryStore:
    """Resolver for CAIE grade boundaries, backed by ``component_thresholds``.

    Fallback chain: exact key → subject default → global default (per exam board).
    source_tag vocabulary matches GradePrediction.boundary_source Literal values.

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

    def _reference(self) -> _ReferenceTuple:
        return _cache.get(self._sessionmaker)

    @property
    def exact_key_count(self) -> int:
        """How many paper variants carry a real, published boundary set.

        X-03 reports this beside the observed ``boundary_source`` distribution:
        the count says how much of the corpus could ever resolve exactly, the
        distribution says how much actually did. Exposed as a property so the
        admin surface does not reach into the loaded maps (P4.7).
        """
        return len(self._reference()[0])

    @property
    def subject_default_count(self) -> int:
        """How many (subject, paper number) pairs carry a fallback boundary set."""
        return len(self._reference()[1])

    def resolve(self, metadata: ExamMetadata) -> tuple[dict[str, float], BoundarySource]:
        """Return (boundary_map, source_tag) using the fallback chain.

        source_tag is one of: 'exact', 'subject_default', 'global_default'.
        The subject-default rung is scoped to ``(subject_code, paper_number)``,
        never subject alone, so a Core paper's fallback never contains a grade
        (e.g. "A") sourced entirely from Extended papers of the same subject.
        """
        exact, defaults, global_default = self._reference()
        key = _make_key(metadata)
        if key and key in exact:
            return exact[key], "exact"

        paper_key = _default_key(
            metadata.subject_code, metadata.paper_number, metadata.paper_variant
        )
        if paper_key in defaults:
            return defaults[paper_key], "subject_default"

        # Per board, so a Cambridge paper never sees Pearson's 9-1 and a Pearson paper never
        # sees A*-G. A board with no verified rows gets an empty map here, never the other
        # board's. That is not yet "no grade": analytics.py grades with
        # ``boundaries or DEFAULT_GRADE_BOUNDARIES``, so an empty map still ends up on the
        # invented A-E scale. The real fix is the "unavailable" path in #464.
        return global_default.get(_board_of(metadata.subject_code), {}), "global_default"
