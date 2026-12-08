"""When a parsed Cambridge timetable may become exam-date drafts (A15).

A document is drafted from only if every rule holds; one miss rejects the whole
document, with the reasons, and nothing is drafted from it:

* its title states the session, year and zone its link does;
* the by-syllabus and weekly sections were both found, and for every supported
  component they give the same date, AM/PM and printed duration;
* each printed weekday matches its date;
* each date falls in its session's window (Feb-Mar, Apr-Jun or Oct-Nov of the
  session's year);
* each supported component is a paper the syllabus catalogue knows;
* no component appears with two dates.

"Supported" means a syllabus in ``known_papers``; the rest of the document is
read but not judged. Durations are kept only where printed; start times are
never set, since the document prints AM or PM only.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from lemely.db.models.enums import SessionMonth
from lemely.io.timetable_pdf import Problem
from lemely.reference_admin.automations.types import Candidate
from lemely.reference_admin.types import Change

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from lemely.io.timetable_pdf import ParsedTimetable, TimetableLink, TimetableRow
    from lemely.reference_admin.types import DatasetId, JsonDict

DATASET: DatasetId = "exam_dates"

_WINDOWS: dict[SessionMonth, tuple[int, int]] = {
    SessionMonth.january: (1, 1),  # Pearson only (migration 0081); Cambridge sits none
    SessionMonth.feb_mar: (2, 3),
    SessionMonth.may_june: (4, 6),
    SessionMonth.oct_nov: (10, 11),
}


@dataclass(frozen=True)
class TimetableVerdict:
    """``candidates`` is empty whenever ``reasons`` is not."""

    candidates: tuple[Candidate, ...]
    reasons: tuple[Problem, ...]


def session_window(month: SessionMonth, year: int) -> tuple[date, date]:
    first, last = _WINDOWS[month]
    return date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1])


def is_past(link: TimetableLink, today: date) -> bool:
    """Whether the link's whole session window is before ``today``."""
    return session_window(link.session_month, link.session_year)[1] < today


def accept_timetable(
    link: TimetableLink,
    parsed: ParsedTimetable,
    known_papers: Mapping[str, frozenset[int]],
) -> TimetableVerdict:
    """The drafts ``parsed`` yields under the module's rules, or why none."""
    reasons = [
        p for p in parsed.problems if p.subject_code is None or p.subject_code in known_papers
    ]
    title = parsed.title
    if title is not None and (title.session_month, title.session_year, title.zone) != (
        link.session_month,
        link.session_year,
        link.zone,
    ):
        reasons.append(
            Problem(
                "title_mismatch",
                f"title says {title.session_month.value} {title.session_year} zone {title.zone}; "
                f"link says {link.session_month.value} {link.session_year} zone {link.zone}",
            )
        )
    start, end = session_window(link.session_month, link.session_year)
    rows = [row for row in parsed.rows if row.subject_code in known_papers]
    for row in rows:
        label = f"{row.subject_code}/{row.paper_variant}"
        if not start <= row.exam_date <= end:
            reasons.append(
                Problem("outside_session_window", f"{label} on {row.exam_date}", row.subject_code)
            )
        if row.paper_number not in known_papers[row.subject_code]:
            reasons.append(
                Problem(
                    "unknown_variant", f"{label}: no paper {row.paper_number}", row.subject_code
                )
            )
    if not rows and not reasons:
        reasons.append(Problem("no_supported_rows", "no supported syllabus is in the document"))
    if reasons:
        return TimetableVerdict((), tuple(reasons))
    return TimetableVerdict(tuple(_candidate(link, row) for row in rows), ())


def _candidate(link: TimetableLink, row: TimetableRow) -> Candidate:
    key: JsonDict = {
        "subjectCode": row.subject_code,
        "sessionMonth": link.session_month.value,
        "sessionYear": link.session_year,
        "paperVariant": row.paper_variant,
        "zone": link.zone,
    }
    payload: JsonDict = {
        **key,
        "paperNumber": row.paper_number,
        "examDate": row.exam_date.isoformat(),
        "startsAtLocal": None,
        "durationMinutes": row.duration_minutes,
        "source": link.url,
    }
    return Candidate(Change(DATASET, key, "upsert", payload), link.url)


def zone_differences(rows_by_zone: Mapping[str, Sequence[TimetableRow]]) -> list[str]:
    """One line per component whose date or AM/PM differs between zones.

    Listed for the run log, never corrected: zones legitimately differ.
    """
    seen: dict[tuple[str, str], dict[tuple[date, str], list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for zone in sorted(rows_by_zone):
        for row in rows_by_zone[zone]:
            key = (row.subject_code, row.paper_variant)
            seen[key][(row.exam_date, row.session)].append(zone)
    lines = []
    for (code, variant), slots in sorted(seen.items()):
        if len(slots) > 1:
            parts = "; ".join(
                f"{day.isoformat()} {session}: zones {', '.join(zones)}"
                for (day, session), zones in sorted(slots.items())
            )
            lines.append(f"{code}/{variant} differs by zone: {parts}")
    return lines
