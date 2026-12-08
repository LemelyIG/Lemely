"""Pearson Edexcel International GCSE Mathematics A grade boundaries (L9d).

Pearson publishes, per session, a "notional component grade boundaries" PDF: for
each paper (``4MA1`` Paper 1F, 1FR, 1H, 1HR, 2F, ...) the raw mark at which each
grade 9 to 1 starts. Since 2025 it also prints raw boundaries per modular unit
(``4WM1F``, ``4WM1HR``, ...) in the modular document.

This module reads those tables from PDF words and turns them into grade-boundary
rows in the console's import format. Like its Cambridge sibling
(:mod:`lemely.reference_admin.sources.thresholds`) it is made of pure functions:
nothing here fetches, reads a database or writes a file.

Rules, none of them guesses:

* A document is read only if its own title names the session the caller says it
  is for; a document that does not is refused whole.
* A row is read only if the printed raw marks fall under the document's own
  grade columns, fit the tier (Foundation: grades 5 to 1; Higher: 9 to 3), never
  rise as the grade gets worse, and end in the ``U`` column's 0. One unreadable
  row refuses the whole document (nothing is drafted from a half-read table).
* Pearson's 9 to 1 grades map onto the existing Cambridge A* to G scale rounding
  up (owner decision 87): 9 and 8 are A*, 7 is A, 6 and 5 are B, 4 is C, 3 is D,
  2 is E and 1 is G. Where two Pearson grades share a letter, the letter's
  threshold is the lower mark, so the better grade is the one a student earns.
  Nothing maps to F, so no row has an F threshold.
* A modular unit with only a UMS line printed (no raw line) yields no row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from lemely.reference_admin.types import JsonDict

DATASET: Final = "grade_boundaries"
BOARD: Final = "edexcel"
LINEAR_SUBJECT: Final = "4MA1"
#: TODO(L9f): follow the catalogue's code for the modular units if it differs.
MODULAR_SUBJECT: Final = "4WM"

#: Pearson's own series names, as the index and each document title print them.
Series = Literal["january", "may_june", "oct_nov"]
SERIES_WORDS: Final[Mapping[str, Series]] = {
    "january": "january",
    "june": "may_june",
    "november": "oct_nov",
}

#: Held out of the import files until migration 0081 gives ``SessionMonth`` a
#: ``january``. Every January row is still read and listed, so the day 0081
#: lands this flag flips and nothing needs re-reading.
#:
#: TODO(0081): set True once all three of these know ``january``:
#: ``lemely.db.models.enums.SessionMonth``, ``Month`` in
#: ``lemely.reference_admin.datasets.boundaries``, and ``_SESSION_CODE_BY_MONTH`` /
#: ``_MONTH_ORDER`` in ``lemely.io.grade_boundaries`` (which raises KeyError on a
#: January row today).
JANUARY_IMPORTABLE: Final = False

#: ``paper_variant`` (an int column) encodes tier and R paper; the paper number
#: stays the real paper (1 or 2). The same two digits read as Cambridge's
#: ``p{paper}{variant}`` key: 1F is p11, 1H is p12, 1FR is p13, 1HR is p14.
#: TODO(L9a): replace with the convention L9a settles on, if it differs.
VARIANT_CODES: Final[Mapping[tuple[str, bool], int]] = {
    ("F", False): 1,
    ("H", False): 2,
    ("F", True): 3,
    ("H", True): 4,
}

#: Pearson 9 to 1 -> the existing A* to G scale, rounding up (decision 87).
GRADE_MAP: Final[Mapping[int, str]] = {
    9: "A*",
    8: "A*",
    7: "A",
    6: "B",
    5: "B",
    4: "C",
    3: "D",
    2: "E",
    1: "G",
}
#: The grades a tier's papers print; any other column holding a mark is a misread.
TIER_GRADES: Final[Mapping[str, frozenset[int]]] = {
    "F": frozenset({5, 4, 3, 2, 1}),
    "H": frozenset({9, 8, 7, 6, 5, 4, 3}),
}

_COLUMN_LABELS: Final = ("9", "8", "7", "6", "5", "4", "3", "2", "1", "U")
_LINE_TOLERANCE = 2.5
_COLUMN_TOLERANCE = 9.0
_ROW_CODE = re.compile(r"^(4MA1|4WM[12][FH])$")
_PAPER_LABEL = re.compile(r"^([12])([FH])(R?)$")
_INT = re.compile(r"^\d+$")


@dataclass(frozen=True)
class Word:
    """One word of a PDF page, as ``pdfplumber`` reports it."""

    page: int
    x0: float
    x1: float
    top: float
    text: str

    @property
    def centre(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass(frozen=True)
class RawBoundaries:
    """One paper's or unit's printed raw boundaries, grade 9 to 1."""

    subject_code: str
    paper_number: int
    tier: Literal["F", "H"]
    reserve: bool
    max_mark: int
    #: Pearson grade (1-9) -> minimum raw mark, for the grades the paper prints.
    grades: Mapping[int, int]

    @property
    def paper_variant(self) -> int:
        return VARIANT_CODES[(self.tier, self.reserve)]

    @property
    def label(self) -> str:
        """Pearson's printed paper label: ``1F``, ``2HR``."""
        return f"{self.paper_number}{self.tier}{'R' if self.reserve else ''}"


