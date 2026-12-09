"""lemely.io.det.pearson_files: paper and series of a Pearson 4MA1 file whose cover is silent.

Cover strings are copied from real Pearson 4MA1 covers (shortened). The file names and dates
are real too: the table is checked against its own rules here and against every printed cover
by the census in the lane notes (the PDFs are not checked in).
"""

from __future__ import annotations

import datetime as dt

import pytest

from lemely.io.det.pearson import (
    LINEAR_CODE,
    PearsonPaper,
    PearsonSeries,
    PearsonSession,
    PearsonTier,
    read_cover,
)
from lemely.io.det.pearson_files import (
    SERIES_BY_QUESTION_PAPER_DATE,
    SERIES_BY_RESULTS_DATE,
    FileKind,
    Route,
    SchemeCover,
    identify_file,
    identify_files,
    parse_file_name,
    series_from_date,
    series_from_mark_scheme,
)

F, H = PearsonTier.FOUNDATION, PearsonTier.HIGHER
MAY, JAN, NOV = PearsonSeries.MAY_JUNE, PearsonSeries.JANUARY, PearsonSeries.OCT_NOV


def _paper(number: int, tier: PearsonTier, regional: bool = False) -> PearsonPaper:
    return PearsonPaper(LINEAR_CODE, number, tier, regional)


# --- covers --------------------------------------------------------------------------------

#: A 2021 to 2023 question paper: it names the paper and prints no date.
SILENT_QP_1F = """\
Please check the examination details below before entering your candidate information
Candidate surname Other names
Centre Number Candidate Number
Pearson Edexcel International GCSE
Paper 4MA1/1F
Time 2 hours
reference
Mathematics A
PAPER 1F
Foundation Tier
You must have: Ruler graduated in centimetres and millimetres, Total Marks
"""

QP_JAN_2020_1FR = """Pearson Edexcel
International GCSE
Tuesday 7 January 2020
Morning (Time: 2 hours) Paper Reference 4MA1/1FR
Mathematics A
Paper 1FR
Foundation Tier
"""

#: The cancelled summer 2020 papers, printed for 19 May 2020 and sat in November 2020.
QP_MAY_2020_1FR = """\
Please check the examination details below before entering your candidate information
Pearson Edexcel
International GCSE
Tuesday 19 May 2020
Morning (Time: 2 hours) Paper Reference 4MA1/1FR
Mathematics A
Paper 1FR
Foundation Tier
"""

MS_SUMMER_2021_1F = """Mark Scheme (Results)
Summer 2021
Pearson Edexcel International GCSE
Mathematics A (4MA1)
Paper 1F
"""

MS_JAN_2028_1F = """Mark Scheme (Results)
January 2028
Pearson Edexcel International GCSE
Mathematics A (4MA1)
Paper 1F
"""

MS_JAN_2022_1FR = """Mark Scheme (Results)
January 2022
Pearson Edexcel International GCSE
Mathematics A (4MA1)
Paper 1FR
"""

IMAGE_ONLY = ""


def _scheme(stem: str, session: PearsonSession) -> SchemeCover:
    named = parse_file_name(stem)
    assert named is not None
    return SchemeCover(named, session)


# --- file names ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stem", "paper", "kind", "date"),
    [
        ("4MA1_1FR_que_20190110", _paper(1, F, True), FileKind.QUESTION_PAPER, "20190110"),
        ("4MA1_2H_que_20250605", _paper(2, H), FileKind.QUESTION_PAPER, "20250605"),
        ("4ma1-2h-rms-20250821", _paper(2, H), FileKind.MARK_SCHEME, "20250821"),
        ("4MA1_1F_-msc_20210211", _paper(1, F), FileKind.MARK_SCHEME, "20210211"),
        ("4MA1_2HR_pef_20190822", _paper(2, H, True), FileKind.EXAMINER_REPORT, "20190822"),
        ("4MA1_1F_rms_2019307", _paper(1, F), FileKind.MARK_SCHEME, "2019307"),
    ],
)
def test_a_pearson_file_name_gives_paper_kind_and_date(
    stem: str, paper: PearsonPaper, kind: FileKind, date: str
) -> None:
    named = parse_file_name(stem)
    assert named is not None
    assert (named.paper, named.kind, named.date) == (paper, kind, date)


