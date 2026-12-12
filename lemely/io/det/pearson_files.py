"""Pearson 4MA1 files as downloaded: which paper and series a file is when its cover is silent.

A cover is the authority (:func:`lemely.io.det.pearson.read_cover`). Two kinds of cover are
silent: an image-only front page (10 of 116 question papers) and the 2021 question papers, which
print no date (32 more). For those the file name gives the paper, and the series comes from:

    own cover  ->  its mark scheme's cover  ->  date table  ->  nothing

The mark scheme is the earliest one of the same paper published within four months after the
paper, in a series a paper of that month can belong to (see :func:`series_from_mark_scheme`).
On the June 2018 to Nov 2025 set all 42 silent papers pair with a mark scheme, and the table
holds the same series for every one of them.

Nothing is guessed. A file whose cover and name disagree is reported (``name_disagrees``) and
the cover wins; a series from a cover or mark scheme that the table contradicts is reported
(``table_disagrees``) and wins; a date the table does not hold, with no mark scheme, gives no
series.

The names are Pearson's, as published: ``4MA1_1FR_que_20190110``, ``4ma1-2h-rms-20250821``,
``4MA1_1F_-msc_20210211``. ``que`` is a question paper, ``rms``/``msc`` a mark scheme, ``pef``
an examiner report. The date is NOT always the exam date. A question paper's date is the exam
date for most sittings (``20190110`` is Thursday 10 January 2019), the publication date for
others (``20200305`` is the January 2020 paper), and Pearson's own for mark schemes and
reports (``20190822`` is June 2019). So it is looked up, never computed.

The table was built from the covers that print a series (all 344 files of the June 2018 to
Nov 2025 set: 74 question papers, all 116 mark schemes, all 112 examiner reports) and extended
to the 42 question papers that print none. Those 42 are placed by the month of their exam date
and checked the other way round: for every series, the question papers it holds are exactly the
papers its mark scheme holds (8 papers a series, 4 for the 2021 and Nov 2021 to Nov 2025
series, which had no R papers). A new series needs new rows.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from lemely.io.det.pearson import (
    LINEAR_CODE,
    PearsonPaper,
    PearsonSeries,
    PearsonSession,
    PearsonTier,
    read_cover,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

_NAME_RE: Final = re.compile(
    r"^4MA1[_-]-?(?P<paper>[12])(?P<tier>[FH])(?P<regional>R?)[_-]-?"
    r"(?P<kind>que|rms|msc|pef)[_-](?P<date>\d{7,8})$",
    re.IGNORECASE,
)


class FileKind(StrEnum):
    QUESTION_PAPER = "qp"
    MARK_SCHEME = "ms"
    EXAMINER_REPORT = "er"


class Route(StrEnum):
    """How a fact about a file was found."""

    COVER = "cover"
    MARK_SCHEME_COVER = "mark_scheme_cover"
    FILE_NAME = "file_name"
    DATE_TABLE = "date_table"


@dataclass(frozen=True, slots=True)
class PearsonFileName:
    paper: PearsonPaper
    kind: FileKind
    date: str


def parse_file_name(stem: str) -> PearsonFileName | None:
    """Read a Pearson 4MA1 file stem (no ``.pdf``), or ``None`` if it is not one."""
    match = _NAME_RE.fullmatch(stem)
    if match is None:
        return None
    raw = match.group("kind").lower()
    kind = {
        "que": FileKind.QUESTION_PAPER,
        "rms": FileKind.MARK_SCHEME,
        "msc": FileKind.MARK_SCHEME,
        "pef": FileKind.EXAMINER_REPORT,
    }[raw]
    paper = PearsonPaper(
        LINEAR_CODE,
        int(match.group("paper")),
        PearsonTier(match.group("tier").upper()),
        regional=match.group("regional") != "",
    )
    return PearsonFileName(paper, kind, match.group("date"))


def _s(series: PearsonSeries, year: int) -> PearsonSession:
    return PearsonSession(series, year)


_JAN, _MAY, _NOV = PearsonSeries.JANUARY, PearsonSeries.MAY_JUNE, PearsonSeries.OCT_NOV

#: Question-paper file date to the series it was sat in. The 2020 rows are the November 2020
#: sitting (the cancelled summer papers); 2021's April dates are the "Summer 2021" series.
SERIES_BY_QUESTION_PAPER_DATE: Final[dict[str, PearsonSession]] = {
    "20180525": _s(_MAY, 2018),
    "20180608": _s(_MAY, 2018),
    "20190110": _s(_JAN, 2019),
    "20190116": _s(_JAN, 2019),
    "20190522": _s(_MAY, 2019),
    "20190607": _s(_MAY, 2019),
    "20200305": _s(_JAN, 2020),
    "20201104": _s(_NOV, 2020),
    "20201106": _s(_NOV, 2020),
    "20210304": _s(_JAN, 2021),
    "20210420": _s(_MAY, 2021),
    "20210428": _s(_MAY, 2021),
    "20210430": _s(_MAY, 2021),
    "20211103": _s(_NOV, 2021),
    "20211105": _s(_NOV, 2021),
    "20220111": _s(_JAN, 2022),
    "20220118": _s(_JAN, 2022),
    "20220521": _s(_MAY, 2022),
    "20220608": _s(_MAY, 2022),
    "20230111": _s(_JAN, 2023),
    "20230118": _s(_JAN, 2023),
    "20230520": _s(_MAY, 2023),
    "20230608": _s(_MAY, 2023),
    "20231109": _s(_NOV, 2023),
    "20231111": _s(_NOV, 2023),
    "20240517": _s(_MAY, 2024),
    "20240604": _s(_MAY, 2024),
    "20241107": _s(_NOV, 2024),
    "20241109": _s(_NOV, 2024),
    "20250516": _s(_MAY, 2025),
    "20250605": _s(_MAY, 2025),
    "20251106": _s(_NOV, 2025),
    "20251108": _s(_NOV, 2025),
}

#: Mark-scheme and examiner-report file date (Pearson's publication date) to series. One
#: file of 2019 is named ``2019307`` (a missing zero in the published name) and is kept as is.
SERIES_BY_RESULTS_DATE: Final[dict[str, PearsonSession]] = {
    "20180822": _s(_MAY, 2018),
    "20190307": _s(_JAN, 2019),
    "2019307": _s(_JAN, 2019),
    "20190822": _s(_MAY, 2019),
    "20200305": _s(_JAN, 2020),
    "20210211": _s(_NOV, 2020),
    "20210304": _s(_JAN, 2021),
    "20210604": _s(_MAY, 2021),
    "20220224": _s(_NOV, 2021),
    "20220303": _s(_JAN, 2022),
    "20220825": _s(_MAY, 2022),
    "20230302": _s(_JAN, 2023),
    "20230824": _s(_MAY, 2023),
    "20240125": _s(_NOV, 2023),
    "20240822": _s(_MAY, 2024),
    "20250123": _s(_NOV, 2024),
    "20250821": _s(_MAY, 2025),
    "20260122": _s(_NOV, 2025),
}


def series_from_date(kind: FileKind, date: str) -> PearsonSession | None:
    """The series the table holds for a file of this kind and date, or ``None``."""
    table = (
        SERIES_BY_QUESTION_PAPER_DATE if kind is FileKind.QUESTION_PAPER else SERIES_BY_RESULTS_DATE
    )
    return table.get(date)


@dataclass(frozen=True, slots=True)
class PearsonFileIdentity:
    """What a file is, and how each part was found. ``None`` fields were not found."""

    paper: PearsonPaper | None
    paper_route: Route | None
    session: PearsonSession | None
    session_route: Route | None
    #: The cover names a different paper than the file name does (the cover is used).
    name_disagrees: bool = False
    #: A cover or a mark scheme names a series and the date table holds a different one.
    table_disagrees: bool = False

    @property
    def identified(self) -> bool:
        return self.paper is not None and self.session is not None


@dataclass(frozen=True, slots=True)
class SchemeCover:
    """A mark scheme file and the series its own cover prints."""

    name: PearsonFileName
    session: PearsonSession


#: A mark scheme is published within about four months of the paper (the longest seen is the
#: November 2021 papers, 113 days). A later one is another series' scheme.
_SCHEME_WINDOW_DAYS: Final = 150
#: The months a sitting's papers are dated in, widened to the months the file names show.
_EXAM_MONTHS: Final[dict[PearsonSeries, frozenset[int]]] = {
    PearsonSeries.JANUARY: frozenset({1, 2, 3}),
    PearsonSeries.MAY_JUNE: frozenset({4, 5, 6}),
    PearsonSeries.OCT_NOV: frozenset({10, 11, 12}),
}


def _file_date(raw: str) -> dt.date | None:
    """A file-name date; one published name has a missing zero (``2019307`` is 7 March 2019)."""
    if len(raw) == 7:
        raw = f"{raw[:4]}0{raw[4:]}"
    try:
        return dt.date(int(raw[:4]), int(raw[4:6]), int(raw[6:]))
    except ValueError:
        return None


def series_from_mark_scheme(
    qp: PearsonFileName, schemes: Iterable[SchemeCover]
) -> PearsonSession | None:
    """The series a question paper was sat in, from its own mark scheme's cover.

    The mark scheme is the earliest one of the same paper (same number, tier and R) published
    on or after the paper's date and within four months, whose series is one a paper dated in
    that month can belong to. Two schemes of different series on that date, or none, give
    ``None``: a missing scheme is never replaced by a neighbouring series' one.
    """
    if qp.kind is not FileKind.QUESTION_PAPER:
        return None
    paper_date = _file_date(qp.date)
    if paper_date is None:
        return None
    latest = paper_date + dt.timedelta(days=_SCHEME_WINDOW_DAYS)
    found: list[tuple[dt.date, PearsonSession]] = []
    for scheme in schemes:
        if scheme.name.kind is not FileKind.MARK_SCHEME or scheme.name.paper != qp.paper:
            continue
        published = _file_date(scheme.name.date)
        if published is None or not paper_date <= published <= latest:
            continue
        if paper_date.month not in _EXAM_MONTHS[scheme.session.series]:
            continue
        found.append((published, scheme.session))
    if not found:
        return None
    earliest = min(date for date, _ in found)
    sessions = {session for date, session in found if date == earliest}
    return next(iter(sessions)) if len(sessions) == 1 else None


def identify_file(
    stem: str, cover_text: str, schemes: Sequence[SchemeCover] = ()
) -> PearsonFileIdentity | None:
    """Paper and series of a Pearson 4MA1 file from its stem and first-page text.

    The series comes from the file's own cover, else (question papers) from the cover of its
    mark scheme among ``schemes``, else from the date table, else it is not known. ``None``
    when the stem is not a Pearson 4MA1 name (a cover alone is read with
    :func:`lemely.io.det.pearson.read_cover`).
    """
    named = parse_file_name(stem)
    if named is None:
        return None
    cover = read_cover(cover_text)
    paper, paper_route = named.paper, Route.FILE_NAME
    name_disagrees = False
    if cover is not None and cover.paper is not None:
        name_disagrees = cover.paper != named.paper
        paper, paper_route = cover.paper, Route.COVER
    tabled = series_from_date(named.kind, named.date)
    session: PearsonSession | None = None
    session_route: Route | None = None
    if cover is not None and cover.session is not None:
        session, session_route = cover.session, Route.COVER
    elif (from_scheme := series_from_mark_scheme(named, schemes)) is not None:
        session, session_route = from_scheme, Route.MARK_SCHEME_COVER
    table_disagrees = session is not None and tabled is not None and tabled != session
    if session is None and tabled is not None:
        session, session_route = tabled, Route.DATE_TABLE
    return PearsonFileIdentity(
        paper, paper_route, session, session_route, name_disagrees, table_disagrees
    )


def identify_files(first_pages: Mapping[str, str]) -> dict[str, PearsonFileIdentity]:
    """:func:`identify_file` for a batch of ``{stem: first-page text}``.

    The mark schemes in the batch whose covers print a series serve the question papers in it.
    A stem that is not a Pearson 4MA1 name is left out.
    """
    schemes: list[SchemeCover] = []
    for stem, text in first_pages.items():
        named = parse_file_name(stem)
        if named is None or named.kind is not FileKind.MARK_SCHEME:
            continue
        cover = read_cover(text)
        if cover is not None and cover.session is not None:
            schemes.append(SchemeCover(named, cover.session))
    found = ((stem, identify_file(stem, text, schemes)) for stem, text in first_pages.items())
    return {stem: identity for stem, identity in found if identity is not None}
