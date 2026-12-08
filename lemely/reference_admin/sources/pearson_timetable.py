"""When a parsed Pearson timetable may become exam-date rows (L9e, decision 76).

Pearson prints one timetable per series (all centres share the dates) as a week
view and a subject view, and a separate one for the R papers. Rows say Morning
or Afternoon, never a clock time; the clock time of each slot comes from
Pearson's start-times document, per country. The product's Pearson students sit
in Egypt, so the slot is read from the start-times row of Egypt.

Like :mod:`lemely.reference_admin.sources.timetable` for Cambridge, a document is
drafted from only if every rule holds; one miss rejects the whole document, with
the reasons, and nothing is drafted from it:

* its title states the series and year, and whether it is FINAL or PROVISIONAL,
  and whether it is the R-paper timetable;
* the week view and the subject view both list the paper, and give the same
  date, slot and printed duration;
* each printed weekday matches its date in the title's year;
* each date falls in its series' window (May/June: Apr-Jun, Nov: Oct-Nov);
* no paper has two dates, and every paper's code, title and tier agree.

Only the 4MA1 papers and the 4WM units of Mathematics A are read; the rest of the
document is skipped, not judged. Nothing here fetches, reads a database or
writes.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Final, Literal

from lemely.db.pearson_paper import PearsonPaperCode, parse_paper_label

if TYPE_CHECKING:
    from collections.abc import Sequence

    from lemely.reference_admin.types import JsonDict

BOARD: Final = "edexcel"
LINEAR_SUBJECT: Final = "4MA1"
#: The modular qualification's subject code (L9a's convention); its unit codes are 4WM1F...
MODULAR_SUBJECT: Final = "4XMA1"

#: Cambridge zone 3 holds Egypt, and the product's Pearson students sit in Egypt.
#: The other zone-3 countries (Saudi Arabia, Qatar, Kuwait, Bahrain) share Egypt's
#: clock times in May/June by Pearson's table but start an hour later in November,
#: so a November row would carry Egypt's time, not theirs.
EGYPT_ZONE: Final = "3"

Series = Literal["may_june", "oct_nov"]
Slot = Literal["Morning", "Afternoon"]
Status = Literal["FINAL", "PROVISIONAL"]

_WINDOWS: Final[dict[Series, tuple[int, int]]] = {"may_june": (4, 6), "oct_nov": (10, 11)}
_SERIES_BY_WORD: Final[dict[str, Series]] = {"summer": "may_june", "november": "oct_nov"}
_MONTHS: Final = {name: i for i, name in enumerate(calendar.month_name) if name}
_WEEKDAYS: Final = tuple(calendar.day_name)

_DAY = rf"(?P<weekday>{'|'.join(_WEEKDAYS)})\s+(?P<day>\d{{1,2}})\s+(?P<month>[A-Z][a-z]+)"
_TAIL = r"(?P<slot>Morning|Afternoon)\s+(?P<hours>\d+)h\s+(?P<minutes>\d\d)m"
_PAPER = r"(?P<code>4MA1|4WM[12][FH])\s+(?P<comp>\S+)\s+Mathematics A \((?P<kind>Linear|Modular)\)"
_WEEK_ROW = re.compile(rf"^{_DAY}\s+{_PAPER}\s+(?P<title>.+?)\s+{_TAIL}$")
_SUBJECT_ROW = re.compile(
    rf"^Mathematics A \((?P<kind>Linear|Modular)\)\s+(?P<code>4MA1|4WM[12][FH])\s+(?P<comp>\S+)"
    rf"\s+(?P<title>.+?)\s+{_DAY}\s+{_TAIL}$"
)
_TITLE = re.compile(
    r"(?:^|\s)(?:(?P<series>Summer|November)\s+(?P<year>20\d\d)\s+Examination Timetable"
    r"|Examination Timetable\s+(?P<series2>Summer|November)\s+(?P<year2>20\d\d))"
    r"\s*-\s*(?P<status>FINAL|PROVISIONAL)\s*$"
)
_PAPER_TITLE = re.compile(r"^(?:Paper|Unit) ([12][FH]R?) (Foundation|Higher) Tier$")
_EGYPT = re.compile(r"^Egypt\s+Africa((?:\s+\d+[:.]\d\d)+)$")
_CLOCK = re.compile(r"(\d+)[:.](\d\d)")
#: Pearson's timetable notes: UK centres start at 9:00am or 1:30pm.
_UK_MORNING: Final = 9 * 60


@dataclass(frozen=True)
class Problem:
    """Why a document, or one of its papers, was refused."""

    message: str
    paper: str | None = None


@dataclass(frozen=True)
class TimetablePaper:
    """One Mathematics A paper or unit, as the timetable prints it."""

    subject_code: str
    #: Paper 1 or 2 (a unit's number), Foundation or Higher, plain or regional R.
    code: PearsonPaperCode
    exam_date: date
    slot: Slot
    duration_minutes: int

    @property
    def paper_number(self) -> int:
        return self.code.paper

    @property
    def label(self) -> str:
        """Pearson's printed label: ``1F``, ``2HR``."""
        return self.code.label


