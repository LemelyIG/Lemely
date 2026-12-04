"""Which sessions of which subjects a dataset holds in full (D15).

A cell is one subject in one exam session. Its expected components are the
``papers`` rows of that subject and session, or, when there are none, one per
``syllabus_papers`` number (any variant then counts).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Final, Literal

import sqlalchemy as sa

from lemely.reference_admin.errors import AdminError

if TYPE_CHECKING:
    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import DatasetId

CellState = Literal["loaded", "ready", "missing", "not_expected", "not_offered"]
#: One exam session: Cambridge's filename letter plus the two-digit year ("s24").
LETTERS: Final = {"feb_mar": "m", "may_june": "s", "oct_nov": "w", "specimen": "y"}
_MONTHS: Final = ("feb_mar", "may_june", "oct_nov")
_YEARS_BACK: Final = 5
#: (years after the session's year, month); always the first of the month.
_PUBLISHED: Final = {"feb_mar": (0, 6), "may_june": (0, 9), "oct_nov": (1, 2)}
_TIMETABLED: Final = {"feb_mar": (-1, 9), "may_june": (-1, 12), "oct_nov": (0, 5)}
_DATASETS: Final = ("grade_boundaries", "mark_schemes", "exam_dates", "corpus_files")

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


def _drafted(session: Session, dataset: DatasetId) -> _Components:
    """Components a pending upsert would add."""
    found: _Components = defaultdict(set)
    fields = (
        "'kind', payload->'kind', 'board', payload->'board', "
        "'subjectCode', payload->'subjectCode', 'sessionMonth', payload->'sessionMonth', "
        "'sessionYear', payload->'sessionYear', 'paperNumber', payload->'paperNumber', "
        "'paperVariant', payload->'paperVariant', 'paper', payload->'paper'"
    )
    for row in session.scalars(
        sa.text(
            f"SELECT jsonb_build_object({fields}) FROM reference_drafts "  # noqa: S608 -- constant
            "WHERE dataset = :d AND status = 'pending' AND op = 'upsert'"
        ),
        {"d": dataset},
    ):
        payload: dict[str, JsonValue] | None = row
        if dataset == "corpus_files":
            paper = row["paper"] if row["kind"] == "question_paper" else None
            payload = paper if isinstance(paper, dict) else None
        elif dataset == "grade_boundaries" and row["kind"] != "component":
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


def compute_coverage(session: Session, dataset: DatasetId, *, today: date) -> Coverage:
    """Every subject against every session of the last five years and this one."""
    if dataset not in _DATASETS:
        raise AdminError("dataset_unavailable", 404)
    papers = _components(session, _PAPERS)
    live = _components(session, _LIVE[dataset])
    drafted = _drafted(session, dataset)
    any_row = {tuple(r) for r in session.execute(sa.text(_ANY_ROW))}
    syllabus: defaultdict[tuple[str, str], set[int]] = defaultdict(set)
    for board, subject, number in session.execute(
        sa.text("SELECT board::text, subject_code, paper_number FROM syllabus_papers")
    ):
        syllabus[(board, subject)].add(number)

    columns = [
        (month, year)
        for year in range(today.year - _YEARS_BACK, today.year + 2)
        for month in _MONTHS
        # Next year's sessions show once expected (in practice exam dates, D15).
        if year <= today.year or expected_from(dataset, month, year) <= today
    ]
    subjects: list[SubjectCoverage] = []
    for code, name, board, active in session.execute(
        sa.text('SELECT code, name, board::text, active FROM subjects ORDER BY code COLLATE "C"')
    ):
        cells: list[Cell] = []
        for month, year in columns:
            group: _Group = (board, code, month, year)
            stored: _Group = (None, code, month, year) if dataset == "exam_dates" else group
            exact = papers.get(group, set())
            numbers = syllabus[(board, code)]
            offered = active and (
                exact
                or (
                    numbers
                    and (
                        month != "feb_mar"
                        or group in any_row
                        or (None, code, month, year) in any_row
                    )
                )
            )
            label = session_code(month, year)
            if not offered:
                cells.append(Cell(label, "not_offered", 0, 0))
                continue
            here, pending = live.get(stored, set()), drafted.get(stored, set())
            if exact:
                have, expected = len(exact & here), len(exact)
                ready = exact <= here | pending
            else:
                held = {n for n, _ in here}
                have, expected = len(numbers & held), len(numbers)
                ready = numbers <= held | {n for n, _ in pending}
            state: CellState = "missing"
            if today < expected_from(dataset, month, year):
                state = "not_expected"
            elif have == expected:
                state = "loaded"
            elif ready:
                state = "ready"
            cells.append(Cell(label, state, have, expected))
        subjects.append(SubjectCoverage(code, name, cells))
    return Coverage([session_code(m, y) for m, y in columns], subjects)


def coverage_figures(coverage: Coverage) -> tuple[float | None, int]:
    """``(coveragePct, gaps)``: loaded cells among the expected ones, and missing cells.

    The percentage is rounded down, so 100 means every expected cell is loaded.
    """
    states = [cell.state for subject in coverage.subjects for cell in subject.cells]
    loaded, missing = states.count("loaded"), states.count("missing")
    total = loaded + states.count("ready") + missing
    return (math.floor(loaded * 1000 / total) / 10 if total else None), missing
