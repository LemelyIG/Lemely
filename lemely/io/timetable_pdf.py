"""Cambridge International's final exam timetables: index links and page text.

:func:`find_timetables` reads the exam-timetables index page;
:func:`parse_timetable` reads a timetable's page text into rows and the
problems met on the way. It records what the document says and never fills a
gap: whether a document is good enough to draft from is decided by
:mod:`lemely.reference_admin.sources.timetable`.

A PDF from the internet is untrusted, so it is opened only in
:data:`~lemely.runtime.sandbox.EXTRACTION_WORKER`, through
:data:`EXTRACT_AND_PARSE_TARGET`.

The final timetable prints the series and administrative zone on its cover.
Its weekly view puts the year in the page's week range, the weekday and date
above each daily table, and AM/PM on each component row. Its syllabus view
prints the full date and AM/PM on each component row. Text extraction can
place two columns on the same line. Test date windows are a separate section.

The older code-first text layout is also supported. A clock start time is
never read from either layout.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Literal
from urllib.parse import urljoin, urlsplit

import pdfplumber

from lemely.db.models.enums import SessionMonth

if TYPE_CHECKING:
    from collections.abc import Iterator

INDEX_URL = (
    "https://www.cambridgeinternational.org/exam-administration/cambridge-exams-officers-guide/"
    "phase-1-preparation/timetabling-exams/exam-timetables/"
)
EXTRACT_AND_PARSE_TARGET = "lemely.io.timetable_pdf.extract_and_parse"

_INDEX_HOSTS = frozenset({"www.cambridgeinternational.org", "cambridgeinternational.org"})
_LINK_PATH = re.compile(
    r"^/Images/\d+-(march|june|november)-(\d{4})-zone-([1-6])(-uk)?-timetable\.pdf$"
)
_SESSION_OF = {
    "march": SessionMonth.feb_mar,
    "june": SessionMonth.may_june,
    "november": SessionMonth.oct_nov,
}

_TITLE = re.compile(
    r"^(?P<month>March|June|November) (?P<year>\d{4}) Exam Timetable - "
    r"Zone (?P<zone>[1-6])(?P<uk> \(UK\))?$"
)
_BY_SYLLABUS = "Timetable by syllabus"
_WEEKLY = "Timetable by week"
_COMPONENT = re.compile(r"^(?P<code>\d{4})/(?P<comp>\d{2})\s")
_DURATION = r"(?P<dur>\d{1,2}h(?: \d{1,2}m)?|\d{1,3}m)"
_SYLLABUS_ROW = re.compile(
    r"^(?P<code>\d{4})/(?P<comp>\d{2}) (?P<title>.+?) (?:" + _DURATION + r" )?"
    r"(?P<wd>Mon|Tue|Wed|Thu|Fri|Sat|Sun) (?P<day>\d{1,2}) "
    r"(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?P<session>AM|PM)$"
)
_WEEK_DAY = re.compile(
    r"^(?P<wd>Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (?P<day>\d{1,2}) "
    r"(?P<mon>January|February|March|April|May|June|July|August|September|October|November|"
    r"December) (?P<year>\d{4})$"
)
_WEEK_ROW = re.compile(r"^(?P<code>\d{4})/(?P<comp>\d{2}) (?P<title>.+?)(?: " + _DURATION + r")?$")
_MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
_WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

_OFFICIAL_TITLE_PREFIX = "Cambridge Final Exam Timetable "
_OFFICIAL_TITLE = re.compile(
    _OFFICIAL_TITLE_PREFIX + r"(?P<month>March|June|November) (?P<year>[0-9]{4})"
)
_OFFICIAL_ZONE = re.compile(r"Administrative zone (?P<zone>3 \(UK\)|[1-6])")
_OFFICIAL_WEEKLY = "Timetable in weekly view"
_OFFICIAL_SYLLABUS = "Syllabus view (A\u2013Z)"
_OFFICIAL_WINDOWS = "Test date windows"
_WEEKLY_COLUMNS = "Syllabus/Component Code Duration Session"
_SYLLABUS_COLUMNS = "Syllabus/Component Code Duration Date Session"
_FULL_MONTH = "|".join(_MONTHS)
_DAY_FIELDS = rf"(?P<wd>{'|'.join(_WEEKDAYS)}) (?P<day>[0-9]{{1,2}}) (?P<mon>{_FULL_MONTH})"
_OFFICIAL_DAY = re.compile(_DAY_FIELDS)
_OFFICIAL_WEEK = re.compile(
    rf"(?P<first>[0-9]{{1,2}})(?: (?P<first_mon>{_FULL_MONTH}))?\u2013"
    rf"(?P<last>[0-9]{{1,2}}) (?P<last_mon>{_FULL_MONTH}) (?P<year>[0-9]{{4}})"
)
# Start at the printed code. Subject names may wrap across lines or contain
# text from the adjacent column. Every component on a line has its own suffix.
_OFFICIAL_CODE = re.compile(r"\b(?P<code>[0-9]{4})/")
_OFFICIAL_SPLIT_CODE = re.compile(r"\b(?P<code>[0-9]{4})\s+/\s*[0-9]{2}\b")
_OFFICIAL_WEEK_ROW = re.compile(
    r"(?P<code>[0-9]{4})/(?P<comp>[0-9]{2})(?: " + _DURATION + r")? (?P<session>AM|PM)(?= |$)"
)
_OFFICIAL_SYLLABUS_ROW = re.compile(
    r"(?P<code>[0-9]{4})/(?P<comp>[0-9]{2})(?: "
    + _DURATION
    + r")? "
    + _DAY_FIELDS
    + r" (?P<year>[0-9]{4}) (?P<session>AM|PM)(?= |$)"
)

Session = Literal["AM", "PM"]


@dataclass(frozen=True)
class TimetableLink:
    url: str
    session_month: SessionMonth
    session_year: int
    zone: str


@dataclass(frozen=True)
class PageText:
    number: int
    text: str


@dataclass(frozen=True)
class TimetableTitle:
    session_month: SessionMonth
    session_year: int
    zone: str


@dataclass(frozen=True)
class TimetableRow:
    subject_code: str
    paper_number: int
    paper_variant: str
    exam_date: date
    session: Session
    duration_minutes: int | None


@dataclass(frozen=True)
class Problem:
    """Why a document cannot be drafted from.

    ``subject_code`` is set when the problem belongs to one syllabus's rows,
    ``None`` when it belongs to the document.
    """

    code: str
    detail: str
    subject_code: str | None = None


@dataclass(frozen=True)
class ParsedTimetable:
    title: TimetableTitle | None
    rows: tuple[TimetableRow, ...]
    problems: tuple[Problem, ...]


# --- index page ---------------------------------------------------------------


class _Anchors(HTMLParser):
    """Visible ``<a href>`` values; comments and ``<template>`` are skipped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []
        self._template_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "template":
            self._template_depth += 1
            return
        if tag != "a" or self._template_depth:
            return
        values = dict(attrs)
        style = (values.get("style") or "").replace(" ", "").lower()
        if (
            "hidden" in values
            or (values.get("aria-hidden") or "").lower() == "true"
            or "display:none" in style
            or "visibility:hidden" in style
        ):
            return
        href = values.get("href")
        if href:
            self.hrefs.append(href.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "template" and self._template_depth:
            self._template_depth -= 1


def find_timetables(html: bytes) -> list[TimetableLink]:
    """The zone timetables the index page links to, in page order, each once.

    Only ``https`` links on Cambridge's own host whose path is exactly a zone
    timetable's are kept; any other link (other hosts, checkpoint or PLS
    timetables, query strings, hidden links) is ignored. An empty list means
    the page no longer looks as expected.
    """
    parser = _Anchors()
    parser.feed(html.decode("utf-8", errors="replace"))
    parser.close()
    found: list[TimetableLink] = []
    for href in parser.hrefs:
        parts = urlsplit(urljoin(INDEX_URL, href))
        if (
            parts.scheme != "https"
            or parts.netloc not in _INDEX_HOSTS
            or parts.query
            or parts.fragment
        ):
            continue
        match = _LINK_PATH.match(parts.path)
        if match is None:
            continue
        month, year, zone, uk = match.groups()
        if uk and zone != "3":
            continue
        link = TimetableLink(
            url=f"https://{parts.netloc}{parts.path}",
            session_month=_SESSION_OF[month],
            session_year=int(year),
            zone="uk" if uk else zone,
        )
        if link not in found:
            found.append(link)
    return found


# --- page text ----------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    row: TimetableRow
    printed_weekday: str


def _minutes(text: str | None) -> int | None:
    if text is None:
        return None
    match = re.fullmatch(r"(?:(\d+)h)? ?(?:(\d+)m)?", text)
    if match is None:
        return None
    hours, minutes = match.groups()
    return int(hours or 0) * 60 + int(minutes or 0)


def _date(year: int, month_name: str, day: str) -> date | None:
    month = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(month_name))
    try:
        return date(year, month, int(day))
    except ValueError:
        return None