@pytest.mark.parametrize(
    "stem",
    [
        "0580_s24_qp_21",
        "4MA0_1F_que_20150101",  # the older Pearson specification
        "4MA1_3F_que_20190110",  # no paper 3
        "4MA1_1F_que_2019",
        "4MA1_1F_xyz_20190110",
        "",
    ],
)
def test_a_name_that_is_not_a_pearson_4ma1_file_is_refused(stem: str) -> None:
    assert parse_file_name(stem) is None
    assert identify_file(stem, SILENT_QP_1F) is None


# --- the table -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "date", "expected"),
    [
        (FileKind.QUESTION_PAPER, "20200305", PearsonSession(JAN, 2020)),
        (FileKind.QUESTION_PAPER, "20201104", PearsonSession(NOV, 2020)),
        (FileKind.QUESTION_PAPER, "20210420", PearsonSession(MAY, 2021)),
        (FileKind.QUESTION_PAPER, "20211103", PearsonSession(NOV, 2021)),
        (FileKind.MARK_SCHEME, "20210211", PearsonSession(NOV, 2020)),
        (FileKind.EXAMINER_REPORT, "20220224", PearsonSession(NOV, 2021)),
        (FileKind.MARK_SCHEME, "2019307", PearsonSession(JAN, 2019)),
    ],
)
def test_the_table_gives_the_series_it_holds(
    kind: FileKind, date: str, expected: PearsonSession
) -> None:
    assert series_from_date(kind, date) == expected


@pytest.mark.parametrize("kind", list(FileKind))
def test_a_date_the_table_lacks_gives_nothing(kind: FileKind) -> None:
    assert series_from_date(kind, "20991231") is None


def _as_date(raw: str) -> dt.date:
    if len(raw) == 7:  # the one published name with a missing zero: 2019307 is 7 March 2019
        raw = f"{raw[:4]}0{raw[4:]}"
    return dt.date(int(raw[:4]), int(raw[4:6]), int(raw[6:]))


#: Months a sitting's papers are dated in: exam month for a question paper (April for the
#: 2021 summer series), Pearson's publication month for a mark scheme or report.
_QP_MONTHS = {JAN: {1, 3}, MAY: {4, 5, 6}, NOV: {11}}
_RESULT_MONTHS = {JAN: {3}, MAY: {6, 8}, NOV: {1, 2}}


def test_every_question_paper_row_is_dated_in_its_own_sitting() -> None:
    for raw, session in SERIES_BY_QUESTION_PAPER_DATE.items():
        date = _as_date(raw)
        assert date.year == session.year, raw
        assert date.month in _QP_MONTHS[session.series], raw


def test_every_results_row_is_dated_after_its_own_sitting() -> None:
    for raw, session in SERIES_BY_RESULTS_DATE.items():
        date = _as_date(raw)
        late = 1 if session.series is NOV else 0
        assert date.year == session.year + late, raw
        assert date.month in _RESULT_MONTHS[session.series], raw


def test_every_series_in_the_table_has_its_question_paper_dates_and_its_results_date() -> None:
    qp = {(s.series, s.year) for s in SERIES_BY_QUESTION_PAPER_DATE.values()}
    results = {(s.series, s.year) for s in SERIES_BY_RESULTS_DATE.values()}
    assert qp == results


# --- identify_file: cover, then name, then table --------------------------------------------


def test_a_cover_that_prints_the_series_decides_it() -> None:
    got = identify_file("4MA1_1FR_que_20200305", QP_JAN_2020_1FR)
    assert got is not None
    assert (got.paper, got.paper_route) == (_paper(1, F, True), Route.COVER)
    assert (got.session, got.session_route) == (PearsonSession(JAN, 2020), Route.COVER)
    assert got.identified
    assert not got.name_disagrees
    assert not got.table_disagrees


def test_the_cancelled_summer_2020_cover_reads_as_november_2020() -> None:
    got = identify_file("4MA1_1FR_que_20201104", QP_MAY_2020_1FR)
    assert got is not None
    assert (got.session, got.session_route) == (PearsonSession(NOV, 2020), Route.COVER)
    assert not got.table_disagrees


def test_an_image_only_cover_takes_the_paper_from_the_name_and_the_series_from_the_table() -> None:
    got = identify_file("4MA1_1FR_que_20190110", IMAGE_ONLY)
    assert got is not None
    assert (got.paper, got.paper_route) == (_paper(1, F, True), Route.FILE_NAME)
    assert (got.session, got.session_route) == (PearsonSession(JAN, 2019), Route.DATE_TABLE)
    assert got.identified


