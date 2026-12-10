"""Per-exam class views for the teacher papers screens (redesign lane L8).

An *exam* is one paper sitting: subject code, paper number, variant, session
month and year. A class's exam is every rostered student's latest
grade-bearing attempt at that sitting. Everything here is pure so the router
and its tests share one computation.

Unshared papers (D9) are carried so a teacher can still see and reshare them,
but they never feed an average, the histogram, a question average or the
heatmap gate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lemely.core.exam_codes import EXAM_SUBJECT_CODE_RE
from lemely.core.history import GRADE_ORDER, PaperRecord, is_grade_bearing
from lemely.core.rounding import round_half_up

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from lemely.core.exam_codes import SessionMonthLabel

HEATMAP_MIN_PAPERS = 5
"""Shared papers needed before the heatmap tab unlocks (frame Z_exam_sparse)."""

WEAK_QUESTION_PERCENT = 40
"""A question whose class average sits below this is drawn as weak."""

_SESSION_SLUG: dict[SessionMonthLabel, str] = {
    "May/June": "mj",
    "Oct/Nov": "on",
    "Feb/Mar": "fm",
    "Specimen": "sp",
    "January": "ja",
}
_SLUG_SESSION: dict[str, SessionMonthLabel] = {slug: month for month, slug in _SESSION_SLUG.items()}
_SESSION_SHORT: dict[SessionMonthLabel, str] = {
    "May/June": "May/Jun",
    "Oct/Nov": "Oct/Nov",
    "Feb/Mar": "Feb/Mar",
    "Specimen": "Specimen",
    "January": "Jan",
}
# The code is any subject code the platform stores (Cambridge's four digits, or a Pearson code),
# the slug any month in ``_SESSION_SLUG``: both read from their one definition, so a month or
# code added there parses here with no second edit.
_KEY_RE = re.compile(
    rf"^(?P<code>{EXAM_SUBJECT_CODE_RE.pattern})-(?P<paper>[1-9])(?P<variant>[1-9])-"
    rf"(?P<slug>{'|'.join(map(re.escape, _SLUG_SESSION))})-(?P<year>\d{{4}}|x)$"
)
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class ExamIdentity:
    """One paper sitting."""

    subject_code: str
    paper_number: int
    paper_variant: int
    session_month: SessionMonthLabel
    session_year: int | None

    @property
    def key(self) -> str:
        """URL-safe id, e.g. ``0580-42-mj-2025``."""
        year = str(self.session_year) if self.session_year is not None else "x"
        slug = _SESSION_SLUG[self.session_month]
        return f"{self.subject_code}-{self.paper_number}{self.paper_variant}-{slug}-{year}"

    @property
    def code_label(self) -> str:
        """``0580/42``."""
        return f"{self.subject_code}/{self.paper_number}{self.paper_variant}"

    @property
    def session_label(self) -> str:
        """``May/Jun 2025`` or ``Specimen``."""
        short = _SESSION_SHORT[self.session_month]
        return f"{short} {self.session_year}" if self.session_year is not None else short


def identity_of(record: PaperRecord) -> ExamIdentity:
    """The sitting ``record`` belongs to."""
    m = record.metadata
    return ExamIdentity(
        m.subject_code, m.paper_number, m.paper_variant, m.session_month, m.session_year
    )


def parse_exam_key(key: str) -> ExamIdentity | None:
    """Inverse of :attr:`ExamIdentity.key`; ``None`` for anything malformed."""
    match = _KEY_RE.fullmatch(key)
    if match is None:
        return None
    year = match["year"]
    return ExamIdentity(
        subject_code=match["code"],
        paper_number=int(match["paper"]),
        paper_variant=int(match["variant"]),
        session_month=_SLUG_SESSION[match["slug"]],
        session_year=None if year == "x" else int(year),
    )


@dataclass(frozen=True)
class QuestionCell:
    """One student's mark on one question. ``awarded is None`` means left blank.

    ``not_counted`` is an optional question left out of the paper total because the
    student's better questions count instead; the class question statistics skip it.
    """

    question_id: str
    topic: str | None
    awarded: int | None
    maximum: int
    question_result_id: str
    not_counted: bool = False


@dataclass(frozen=True)
class ExamPaper:
    """One rostered student's attempt at one exam."""

    student_id: str
    display_name: str
    record: PaperRecord
    unshared: bool
    cells: tuple[QuestionCell, ...] = ()
    previous_percentage: float | None = None

    @property
    def attempt_id(self) -> str:
        """The record's attempt id, empty when unset."""
        return self.record.attempt_id or ""

    @property
    def delta(self) -> int | None:
        """Whole-percent change since this student's previous paper in the subject."""
        if self.previous_percentage is None:
            return None
        return round_half_up(self.record.percentage - self.previous_percentage)


@dataclass(frozen=True)
class QuestionStat:
    """Class average on one question, over shared papers."""

    question_id: str
    topic: str | None
    maximum: int
    average_percent: int
    blank_count: int
    answered_count: int
    not_counted: bool = False
    """No shared paper counts this optional question, so it has no class average."""


@dataclass(frozen=True)
class ExamSummary:
    """Everything the Summary and Heatmap views draw for one exam."""

    identity: ExamIdentity
    paper_count: int
    unshared_count: int
    average: int | None
    highest: int | None
    lowest: int | None
    grade_counts: tuple[tuple[str, int], ...]
    questions: tuple[QuestionStat, ...]
    students: tuple[ExamPaper, ...]
    heatmap_ready: bool