def _title(pages: list[PageText], problems: list[Problem]) -> TimetableTitle | None:
    titles: set[TimetableTitle] = set()
    for page in pages:
        first = next((line.strip() for line in page.text.splitlines() if line.strip()), "")
        match = _TITLE.match(first)
        if match is None:
            continue
        titles.add(
            TimetableTitle(
                session_month=_SESSION_OF[match["month"].lower()],
                session_year=int(match["year"]),
                zone="uk" if match["uk"] else match["zone"],
            )
        )
    if not titles:
        problems.append(Problem("title_missing", "no page starts with a timetable title"))
        return None
    if len(titles) > 1:
        problems.append(Problem("title_conflict", f"pages carry {len(titles)} different titles"))
        return None
    return titles.pop()


def parse_timetable(pages: list[PageText]) -> ParsedTimetable:
    """Rows both sections agree on, and every problem met.

    Each component must have the same date and AM/PM in both views, with
    printed weekdays matching its date. The official layout requires matching
    positive durations or omission in both views. The legacy layout can use
    a duration printed in just one view.
    """
    if any(_OFFICIAL_TITLE_PREFIX in page.text for page in pages):
        return _parse_official(pages)
    return _parse_code_first(pages)


_Entries = dict[tuple[str, str], set[_Entry]]