@dataclass(frozen=True)
class BoundaryDocument:
    """What one Pearson boundary PDF says about 4MA1 and the 4WM units."""

    rows: tuple[RawBoundaries, ...]
    #: Labels (``4WM1F 1F``) printed with a UMS line and no raw line.
    ums_only: tuple[str, ...]
    #: Why the document was refused; ``rows`` is empty whenever this is not.
    problems: tuple[str, ...]
    #: ``(month word, year)`` pairs the title area names, in page order.
    title_sessions: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class HeldBack:
    """A row read and checked, but kept out of the import files."""

    key: JsonDict
    reason: Literal["january_not_importable"]


@dataclass(frozen=True)
class SessionPlan:
    """One document's rows (import format), what was held back and why none."""

    series: Series
    year: int
    rows: tuple[JsonDict, ...]
    held_back: tuple[HeldBack, ...]
    ums_only: tuple[str, ...]
    problems: tuple[str, ...]


def map_to_caie(grades: Mapping[int, int]) -> dict[str, int]:
    """Pearson 9-1 raw boundaries as A*-G thresholds, rounding up.

    A letter's threshold is the lowest mark of the Pearson grades that map to
    it: a student with the mark of grade 8 earns an A*, one with grade 5's mark
    a B. Letters in best-first order; F never appears.
    """
    best: dict[str, int] = {}
    for grade, mark in grades.items():
        letter = GRADE_MAP[grade]
        best[letter] = min(mark, best.get(letter, mark))
    return {
        letter: best[letter] for letter in ("A*", "A", "B", "C", "D", "E", "G") if letter in best
    }


def _lines(words: Iterable[Word]) -> list[list[Word]]:
    """Words of each page grouped into lines, top to bottom, left to right."""
    pages: dict[int, list[Word]] = {}
    for word in words:
        pages.setdefault(word.page, []).append(word)
    lines: list[list[Word]] = []
    for page in sorted(pages):
        current: list[Word] = []
        anchor = 0.0
        for word in sorted(pages[page], key=lambda w: (w.top, w.x0)):
            if current and abs(word.top - anchor) > _LINE_TOLERANCE:
                lines.append(sorted(current, key=lambda w: w.x0))
                current = []
            if not current:
                anchor = word.top
            current.append(word)
        if current:
            lines.append(sorted(current, key=lambda w: w.x0))
    return lines


def _header_columns(line: Sequence[Word]) -> dict[str, float] | None:
    """The x-centre of each grade column, for a header line, else ``None``."""
    texts = [w.text for w in line]
    if "Max" not in texts or "Mark" not in texts:
        return None
    columns = {w.text: w.centre for w in line if w.text in _COLUMN_LABELS}
    return columns if len(columns) == len(_COLUMN_LABELS) else None