def natural_question_key(question_id: str) -> tuple[tuple[int, int | str], ...]:
    """Sort key so ``2a`` < ``2b`` < ``10``."""
    parts = re.findall(r"\d+|\D+", question_id)
    return tuple((0, int(p)) if p.isdigit() else (1, p.lower()) for p in parts)


def previous_in_subject(records: Sequence[PaperRecord], record: PaperRecord) -> float | None:
    """Percentage of the latest grade-bearing paper in the same subject before ``record``."""
    earlier = [
        r
        for r in records
        if is_grade_bearing(r)
        and r.metadata.subject_code == record.metadata.subject_code
        and r.recorded_at < record.recorded_at
        and r.attempt_id != record.attempt_id
    ]
    if not earlier:
        return None
    return max(earlier, key=lambda r: r.recorded_at).percentage


def group_by_exam(papers: Iterable[ExamPaper]) -> dict[str, list[ExamPaper]]:
    """Group by exam key, keeping each student's latest attempt at that exam."""
    latest: dict[tuple[str, str], ExamPaper] = {}
    for paper in papers:
        slot = (identity_of(paper.record).key, paper.student_id)
        held = latest.get(slot)
        if held is None or paper.record.recorded_at > held.record.recorded_at:
            latest[slot] = paper
    groups: dict[str, list[ExamPaper]] = {}
    for (key, _student), paper in latest.items():
        groups.setdefault(key, []).append(paper)
    return groups


def _question_stats(shared: Sequence[ExamPaper]) -> tuple[QuestionStat, ...]:
    awarded: dict[str, int] = {}
    possible: dict[str, int] = {}
    maximum: dict[str, int] = {}
    blanks: dict[str, int] = {}
    answered: dict[str, int] = {}
    topics: dict[str, str | None] = {}
    seen: set[str] = set()
    for paper in shared:
        for cell in paper.cells:
            qid = cell.question_id
            seen.add(qid)
            topics.setdefault(qid, cell.topic)
            maximum[qid] = max(maximum.get(qid, 0), cell.maximum)
            if cell.not_counted:  # left out of this paper's total: not in the class average
                continue
            possible[qid] = possible.get(qid, 0) + cell.maximum
            if cell.awarded is None:
                blanks[qid] = blanks.get(qid, 0) + 1
            else:
                awarded[qid] = awarded.get(qid, 0) + cell.awarded
                answered[qid] = answered.get(qid, 0) + 1
    stats = [
        QuestionStat(
            question_id=qid,
            topic=topics[qid],
            maximum=maximum[qid],
            average_percent=round_half_up(awarded.get(qid, 0) / possible[qid] * 100)
            if possible.get(qid)
            else 0,
            blank_count=blanks.get(qid, 0),
            answered_count=answered.get(qid, 0),
            not_counted=qid not in possible,
        )
        for qid in seen
    ]
    stats.sort(key=lambda s: natural_question_key(s.question_id))
    return tuple(stats)


def summarise_exam(identity: ExamIdentity, papers: Sequence[ExamPaper]) -> ExamSummary:
    """Spread, question averages and ordered students for one exam."""
    shared = [p for p in papers if not p.unshared]
    hidden = [p for p in papers if p.unshared]
    pcts = [p.record.percentage for p in shared]
    counts = dict.fromkeys(GRADE_ORDER, 0)
    for paper in shared:
        if paper.record.grade in counts:
            counts[paper.record.grade] += 1
    ordered = sorted(shared, key=lambda p: (p.record.percentage, p.display_name)) + sorted(
        hidden, key=lambda p: p.display_name
    )
    return ExamSummary(
        identity=identity,
        paper_count=len(shared),
        unshared_count=len(hidden),
        average=round_half_up(sum(pcts) / len(pcts)) if pcts else None,
        highest=round_half_up(max(pcts)) if pcts else None,
        lowest=round_half_up(min(pcts)) if pcts else None,
        grade_counts=tuple(counts.items()),
        questions=_question_stats(shared),
        students=tuple(ordered),
        heatmap_ready=len(shared) >= HEATMAP_MIN_PAPERS,
    )


def _csv_safe(value: str) -> str:
    """Stop a spreadsheet from running a cell as a formula (CSV injection)."""
    return f"'{value}" if value.startswith(_FORMULA_PREFIXES) else value


def csv_rows(summary: ExamSummary) -> list[list[str]]:
    """Header plus one row per student, in question order; blanks are empty cells."""
    qids = [q.question_id for q in summary.questions]
    for paper in summary.students:
        for cell in paper.cells:
            if cell.question_id not in qids:
                qids.append(cell.question_id)
    qids.sort(key=natural_question_key)
    header = [
        "Student",
        *(f"Q{q}" for q in qids),
        "Total",
        "Out of",
        "Percentage",
        "Grade",
        "Shared with class",
    ]
    rows = [header]
    for paper in sorted(summary.students, key=lambda p: p.display_name.lower()):
        by_q = {c.question_id: c for c in paper.cells}
        marks = [
            "" if (c := by_q.get(q)) is None or c.awarded is None else str(c.awarded) for q in qids
        ]
        rows.append(
            [
                _csv_safe(paper.display_name),
                *marks,
                str(paper.record.awarded_marks),
                str(paper.record.maximum_marks),
                str(round_half_up(paper.record.percentage)),
                paper.record.grade,
                "no" if paper.unshared else "yes",
            ]
        )
    return rows
