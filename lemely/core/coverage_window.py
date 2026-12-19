"""The exam series Lemely marks: a per-subject window, and what a paper outside it is told.

A subject's window starts at its first session (2019 unless a subject says otherwise: the IGCSE
sciences, IGCSE Mathematics and Pearson Mathematics A start in 2016, O Level Chemistry in 2023,
see :data:`FIRST_YEAR_BY_SUBJECT`) and ends at the latest series whose mark scheme has been
published. Inside it, every paper must have its scheme, grade boundaries and paper data loaded:
a gap there is a data fault, never something to tell the student. Outside it, a paper is refused
at the point it is picked, with a sentence of its own, before anything is uploaded further, held
or charged.

Pure: no database, no clock of its own beyond :func:`today_utc`.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

Verdict = Literal["in_window", "too_old", "too_new"]

#: The first year every subject's window covers.
FIRST_YEAR: Final = 2019
#: Subjects whose window starts in another year (subject code to first year). The IGCSE
#: sciences (0610 Biology, 0620 Chemistry, 0625 Physics), IGCSE Mathematics (0580) and the
#: Pearson Edexcel mathematics subjects (4MA1 and its modular sibling 4WM) start in 2016 (owner,
#: 2026-12-12 ingestion run, T0.3a). A Pearson mathematics subject added later (International
#: Advanced Level, GCE AS/A Level) starts in 2016 too: ``tests/test_coverage_window.py`` fails
#: until it is named here. O Level Chemistry (5070) keeps its 2023 launch start (owner decision
#: 149); 0606 keeps the default.
FIRST_YEAR_BY_SUBJECT: Final[dict[str, int]] = {
    "0580": 2016,
    "0610": 2016,
    "0620": 2016,
    "0625": 2016,
    "4MA1": 2016,
    "4WM": 2016,
    "5070": 2023,
}

#: ``(years after the session's year, month)``: the first day a series' mark scheme is public,
#: always the first of the month. The one source for the coverage grid's "expected" dates.
PUBLISHED_AFTER: Final[Mapping[str, tuple[int, int]]] = {
    "january": (0, 4),
    "feb_mar": (0, 6),
    "may_june": (0, 9),
    "oct_nov": (1, 2),
}

#: Where a series sits in its year, for comparing two series of one year.
_ORDER: Final = {"january": 0, "feb_mar": 1, "may_june": 2, "oct_nov": 3}

#: Cambridge sits Feb/Mar, May/June and Oct/Nov; Pearson also sat a January series (4MA1 up to
#: January 2023, inside the window). Only a board listed here has January cells.
_BASE_MONTHS: Final = ("feb_mar", "may_june", "oct_nov")
JANUARY_BOARDS: Final = frozenset({"edexcel"})

#: Per board, the first series whose papers and schemes only that board's centres can read, so
#: the public cannot have them yet. From that series on, a paper counts as too new. A board
#: leaves this table when it opens those series. Pearson's June 2026 onward: owner decision 123.
NOT_PUBLIC_FROM: Final[dict[str, tuple[int, str]]] = {"edexcel": (2026, "may_june")}

#: ``(subject code, session code such as "s20", component)`` that no source we can read has. A
#: component is one paper's number and variant ("41"), or ``None`` for the whole session. The
#: coverage grid leaves an entry out instead of showing it missing, and a paper named by one is
#: told its mark scheme is not out yet. Owner decision 128.
NOT_PUBLISHED: Final[frozenset[tuple[str, str, str | None]]] = frozenset(
    {("0580", "s26", "41"), ("0625", "s20", "33")}
)
#: The entries of :data:`NOT_PUBLISHED` that will never be published: nothing to wait for, so no
#: sentence is told. The paper is kept out of the pickers instead (owner decision 131).
NEVER_PUBLISHED: Final[frozenset[tuple[str, str, str]]] = frozenset({("0625", "s20", "33")})
_SESSION_LETTER: Final = {"january": "j", "feb_mar": "m", "may_june": "s", "oct_nov": "w"}

#: Per board, the series whose grade boundaries were never published: June 2020, when Cambridge
#: cancelled the exams and published no thresholds. The grid does not expect them, so nothing an
#: admin can load stands between a subject and its switch-on; marking interpolates them at run
#: time (owner decision 147). Only grade boundaries are exempt: schemes and papers still count.
NO_THRESHOLDS: Final[dict[str, frozenset[tuple[str, int]]]] = {
    "caie": frozenset({("may_june", 2020)})
}

#: The display month an :class:`~lemely.core.schemas.ExamMetadata` carries, as a stored month.
#: Specimen papers are no series, so they have no entry and are never judged.
MONTH_OF_LABEL: Final = {
    "January": "january",
    "May/June": "may_june",
    "Oct/Nov": "oct_nov",
    "Feb/Mar": "feb_mar",
}

# -- Copy (owner-approved wording, 2026-12-08). ------------------------------------------------
#: What a paper before the subject's first session is told.
PAPER_TOO_OLD_TEMPLATE: Final = "We mark papers from {year} onwards. Try a more recent paper."
#: What a paper from a series whose mark scheme is not public yet is told.
PAPER_TOO_NEW_MESSAGE: Final = (
    "The mark scheme for this paper isn't out yet. Try again after it's published."
)


def today_utc() -> date:
    return datetime.now(UTC).date()


def months_for(board: str | None) -> tuple[str, ...]:
    """The series a board's subjects sit, in the order they fall in a year."""
    return ("january", *_BASE_MONTHS) if board in JANUARY_BOARDS else _BASE_MONTHS