def _nearest(centre: float, columns: Mapping[str, float]) -> str | None:
    label, offset = min(((k, abs(centre - v)) for k, v in columns.items()), key=lambda kv: kv[1])
    return label if offset <= _COLUMN_TOLERANCE else None


@dataclass
class _Reader:
    problems: list[str] = field(default_factory=list)
    rows: list[RawBoundaries] = field(default_factory=list)
    ums_only: list[str] = field(default_factory=list)

    def read_row(
        self,
        line: Sequence[Word],
        next_line: Sequence[Word] | None,
        columns: Mapping[str, float],
    ) -> tuple[str, RawBoundaries | None] | None:
        """``(label, raw row)`` for a data line; ``None`` when the line is not one."""
        code = line[0].text
        if not _ROW_CODE.match(code):
            return None
        texts = [w.text for w in line]
        scale = next((t for t in texts if t in ("Raw", "UMS")), None)
        if scale is None:
            return None
        label_text = self._label_text(code, line, next_line)
        label = f"{code} {label_text or '?'}"
        match = _PAPER_LABEL.match(label_text or "")
        if match is None:
            self.problems.append(f"{label}: no readable paper label")
            return label, None
        after = line[texts.index(scale) + 1 :]
        if not after or not _INT.match(after[0].text):
            self.problems.append(f"{label}: no max mark")
            return label, None
        max_mark = int(after[0].text)
        placed: dict[str, int] = {}
        for word in after[1:]:
            column = _nearest(word.centre, columns) if _INT.match(word.text) else None
            if column is None or column in placed:
                self.problems.append(f"{label}: cell {word.text!r} sits under no single column")
                return label, None
            placed[column] = int(word.text)
        if scale == "UMS":
            return label, None
        return label, self._checked(code, match, label, max_mark, placed, texts)

    @staticmethod
    def _label_text(
        code: str, line: Sequence[Word], next_line: Sequence[Word] | None
    ) -> str | None:
        if code == LINEAR_SUBJECT:
            if next_line and len(next_line) >= 2 and next_line[0].text == "Paper":
                return next_line[1].text
            return None
        texts = [w.text for w in line]
        if "Unit" in texts and texts.index("Unit") + 1 < len(texts):
            return texts[texts.index("Unit") + 1].rstrip(":")
        return None

    def _checked(
        self,
        code: str,
        match: re.Match[str],
        label: str,
        max_mark: int,
        placed: Mapping[str, int],
        texts: Sequence[str],
    ) -> RawBoundaries | None:
        paper, reserve = int(match.group(1)), bool(match.group(3))
        tier: Literal["F", "H"] = "F" if match.group(2) == "F" else "H"
        named = {w for w in ("Foundation", "Higher") if any(w in t for t in texts)}
        if named != {"Foundation" if tier == "F" else "Higher"}:
            self.problems.append(f"{label}: the row names {sorted(named)}, its label is a {tier}")
            return None
        floor = placed.get("U")
        grades = {int(k): v for k, v in placed.items() if k != "U"}
        wanted = TIER_GRADES[tier]
        if floor != 0:
            self.problems.append(f"{label}: the U column is {floor}, not 0")
        elif set(grades) != wanted:
            self.problems.append(
                f"{label}: grades {sorted(grades)} printed, a {tier} paper prints {sorted(wanted)}"
            )
        elif max_mark < 1 or any(not 0 < v <= max_mark for v in grades.values()):
            self.problems.append(f"{label}: a boundary lies outside 1..{max_mark}")
        elif any(grades[g] <= grades[g - 1] for g in sorted(grades)[1:]):
            self.problems.append(f"{label}: boundaries do not rise with the grade")
        else:
            subject = LINEAR_SUBJECT if code == LINEAR_SUBJECT else MODULAR_SUBJECT
            if subject == MODULAR_SUBJECT and code != f"4WM{paper}{tier}":
                self.problems.append(f"{label}: unit {paper}{tier} filed under {code}")
                return None
            return RawBoundaries(
                subject, paper, tier, reserve, max_mark, dict(sorted(grades.items()))
            )
        return None