@dataclass(frozen=True)
class ParsedTimetable:
    #: ``None`` only when the title could not be read, which is itself a problem.
    series: Series | None
    year: int | None
    status: Status | None
    r_paper: bool
    papers: tuple[TimetablePaper, ...]
    #: Empty when the document was read cleanly; ``papers`` is then empty too.
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class Slots:
    """Egypt's published clock times for the two slots, from Pearson's table."""

    morning: str
    afternoon: str
    offset_hours: int


@dataclass(frozen=True)
class TimetablePlan:
    """The exam-date rows one document yields, or why none, or why held back."""

    rows: tuple[JsonDict, ...]
    held_back: tuple[str, ...]
    problems: tuple[Problem, ...]


def session_window(series: Series, year: int) -> tuple[date, date]:
    first, last = _WINDOWS[series]
    return date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1])


def is_past(series: Series, year: int, today: date) -> bool:
    """Whether the series' whole window is before ``today``."""
    return session_window(series, year)[1] < today


def parse_egypt_slots(lines: Sequence[str]) -> Slots | None:
    """Egypt's slot times from the start-times document, ``None`` if not exact.

    The row reads ``Egypt Africa <offset> <AM UK> <AM local> <PM UK> <PM local>``,
    with a release time after it in May/June. The November document prints the UK
    morning time as a separate cell, so a row of four times is read with the UK
    morning at 9:00, as Pearson's timetable notes state. Either way the row counts
    only if each local time is the UK time plus the printed offset.
    """
    found: set[Slots] = set()
    for line in lines:
        match = _EGYPT.match(" ".join(line.split()))
        if match is None:
            continue
        times = [int(h) * 60 + int(m) for h, m in _CLOCK.findall(match.group(1))]
        if len(times) == 4:
            times.insert(1, _UK_MORNING)
        if len(times) not in (5, 6):
            return None
        offset, uk_am, local_am, uk_pm, local_pm = times[:5]
        if offset % 60 or local_am != uk_am + offset or local_pm != uk_pm + offset:
            return None
        found.add(Slots(_clock(local_am), _clock(local_pm), offset // 60))
    return found.pop() if len(found) == 1 else None


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _print_date(match: re.Match[str], year: int) -> date | str:
    month = _MONTHS.get(match.group("month"))
    if month is None:
        return f"unknown month {match.group('month')!r}"
    try:
        value = date(year, month, int(match.group("day")))
    except ValueError:
        return f"no such date {match.group('day')} {match.group('month')} {year}"
    if _WEEKDAYS[value.weekday()] != match.group("weekday"):
        return (
            f"{match.group('weekday')} {match.group('day')} {match.group('month')} "
            f"is a {_WEEKDAYS[value.weekday()]} in {year}"
        )
    return value


def parse_timetable(lines: Sequence[str]) -> ParsedTimetable:
    """Read the Mathematics A papers of one Pearson timetable's text lines."""
    clean = [" ".join(line.split()) for line in lines]
    titles = {m.groups() for line in clean if (m := _TITLE.search(line))}
    r_paper = any("(R Paper)" in line for line in clean)
    problems: list[Problem] = []
    if len(titles) != 1:
        reason = f"the title is not unambiguous: {sorted(map(str, titles))}"
        return ParsedTimetable(None, None, None, r_paper, (), (Problem(reason),))
    series_w, year_s, series2, year2, status = next(iter(titles))
    series = _SERIES_BY_WORD[(series_w or series2).lower()]
    year = int(year_s or year2)
    window = session_window(series, year)

    week: dict[tuple[str, str], tuple[re.Match[str], date | str]] = {}
    subject: dict[tuple[str, str], tuple[re.Match[str], date | str]] = {}
    for line in clean:
        for pattern, store in ((_WEEK_ROW, week), (_SUBJECT_ROW, subject)):
            match = pattern.match(line)
            if match is None:
                continue
            key = (match.group("code"), match.group("comp"))
            label = f"{key[0]} {key[1]}"
            if key in store:
                problems.append(Problem("printed twice in one view", label))
                continue
            store[key] = (match, _print_date(match, year))

    papers: list[TimetablePaper] = []
    for key in sorted(week.keys() | subject.keys()):
        label = f"{key[0]} {key[1]}"
        if key not in week or key not in subject:
            problems.append(Problem("in only one of the week and subject views", label))
            continue
        (w, w_date), (s, s_date) = week[key], subject[key]
        for found in (w_date, s_date):
            if isinstance(found, str):
                problems.append(Problem(found, label))
        if isinstance(w_date, str) or isinstance(s_date, str):
            continue
        duration = int(w.group("hours")) * 60 + int(w.group("minutes"))
        agree = (
            w_date == s_date
            and w.group("slot") == s.group("slot")
            and duration == int(s.group("hours")) * 60 + int(s.group("minutes"))
        )
        if not agree:
            problems.append(Problem("the week and subject views disagree", label))
            continue
        if not window[0] <= w_date <= window[1]:
            problems.append(Problem(f"{w_date.isoformat()} is outside the series window", label))
            continue
        paper = _paper(key, w, r_paper, w_date, duration, problems)
        if paper is not None:
            papers.append(paper)

    if not papers and not problems:
        problems.append(Problem("no Mathematics A paper found"))
    return ParsedTimetable(
        series,
        year,
        "FINAL" if status == "FINAL" else "PROVISIONAL",
        r_paper,
        () if problems else tuple(papers),
        tuple(problems),
    )


def _paper(
    key: tuple[str, str],
    row: re.Match[str],
    r_paper: bool,
    exam_date: date,
    duration: int,
    problems: list[Problem],
) -> TimetablePaper | None:
    code, comp = key
    label = f"{code} {comp}"
    title = _PAPER_TITLE.match(row.group("title"))
    if title is None:
        problems.append(Problem(f"unreadable title {row.group('title')!r}", label))
        return None
    paper = parse_paper_label(title.group(1))
    tier_word = "Foundation" if paper.tier == "F" else "Higher"
    if title.group(2) != tier_word or paper.regional != r_paper:
        problems.append(Problem("title, tier and R-paper flag disagree", label))
        return None
    if code == LINEAR_SUBJECT:
        ok = comp == paper.label and row.group("kind") == "Linear"
        subject = LINEAR_SUBJECT
    else:
        ok = (
            comp == ("01R" if paper.regional else "01")
            and code == f"4WM{paper.paper}{paper.tier}"
            and row.group("kind") == "Modular"
        )
        subject = MODULAR_SUBJECT
    if not ok:
        problems.append(Problem(f"code {code} {comp} does not match {paper.label}", label))
        return None
    return TimetablePaper(
        subject,
        paper,
        exam_date,
        "Morning" if row.group("slot") == "Morning" else "Afternoon",
        duration,
    )


def plan_timetable(
    parsed: ParsedTimetable, slots: Slots, source_url: str, today: date
) -> TimetablePlan:
    """The exam-date rows (console import format) for Egypt, or why not.

    Only a FINAL, main-paper timetable whose window has not passed is drafted:
    a provisional one may still move, a past one has nothing to count down to,
    and the R papers are for specific countries, none of them Egypt.
    """
    if parsed.problems or parsed.series is None or parsed.year is None:
        return TimetablePlan((), (), parsed.problems)
    if parsed.status != "FINAL":
        return TimetablePlan((), (f"{parsed.series} {parsed.year}: provisional",), ())
    if parsed.r_paper:
        return TimetablePlan(
            (), (f"{parsed.series} {parsed.year}: R papers, not sat in Egypt",), ()
        )
    if is_past(parsed.series, parsed.year, today):
        return TimetablePlan((), (f"{parsed.series} {parsed.year}: already sat",), ())
    rows: list[JsonDict] = [
        {
            "subjectCode": paper.subject_code,
            "sessionMonth": parsed.series,
            "sessionYear": parsed.year,
            "paperNumber": paper.paper_number,
            "paperVariant": paper.label,
            "zone": EGYPT_ZONE,
            "examDate": paper.exam_date.isoformat(),
            "startsAtLocal": slots.morning if paper.slot == "Morning" else slots.afternoon,
            "durationMinutes": paper.duration_minutes,
            "source": source_url,
        }
        for paper in parsed.papers
    ]
    rows.sort(key=lambda r: (str(r["subjectCode"]), str(r["examDate"]), str(r["paperVariant"])))
    return TimetablePlan(tuple(rows), (), ())