def first_year(subject_code: str) -> int:
    """The first year of this subject's window."""
    return FIRST_YEAR_BY_SUBJECT.get(subject_code, FIRST_YEAR)


def too_old_message(year: int) -> str:
    return PAPER_TOO_OLD_TEMPLATE.format(year=year)


#: The sentences a default subject is told, for tests and callers that need a constant.
PAPER_TOO_OLD_MESSAGE: Final = too_old_message(FIRST_YEAR)
WINDOW_REFUSAL_MESSAGES: Final = frozenset({PAPER_TOO_OLD_MESSAGE, PAPER_TOO_NEW_MESSAGE})


def window_refusal_messages() -> frozenset[str]:
    """Every sentence a subject could be refused with, whatever its first year."""
    years = {FIRST_YEAR, *FIRST_YEAR_BY_SUBJECT.values()}
    return frozenset({PAPER_TOO_NEW_MESSAGE, *(too_old_message(year) for year in years)})


def published_on(month: str, year: int) -> date:
    """The first day this series' mark scheme is public."""
    years, first = PUBLISHED_AFTER[month]
    return date(year + years, first, 1)


def is_unpublished(subject_code: str, session: str, component: str | None = None) -> bool:
    """True for a session (no ``component``) or one paper of it that no source has."""
    return (subject_code, session, None) in NOT_PUBLISHED or (
        component is not None and (subject_code, session, component) in NOT_PUBLISHED
    )


def is_hidden(
    subject_code: str, month: str, year: int | None, paper_number: int, paper_variant: int
) -> bool:
    """True for a paper that will never be published: a picker leaves it out.

    ``month`` is a stored month. A paper of no series (a specimen, or no year) is never hidden.
    """
    letter = _SESSION_LETTER.get(month)
    if letter is None or year is None:
        return False
    return (subject_code, f"{letter}{year % 100:02d}", f"{paper_number}{paper_variant}") in (
        NEVER_PUBLISHED
    )


def has_no_thresholds(board: str | None, month: str, year: int) -> bool:
    """True for a series of this board whose grade boundaries were never published."""
    return board is not None and (month, year) in NO_THRESHOLDS.get(board, frozenset())


def _restricted(board: str | None, month: str, year: int) -> bool:
    start = None if board is None else NOT_PUBLIC_FROM.get(board)
    return start is not None and (year, _ORDER[month]) >= (start[0], _ORDER[start[1]])


def series_published(board: str | None, month: str, year: int, *, today: date) -> bool:
    """Whether the public can have this series' mark scheme on ``today``."""
    return not _restricted(board, month, year) and published_on(month, year) <= today


def classify(
    subject_code: str, board: str | None, month: str, year: int, *, today: date
) -> Verdict:
    """Where a series falls against the subject's window. ``month`` is a stored month."""
    if year < first_year(subject_code):
        return "too_old"
    if not series_published(board, month, year, today=today):
        return "too_new"
    return "in_window"


def refusal(
    subject_code: str,
    board: str | None,
    session_month: str,
    session_year: int | None,
    *,
    today: date | None = None,
    paper_number: int | None = None,
    paper_variant: int | None = None,
    own_scheme: bool = False,
) -> str | None:
    """The sentence a paper outside the window is told, or ``None`` when it may go ahead.

    ``session_month`` is the display month of an ``ExamMetadata``. A paper that names no year,
    or sits in no series (a specimen), is not judged: nothing says it is outside. Name the
    paper's number and variant to have :data:`NOT_PUBLISHED` judged too.

    ``own_scheme``: the caller brings their own mark scheme, so a paper from before the
    window's first year is marked against it (owner decision 147). Only "too old" is lifted:
    a series with no public scheme yet, or none ever, is still refused.
    """
    month = MONTH_OF_LABEL.get(session_month)
    if month is None or session_year is None:
        return None
    verdict = classify(
        subject_code, board, month, session_year, today=today if today is not None else today_utc()
    )
    if verdict == "too_old":
        return None if own_scheme else too_old_message(first_year(subject_code))
    if verdict == "too_new":
        return PAPER_TOO_NEW_MESSAGE
    named = paper_number is not None and paper_variant is not None
    component = f"{paper_number}{paper_variant}" if named else None
    label = f"{_SESSION_LETTER[month]}{session_year % 100:02d}"
    # A paper that will never be published has no "not out yet" to say: see NEVER_PUBLISHED.
    if (subject_code, label, component) in NEVER_PUBLISHED:
        return None
    return PAPER_TOO_NEW_MESSAGE if is_unpublished(subject_code, label, component) else None