def _title_sessions(lines: Sequence[Sequence[Word]]) -> tuple[tuple[str, int], ...]:
    """``(month word, year)`` found in the document's first page of text."""
    found: list[tuple[str, int]] = []
    first_page = min((w.page for line in lines for w in line), default=0)
    for line in lines:
        if line[0].page != first_page:
            continue
        for a, b in pairwise(line):
            if a.text.lower() in SERIES_WORDS and re.fullmatch(r"20\d\d", b.text):
                found.append((a.text.lower(), int(b.text)))
    return tuple(found)


def parse_document(words: Iterable[Word]) -> BoundaryDocument:
    """Read every 4MA1 and 4WM unit row of one Pearson boundary PDF.

    ``words`` are the PDF's words with positions. A row is a line starting with a
    4MA1 or 4WM unit code and holding ``Raw`` or ``UMS``; its marks belong to the
    grade columns of the header line above it. Any row that cannot be placed
    with certainty refuses the document (see the module docstring).
    """
    lines = _lines(words)
    reader = _Reader()
    columns: dict[str, float] | None = None
    raw_labels: set[str] = set()
    ums_labels: list[str] = []
    seen: set[tuple[str, int, str, bool]] = set()
    for i, line in enumerate(lines):
        header = _header_columns(line)
        if header is not None:
            columns = header
            continue
        if not _ROW_CODE.match(line[0].text):
            continue
        if columns is None:
            reader.problems.append(f"{line[0].text}: a row before any grade header")
            continue
        found = reader.read_row(line, lines[i + 1] if i + 1 < len(lines) else None, columns)
        if found is None:
            continue
        label, row = found
        is_ums = "UMS" in [w.text for w in line]
        if is_ums:
            ums_labels.append(label)
        elif row is not None:
            identity = (row.subject_code, row.paper_number, row.tier, row.reserve)
            if identity in seen:
                reader.problems.append(f"{label}: printed twice")
            seen.add(identity)
            raw_labels.add(label)
            reader.rows.append(row)
    ums_only = tuple(label for label in dict.fromkeys(ums_labels) if label not in raw_labels)
    problems = tuple(reader.problems)
    return BoundaryDocument(
        rows=() if problems else tuple(reader.rows),
        ums_only=ums_only,
        problems=problems,
        title_sessions=_title_sessions(lines),
    )


def component_key(
    series: Series, year: int, subject_code: str, paper_number: int, paper_variant: int
) -> JsonDict:
    """The console's key of one Pearson component row (D7)."""
    return {
        "kind": "component",
        "board": BOARD,
        "subjectCode": subject_code,
        "sessionMonth": series,
        "sessionYear": year,
        "paperNumber": paper_number,
        "paperVariant": paper_variant,
    }


def plan_document(
    series: Series, year: int, source_url: str, document: BoundaryDocument
) -> SessionPlan:
    """One document's rows for the import file, or why there are none.

    The document must name ``series`` and ``year`` in its title, exactly. Rows
    are verified (every number is a number Pearson printed; the A*-G letters are
    the decision-87 mapping of them). January rows are held back while
    :data:`JANUARY_IMPORTABLE` is False.
    """
    problems = list(document.problems)
    title = {(SERIES_WORDS[month], y) for month, y in document.title_sessions}
    if (series, year) not in title:
        problems.append(f"the title does not name {series} {year}")
    if len(title) > 1:
        problems.append(f"the title names several sessions: {sorted(title)}")
    if problems:
        return SessionPlan(series, year, (), (), document.ums_only, tuple(problems))
    rows: list[JsonDict] = []
    held: list[HeldBack] = []
    for raw in document.rows:
        key = component_key(series, year, raw.subject_code, raw.paper_number, raw.paper_variant)
        payload: JsonDict = {
            **key,
            "maxMark": raw.max_mark,
            "thresholds": dict(map_to_caie(raw.grades)),
            "verified": True,
            "sourceUrl": source_url,
        }
        if series == "january" and not JANUARY_IMPORTABLE:
            held.append(HeldBack(key, "january_not_importable"))
        else:
            rows.append(payload)
    return SessionPlan(series, year, tuple(rows), tuple(held), document.ums_only, ())