def test_a_cover_with_no_date_takes_only_the_series_from_the_table() -> None:
    got = identify_file("4MA1_1F_que_20210420", SILENT_QP_1F)
    assert got is not None
    assert (got.paper, got.paper_route) == (_paper(1, F), Route.COVER)
    assert (got.session, got.session_route) == (PearsonSession(MAY, 2021), Route.DATE_TABLE)


def test_a_date_the_table_lacks_and_no_scheme_leaves_the_file_unidentified() -> None:
    got = identify_file("4MA1_1F_que_20991231", SILENT_QP_1F)
    assert got is not None
    assert got.paper == _paper(1, F)
    assert (got.session, got.session_route) == (None, None)
    assert not got.identified


def test_an_image_only_cover_with_an_unknown_date_is_unidentified() -> None:
    got = identify_file("4MA1_1FR_que_20991231", IMAGE_ONLY)
    assert got is not None
    assert got.session is None
    assert got.paper == _paper(1, F, True)  # the name still says which paper it is
    assert not got.identified


def test_a_cover_that_contradicts_the_table_wins_and_is_reported() -> None:
    got = identify_file("4MA1_1FR_que_20201104", QP_JAN_2020_1FR)
    assert got is not None
    assert got.session == PearsonSession(JAN, 2020)
    assert got.session_route is Route.COVER
    assert got.table_disagrees


def test_a_cover_that_contradicts_the_name_wins_and_is_reported() -> None:
    got = identify_file("4MA1_2H_que_20200305", QP_JAN_2020_1FR)
    assert got is not None
    assert (got.paper, got.paper_route) == (_paper(1, F, True), Route.COVER)
    assert got.name_disagrees


def test_the_cover_reader_is_what_the_cover_route_uses() -> None:
    cover = read_cover(QP_JAN_2020_1FR)
    assert cover is not None
    got = identify_file("4MA1_1FR_que_20200305", QP_JAN_2020_1FR)
    assert got is not None
    assert (got.paper, got.session) == (cover.paper, cover.session)


# --- the matching mark scheme's cover -------------------------------------------------------


def test_a_silent_question_paper_takes_its_series_from_the_mark_scheme_cover() -> None:
    schemes = [_scheme("4MA1_1F_msc_20210604", PearsonSession(MAY, 2021))]
    got = identify_file("4MA1_1F_que_20210428", SILENT_QP_1F, schemes)
    assert got is not None
    assert (got.session, got.session_route) == (PearsonSession(MAY, 2021), Route.MARK_SCHEME_COVER)


def test_the_mark_scheme_cover_comes_before_the_table() -> None:
    # 20270105 is in no table; only the mark scheme can say.
    schemes = [_scheme("4MA1_1F_rms_20270305", PearsonSession(JAN, 2027))]
    got = identify_file("4MA1_1F_que_20270105", IMAGE_ONLY, schemes)
    assert got is not None
    assert (got.session, got.session_route) == (PearsonSession(JAN, 2027), Route.MARK_SCHEME_COVER)
    assert not got.table_disagrees


def test_a_mark_scheme_answer_that_contradicts_the_table_is_reported() -> None:
    # The table holds 20210428 as May/June 2021; a (made up) mark scheme cover says otherwise.
    schemes = [_scheme("4MA1_1F_msc_20210604", PearsonSession(MAY, 2022))]
    got = identify_file("4MA1_1F_que_20210428", SILENT_QP_1F, schemes)
    assert got is not None
    assert got.session_route is Route.MARK_SCHEME_COVER
    assert got.table_disagrees


def test_a_printed_series_is_never_overridden_by_a_mark_scheme() -> None:
    schemes = [_scheme("4MA1_1FR_msc_20210604", PearsonSession(MAY, 2021))]
    got = identify_file("4MA1_1FR_que_20200305", QP_JAN_2020_1FR, schemes)
    assert got is not None
    assert (got.session, got.session_route) == (PearsonSession(JAN, 2020), Route.COVER)


def test_the_mark_scheme_of_another_paper_is_not_used() -> None:
    qp = parse_file_name("4MA1_1F_que_20270105")
    assert qp is not None
    other = [_scheme("4MA1_2H_rms_20270305", PearsonSession(JAN, 2027))]
    other_regional = [_scheme("4MA1_1FR_rms_20270305", PearsonSession(JAN, 2027))]
    assert series_from_mark_scheme(qp, other) is None
    assert series_from_mark_scheme(qp, other_regional) is None