def _parse_code_first(pages: list[PageText]) -> ParsedTimetable:
    problems: list[Problem] = []
    title = _title(pages, problems)
    if title is None:
        return ParsedTimetable(None, (), tuple(problems))
    year = title.session_year

    by_syllabus: _Entries = {}
    weekly: _Entries = {}
    seen_sections: set[str] = set()
    section: str | None = None
    day: date | None = None
    day_weekday = ""
    session: Session | None = None

    def unreadable(code: str, line: str) -> None:
        problems.append(Problem("unreadable_row", line, code))

    for page in pages:
        lines = [line.strip() for line in page.text.splitlines() if line.strip()]
        if lines and _TITLE.match(lines[0]):
            lines = lines[1:]
        for line in lines:
            if line in {_BY_SYLLABUS, _WEEKLY}:
                section = line
                seen_sections.add(line)
                day, session = None, None
                continue
            if section == _WEEKLY:
                if match := _WEEK_DAY.match(line):
                    day = _date(int(match["year"]), match["mon"], match["day"])
                    day_weekday = match["wd"]
                    session = None
                    if day is None:
                        problems.append(Problem("bad_date", line))
                    continue
                if line in {"AM", "PM"}:
                    session = "AM" if line == "AM" else "PM"
                    continue
            component = _COMPONENT.match(line)
            if component is None or section is None:
                continue
            code = component["code"]
            if section == _BY_SYLLABUS:
                match = _SYLLABUS_ROW.match(line)
                if match is None:
                    unreadable(code, line)
                    continue
                exam_date = _date(year, match["mon"], match["day"])
                if exam_date is None:
                    problems.append(Problem("bad_date", line, code))
                    continue
                entry = _Entry(_row(match, exam_date, match["session"]), match["wd"])
                by_syllabus.setdefault((code, match["comp"]), set()).add(entry)
            else:
                match = _WEEK_ROW.match(line)
                if match is None or day is None or session is None:
                    unreadable(code, line)
                    continue
                entry = _Entry(_row(match, day, session), day_weekday)
                weekly.setdefault((code, match["comp"]), set()).add(entry)

    for name in (_BY_SYLLABUS, _WEEKLY):
        if name not in seen_sections:
            problems.append(Problem("section_missing", f"no {name!r} section"))
    if len(seen_sections) < 2:
        return ParsedTimetable(title, (), tuple(problems))

    return ParsedTimetable(title, _agreed_rows(by_syllabus, weekly, problems), tuple(problems))


