"""Which sessions of which subjects a dataset holds in full (D15).

A cell is one subject in one exam session. Its expected components are the
``papers`` rows of that subject and session, or, when there are none, one per
``syllabus_papers`` number (any variant then counts). Practical tests are not expected, except
those marked like theory (:mod:`lemely.core.practical_papers`: the IGCSE sciences' Paper 5).

The grade boundaries, mark schemes and question papers are judged over each subject's window
(:mod:`lemely.core.coverage_window`: from the subject's first year, 2019 unless it says
otherwise, to the latest published series), so a gap in its first years is as red as one last
year. Exam dates keep the five-year look-back: a timetable is only useful ahead of its session.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Final, Literal

import sqlalchemy as sa

from lemely.core.coverage_window import (
    PUBLISHED_AFTER,
    first_year,
    has_no_thresholds,
    is_unpublished,
    months_for,
    series_published,
)
from lemely.core.practical_papers import marks_practical_paper
from lemely.reference_admin.errors import AdminError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import Change, DatasetId

CellState = Literal["loaded", "ready", "missing", "not_expected", "not_offered"]
#: One exam session: Cambridge's filename letter plus the two-digit year ("s24").
LETTERS: Final = {"january": "j", "feb_mar": "m", "may_june": "s", "oct_nov": "w", "specimen": "y"}
#: Every series a column can be; which of them a subject sits is :func:`months_for` its board.
_MONTHS: Final = ("january", "feb_mar", "may_june", "oct_nov")
_YEARS_BACK: Final = 5
#: (years after the session's year, month); always the first of the month.
_PUBLISHED: Final = PUBLISHED_AFTER
_TIMETABLED: Final = {
    "january": (-1, 9),
    "feb_mar": (-1, 9),
    "may_june": (-1, 12),
    "oct_nov": (0, 5),
}
_DATASETS: Final = ("grade_boundaries", "mark_schemes", "exam_dates", "corpus_files")
#: The datasets a student's marking needs, judged over each subject's whole window.
WINDOWED: Final[tuple[DatasetId, ...]] = ("grade_boundaries", "mark_schemes", "corpus_files")

#: (board, or None where the table has none; subject; month; year)
_Group = tuple[str | None, str, str, int]
#: (paper number, variant as a timetable states it: "22")
_Component = tuple[int, str]


@dataclass(frozen=True)
class Cell:
    session: str
    state: CellState
    have: int
    expected: int


@dataclass(frozen=True)
class SubjectCoverage:
    code: str
    name: str
    cells: list[Cell]


@dataclass(frozen=True)
class Coverage:
    sessions: list[str]
    subjects: list[SubjectCoverage]


def session_code(month: str, year: int) -> str:
    return f"{LETTERS[month]}{year % 100:02d}"


def expected_from(dataset: DatasetId, month: str, year: int) -> date:
    """The first day the dataset should hold this session."""
    years, first = (_TIMETABLED if dataset == "exam_dates" else _PUBLISHED)[month]
    return date(year + years, first, 1)


def today_utc() -> date:
    return datetime.now(UTC).date()


_LIVE: Final = {
    "grade_boundaries": "SELECT board::text, subject_code, session_month::text, session_year, "
    "paper_number, paper_number::text || paper_variant::text FROM component_thresholds",
    "mark_schemes": "SELECT p.board::text, p.subject_code, p.session_month::text, p.session_year, "
    "p.paper_number, p.paper_number::text || p.paper_variant::text "
    "FROM mark_schemes m JOIN papers p ON p.id = m.paper_id WHERE p.session_year IS NOT NULL",
    "exam_dates": "SELECT NULL, subject_code, session_month::text, session_year, paper_number, "
    "paper_variant FROM exam_dates",
    "corpus_files": "SELECT p.board::text, p.subject_code, p.session_month::text, p.session_year, "
    "p.paper_number, p.paper_number::text || p.paper_variant::text "
    "FROM corpus_files f JOIN papers p ON p.id = f.paper_id "
    "WHERE f.kind = 'question_paper' AND p.session_year IS NOT NULL",
}
_PAPERS: Final = (
    "SELECT board::text, subject_code, session_month::text, session_year, paper_number, "
    "paper_number::text || paper_variant::text FROM papers WHERE session_year IS NOT NULL"
)
#: Sessions any dataset has a row for (schemes and files imply a paper).
_ANY_ROW: Final = (
    "SELECT board::text, subject_code, session_month::text, session_year FROM component_thresholds "
    "UNION SELECT board::text, subject_code, session_month::text, session_year "
    "FROM option_thresholds "
    "UNION SELECT NULL, subject_code, session_month::text, session_year FROM exam_dates"
)

_Components = defaultdict[_Group, set[_Component]]


def _components(session: Session, sql: str) -> _Components:
    found: _Components = defaultdict(set)
    for board, subject, month, year, number, variant in session.execute(sa.text(sql)):
        found[(board, subject, month, year)].add((number, variant))
    return found


_DRAFT_FIELDS: Final = (
    "'kind', payload->'kind', 'board', payload->'board', "
    "'subjectCode', payload->'subjectCode', 'sessionMonth', payload->'sessionMonth', "
    "'sessionYear', payload->'sessionYear', 'paperNumber', payload->'paperNumber', "
    "'paperVariant', payload->'paperVariant', 'paper', payload->'paper'"
)


def _drafted(
    session: Session,
    dataset: DatasetId,
    pending: Sequence[Change] = (),
    *,
    drafts: bool = True,
) -> _Components:
    """Components a pending upsert would add, and those the changes in ``pending`` carry.

    ``pending`` is the rest of one publish (or release): its changes are not drafts here yet,
    but a subject switched on with them is whole once they are live. A publish judges only
    those and the live rows: drafts it does not carry stay unpublished, so pass ``drafts=False``.
    """
    found: _Components = defaultdict(set)
    payloads: list[dict[str, JsonValue]] = (
        list(
            session.scalars(
                sa.text(
                    f"SELECT jsonb_build_object({_DRAFT_FIELDS}) FROM reference_drafts "  # noqa: S608 -- constant
                    "WHERE dataset = :d AND status = 'pending' AND op = 'upsert'"
                ),
                {"d": dataset},
            )
        )
        if drafts
        else []
    )
    payloads += [
        change.payload
        for change in pending
        if change.dataset == dataset and change.op == "upsert" and change.payload is not None
    ]
    for row in payloads:
        payload: dict[str, JsonValue] | None = row
        if dataset == "corpus_files":
            paper = row["paper"] if row.get("kind") == "question_paper" else None
            payload = paper if isinstance(paper, dict) else None
        elif dataset == "grade_boundaries" and row.get("kind") != "component":
            payload = None
        if payload is None:
            continue
        year, number = payload.get("sessionYear"), payload.get("paperNumber")
        if not isinstance(year, int) or not isinstance(number, int):
            continue
        variant = str(payload.get("paperVariant"))
        board = None if dataset == "exam_dates" else str(payload.get("board"))
        group = (board, str(payload.get("subjectCode")), str(payload.get("sessionMonth")), year)
        found[group].add((number, variant if dataset == "exam_dates" else f"{number}{variant}"))
    return found


def compute_coverage(
    session: Session,
    dataset: DatasetId,
    *,
    today: date,
    only: str | None = None,
    assume_active: bool = False,
    pending: Sequence[Change] = (),
    drafts: bool = True,
) -> Coverage:
    """Every subject against its window of sessions (exam dates: the last five years).

    ``only`` limits the answer to one subject. ``assume_active`` judges a switched-off subject as
    it would be once on, which is how a switch-on is checked. ``pending`` is the rest of a
    publish and ``drafts`` whether the saved drafts count too: see :func:`_drafted`.
    """
    if dataset not in _DATASETS:
        raise AdminError("dataset_unavailable", 404)
    papers = _components(session, _PAPERS)
    live = _components(session, _LIVE[dataset])
    drafted = _drafted(session, dataset, pending, drafts=drafts)
    any_row = {tuple(r) for r in session.execute(sa.text(_ANY_ROW))}
    syllabus: defaultdict[tuple[str, str], set[int]] = defaultdict(set)
    practical: defaultdict[tuple[str, str], set[int]] = defaultdict(set)
    for board, subject, number, is_practical in session.execute(
        sa.text("SELECT board::text, subject_code, paper_number, practical FROM syllabus_papers")
    ):
        syllabus[(board, subject)].add(number)
        # A practical test marked like theory is expected like any other paper (T0.3b).
        if is_practical and not marks_practical_paper(subject, number):
            practical[(board, subject)].add(number)

    windowed = dataset in WINDOWED
    catalogue = [
        row
        for row in session.execute(
            sa.text(
                'SELECT code, name, board::text, active FROM subjects ORDER BY code COLLATE "C"'
            )
        )
        if only is None or row[0] == only
    ]
    start = (
        min((first_year(code) for code, _, _, _ in catalogue), default=first_year(""))
        if windowed
        else today.year - _YEARS_BACK
    )
    # A January column exists only while a subject that sits one is listed.
    months = [m for m in _MONTHS if any(m in months_for(board) for _, _, board, _ in catalogue)]
    columns = [
        (month, year)
        for year in range(start, today.year + 2)
        for month in months
        # Next year's sessions show once expected (in practice exam dates, D15).
        if year <= today.year or expected_from(dataset, month, year) <= today
    ]
    subjects: list[SubjectCoverage] = []
    for code, name, board, active in catalogue:
        cells: list[Cell] = []
        for month, year in columns:
            group: _Group = (board, code, month, year)
            stored: _Group = (None, code, month, year) if dataset == "exam_dates" else group
            skip = practical[(board, code)] if windowed else set()
            label = session_code(month, year)
            exact = {c for c in papers.get(group, set()) if c[0] not in skip}
            # A paper no source has is excepted, not missing (owner decision 128).
            excepted = {c for c in exact if windowed and is_unpublished(code, label, c[1])}
            exact -= excepted
            numbers = syllabus[(board, code)] - skip
            offered = (
                (active or assume_active)
                and month in months_for(board)
                and (
                    exact
                    or (
                        numbers
                        and (
                            month not in ("january", "feb_mar")
                            or group in any_row
                            or (None, code, month, year) in any_row
                        )
                    )
                )
            )
            # Before the subject's first session, a session no source has, one whose every
            # paper is excepted, or grade boundaries the board never published.
            if (
                not offered
                or (excepted and not exact)
                or (windowed and (year < first_year(code) or is_unpublished(code, label)))
                or (dataset == "grade_boundaries" and has_no_thresholds(board, month, year))
            ):
                cells.append(Cell(label, "not_offered", 0, 0))
                continue
            here, pending_here = live.get(stored, set()), drafted.get(stored, set())
            if exact:
                have, expected = len(exact & here), len(exact)
                ready = exact <= here | pending_here
            else:
                held = {n for n, _ in here}
                have, expected = len(numbers & held), len(numbers)
                ready = numbers <= held | {n for n, _ in pending_here}
            state: CellState = "missing"
            if (
                not series_published(board, month, year, today=today)
                if windowed
                else today < expected_from(dataset, month, year)
            ):
                state = "not_expected"
            elif have == expected:
                state = "loaded"
            elif ready:
                state = "ready"
            cells.append(Cell(label, state, have, expected))
        subjects.append(SubjectCoverage(code, name, cells))
    return Coverage([session_code(m, y) for m, y in columns], subjects)


def window_gaps(
    session: Session,
    code: str,
    *,
    today: date,
    pending: Sequence[Change] = (),
    drafts: bool = True,
) -> dict[DatasetId, list[str]]:
    """The red cells of one subject's window, per dataset, judged as if it were switched on.

    A cell is red when rows are missing and no draft (or change in ``pending``) would fill it;
    with ``drafts=False`` only live rows and ``pending`` count (a publish).
    Only the datasets a student's marking needs are judged: see :data:`WINDOWED`.
    """
    gaps: dict[DatasetId, list[str]] = {}
    for dataset in WINDOWED:
        found = compute_coverage(
            session,
            dataset,
            today=today,
            only=code,
            assume_active=True,
            pending=pending,
            drafts=drafts,
        )
        red = [c.session for s in found.subjects for c in s.cells if c.state == "missing"]
        if red:
            gaps[dataset] = red
    return gaps


def window_expects(
    session: Session, code: str, *, today: date, pending: Sequence[Change] = ()
) -> bool:
    """Whether one subject's window holds any expected cell (loaded, ready or missing).

    A subject with no papers in its catalogue has none, so no cell of it can be red:
    :func:`window_gaps` alone would call it whole.
    """
    for dataset in WINDOWED:
        found = compute_coverage(
            session, dataset, today=today, only=code, assume_active=True, pending=pending
        )
        if any(c.state in ("loaded", "ready", "missing") for s in found.subjects for c in s.cells):
            return True
    return False


def coverage_figures(coverage: Coverage) -> tuple[float | None, int]:
    """``(coveragePct, gaps)``: loaded cells among the expected ones, and missing cells.

    The percentage is rounded down, so 100 means every expected cell is loaded.
    """
    states = [cell.state for subject in coverage.subjects for cell in subject.cells]
    loaded, missing = states.count("loaded"), states.count("missing")
    total = loaded + states.count("ready") + missing
    return (math.floor(loaded * 1000 / total) / 10 if total else None), missing