def test_a_mark_scheme_published_before_the_paper_or_long_after_it_is_not_used() -> None:
    qp = parse_file_name("4MA1_1F_que_20270105")
    assert qp is not None
    before = [_scheme("4MA1_1F_rms_20261215", PearsonSession(JAN, 2027))]
    late = [_scheme("4MA1_1F_rms_20270805", PearsonSession(JAN, 2027))]
    assert series_from_mark_scheme(qp, before) is None
    assert series_from_mark_scheme(qp, late) is None


def test_a_neighbouring_series_is_not_taken_when_the_right_scheme_is_missing() -> None:
    # A November paper whose own mark scheme is absent must not take January's, published
    # within the window: November papers are not January papers.
    qp = parse_file_name("4MA1_1F_que_20271103")
    assert qp is not None
    january = [_scheme("4MA1_1F_rms_20280105", PearsonSession(JAN, 2028))]
    assert series_from_mark_scheme(qp, january) is None


def test_the_earliest_matching_scheme_is_taken() -> None:
    qp = parse_file_name("4MA1_1F_que_20271103")
    assert qp is not None
    schemes = [
        _scheme("4MA1_1F_rms_20280105", PearsonSession(JAN, 2028)),
        _scheme("4MA1_1F_rms_20280225", PearsonSession(NOV, 2027)),
    ]
    assert series_from_mark_scheme(qp, schemes) == PearsonSession(NOV, 2027)


def test_two_schemes_of_different_series_on_one_date_give_nothing() -> None:
    qp = parse_file_name("4MA1_1F_que_20270105")
    assert qp is not None
    schemes = [
        _scheme("4MA1_1F_rms_20270305", PearsonSession(JAN, 2027)),
        _scheme("4MA1_1F_msc_20270305", PearsonSession(JAN, 2026)),
    ]
    assert series_from_mark_scheme(qp, schemes) is None


def test_an_examiner_report_is_not_a_mark_scheme() -> None:
    qp = parse_file_name("4MA1_1F_que_20270105")
    assert qp is not None
    report = [_scheme("4MA1_1F_pef_20270305", PearsonSession(JAN, 2027))]
    assert series_from_mark_scheme(qp, report) is None


# --- a batch --------------------------------------------------------------------------------


def test_identify_files_pairs_each_silent_paper_with_its_scheme_in_the_batch() -> None:
    files = {
        "4MA1_1F_que_20210428": SILENT_QP_1F,
        "4MA1_1F_msc_20210604": MS_SUMMER_2021_1F,
        "4MA1_1FR_que_20190110": IMAGE_ONLY,
        "4MA1_1FR_que_20201104": QP_MAY_2020_1FR,
        "4MA1_1F_que_20270105": SILENT_QP_1F,
        "not a pearson file": SILENT_QP_1F,
    }
    got = identify_files(files)
    assert set(got) == set(files) - {"not a pearson file"}
    assert got["4MA1_1F_que_20210428"].session_route is Route.MARK_SCHEME_COVER
    assert got["4MA1_1F_que_20210428"].session == PearsonSession(MAY, 2021)
    assert got["4MA1_1FR_que_20190110"].session_route is Route.DATE_TABLE
    assert got["4MA1_1FR_que_20201104"].session_route is Route.COVER
    assert got["4MA1_1F_msc_20210604"].session_route is Route.COVER
    assert not got["4MA1_1F_que_20270105"].identified


def test_identify_files_uses_only_mark_schemes_that_print_a_series() -> None:
    files = {
        "4MA1_1F_que_20270105": SILENT_QP_1F,
        "4MA1_1F_rms_20270305": IMAGE_ONLY,  # a scheme with no readable cover says nothing
    }
    got = identify_files(files)
    assert not got["4MA1_1F_que_20270105"].identified


def test_identify_files_keeps_a_january_2028_scheme_for_the_january_paper() -> None:
    files = {
        "4MA1_1F_que_20280110": SILENT_QP_1F,
        "4MA1_1F_rms_20280305": MS_JAN_2028_1F,
    }
    got = identify_files(files)["4MA1_1F_que_20280110"]
    assert (got.session, got.session_route) == (PearsonSession(JAN, 2028), Route.MARK_SCHEME_COVER)


def test_a_regional_scheme_does_not_serve_the_plain_paper() -> None:
    files = {
        "4MA1_1F_que_20220111": SILENT_QP_1F,
        "4MA1_1FR_rms_20220303": MS_JAN_2022_1FR,
    }
    got = identify_files(files)["4MA1_1F_que_20220111"]
    # the scheme of another paper is not used; the table still holds the date
    assert got.session_route is Route.DATE_TABLE