def _agreed_rows(
    by_syllabus: _Entries,
    weekly: _Entries,
    problems: list[Problem],
    *,
    strict_duration: bool = False,
) -> tuple[TimetableRow, ...]:
    rows: list[TimetableRow] = []
    for key in sorted(by_syllabus.keys() | weekly.keys()):
        code, comp = key
        label = f"{code}/{comp}"
        a, b = by_syllabus.get(key, set()), weekly.get(key, set())
        if len(a) > 1 or len(b) > 1:
            problems.append(Problem("duplicate_component", f"{label} is listed twice", code))
            continue
        if not a or not b:
            where = "weekly" if not b else "by-syllabus"
            problems.append(Problem("sections_disagree", f"{label} is missing from {where}", code))
            continue
        (left,), (right,) = a, b
        bad_weekday = [
            e
            for e in (left, right)
            if not _WEEKDAYS[e.row.exam_date.weekday()].startswith(e.printed_weekday)
        ]
        if bad_weekday:
            wrong = bad_weekday[0]
            problems.append(
                Problem(
                    "weekday_mismatch",
                    f"{label}: {wrong.printed_weekday} is not {wrong.row.exam_date}",
                    code,
                )
            )
            continue
        lrow, rrow = left.row, right.row
        durations = {lrow.duration_minutes, rrow.duration_minutes}
        if strict_duration and 0 in durations:
            problems.append(Problem("bad_duration", f"{label}: printed duration is zero", code))
            continue
        if not strict_duration:
            durations.discard(None)
        if (lrow.exam_date, lrow.session) != (rrow.exam_date, rrow.session) or len(durations) > 1:
            problems.append(Problem("sections_disagree", f"{label}: {lrow} vs {rrow}", code))
            continue
        rows.append(
            TimetableRow(
                code,
                lrow.paper_number,
                comp,
                lrow.exam_date,
                lrow.session,
                next(iter(durations), None),
            )
        )
    return tuple(rows)


def _parse_official(pages: list[PageText]) -> ParsedTimetable:
    cover = _page_lines(pages[0])
    headers = [line for line in cover if line.startswith(_OFFICIAL_TITLE_PREFIX)]
    zones = [line for line in cover if line.startswith("Administrative zone ")]
    if len(headers) > 1 or len(zones) > 1:
        return ParsedTimetable(
            None, (), (Problem("title_conflict", "multiple identities on cover"),)
        )
    header = headers[0] if headers else ""
    series = _OFFICIAL_TITLE.fullmatch(header)
    zone = _OFFICIAL_ZONE.fullmatch(zones[0]) if zones else None
    if series is None or zone is None:
        return ParsedTimetable(
            None, (), (Problem("title_missing", "cover must print the series, year and zone"),)
        )
    title = TimetableTitle(
        _SESSION_OF[series["month"].lower()],
        int(series["year"]),
        "uk" if zone["zone"] == "3 (UK)" else zone["zone"],
    )
    problems: list[Problem] = []
    by_syllabus: _Entries = {}
    weekly: _Entries = {}
    seen_weekly = seen_syllabus = False
    for page in pages[1:]:
        lines = _page_lines(page)
        starts_weekly = bool(lines and lines[0] == _OFFICIAL_WEEKLY)
        if starts_weekly:
            lines = lines[1:]
        if not lines or lines[0] != header:
            problems.append(Problem("title_conflict", f"page {page.number}: expected {header!r}"))
            continue
        body = lines[1:]
        heading = body[0] if body else ""
        if heading == _OFFICIAL_WINDOWS and not (seen_weekly or seen_syllabus or starts_weekly):
            continue
        if heading == _OFFICIAL_SYLLABUS and seen_weekly and not starts_weekly:
            seen_syllabus = True
            _read_official_syllabus(body, page.number, by_syllabus, problems)
        elif not seen_syllabus and (starts_weekly or seen_weekly):
            seen_weekly = True
            _read_official_week(body, page.number, title.session_year, weekly, problems)
        else:
            problems.append(Problem("unreadable_section", f"page {page.number}: {heading!r}"))
            continue
        # Detect codes split by whitespace across columns or lines without joining row fields.
        for split_code in _OFFICIAL_SPLIT_CODE.finditer("\n".join(body)):
            problems.append(Problem("unreadable_row", split_code[0], split_code["code"]))
    for seen, name in ((seen_weekly, _OFFICIAL_WEEKLY), (seen_syllabus, _OFFICIAL_SYLLABUS)):
        if not seen:
            problems.append(Problem("section_missing", f"no {name!r} section"))
    rows = (
        _agreed_rows(by_syllabus, weekly, problems, strict_duration=True)
        if seen_weekly and seen_syllabus
        else ()
    )
    return ParsedTimetable(title, rows, tuple(problems))


def _page_lines(page: PageText) -> list[str]:
    return [line.strip() for line in page.text.splitlines() if line.strip()]


def _has_columns(line: str, columns: str) -> bool:
    return line in (columns, f"{columns} {columns}")


def _read_official_week(
    lines: list[str], page: int, year: int, entries: _Entries, problems: list[Problem]
) -> None:
    week = _OFFICIAL_WEEK.fullmatch(lines[0]) if lines else None
    if week is None or int(week["year"]) != year:
        problems.append(Problem("bad_date", f"page {page}: missing or conflicting week range"))
        return
    first = _date(year, week["first_mon"] or week["last_mon"], week["first"])
    last = _date(year, week["last_mon"], week["last"])
    if first is None or last is None or not 0 <= (last - first).days < 7:
        problems.append(Problem("bad_date", f"page {page}: {week[0]}"))
        return
    day: date | None = None
    weekday = ""
    for index, line in enumerate(lines[1:], 1):
        if _OFFICIAL_DAY.fullmatch(line):
            day = None
        elif _has_columns(line, _WEEKLY_COLUMNS):
            heading = _OFFICIAL_DAY.fullmatch(lines[index - 1])
            day = _date(year, heading["mon"], heading["day"]) if heading else None
            if heading is not None and day is not None and first <= day <= last:
                weekday = heading["wd"]
            else:
                problems.append(
                    Problem("bad_date", f"page {page}: invalid day {lines[index - 1]!r}")
                )
                day = None
        else:
            for match in _official_row_matches(line, _OFFICIAL_WEEK_ROW, problems):
                if day is None:
                    problems.append(Problem("unreadable_row", line, match["code"]))
                    continue
                entry = _Entry(_row(match, day, match["session"]), weekday)
                entries.setdefault((match["code"], match["comp"]), set()).add(entry)


def _read_official_syllabus(
    lines: list[str], page: int, entries: _Entries, problems: list[Problem]
) -> None:
    if len(lines) < 3 or not _has_columns(lines[2], _SYLLABUS_COLUMNS):
        problems.append(Problem("unreadable_section", f"page {page}: missing syllabus columns"))
        return
    for line in lines[3:]:
        for match in _official_row_matches(line, _OFFICIAL_SYLLABUS_ROW, problems):
            exam_date = _date(int(match["year"]), match["mon"], match["day"])
            if exam_date is None:
                problems.append(Problem("bad_date", line, match["code"]))
                continue
            entry = _Entry(_row(match, exam_date, match["session"]), match["wd"])
            entries.setdefault((match["code"], match["comp"]), set()).add(entry)


def _official_row_matches(
    line: str, pattern: re.Pattern[str], problems: list[Problem]
) -> Iterator[re.Match[str]]:
    for code in _OFFICIAL_CODE.finditer(line):
        match = pattern.match(line, code.start())
        if match is None:
            problems.append(Problem("unreadable_row", line, code["code"]))
        else:
            yield match


def _row(match: re.Match[str], exam_date: date, session: str) -> TimetableRow:
    comp = match["comp"]
    return TimetableRow(
        subject_code=match["code"],
        paper_number=int(comp[0]),
        paper_variant=comp,
        exam_date=exam_date,
        session="AM" if session == "AM" else "PM",
        duration_minutes=_minutes(match["dur"]),
    )


def extract_and_parse(pdf: bytes) -> ParsedTimetable:
    """The sandbox target: ``pdf``'s page text, parsed. Run only in the worker."""
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        pages = [
            PageText(number=i, text=page.extract_text() or "")
            for i, page in enumerate(document.pages, 1)
        ]
    return parse_timetable(pages)
