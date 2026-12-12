"""Cambridge timetable links, page parsing and the draft acceptance rules (Task 7).

The fixtures under ``tests/fixtures/timetables/`` are page text in the
timetable layout, built from the reviewed ``exam-dates/2027-may-june`` files
(the PDFs are not committed). Each rule test edits one cell of one fixture.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from lemely.db.models.enums import SessionMonth
from lemely.io.timetable_pdf import (
    EXTRACT_AND_PARSE_TARGET,
    PageText,
    TimetableLink,
    TimetableRow,
    find_timetables,
    parse_timetable,
)
from lemely.reference_admin.datasets.exam_dates import ExamDatePayload
from lemely.reference_admin.sources.timetable import (
    TimetableVerdict,
    accept_timetable,
    is_past,
    zone_differences,
)
from lemely.runtime import sandbox

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "timetables"
REVIEWED = ROOT / "exam-dates" / "2027-may-june"
SOURCES: dict[str, str] = json.loads((REVIEWED / "sources.json").read_text())
ZONES = sorted(SOURCES)
KNOWN = {"0580": frozenset({1, 2, 3, 4}), "0606": frozenset({1, 2}), "0625": frozenset(range(1, 7))}
INDEX_HOST = "https://www.cambridgeinternational.org"


def text(zone: str = "1") -> str:
    return (FIXTURES / f"june-2027-zone-{zone}.txt").read_text()


def pages(body: str) -> list[PageText]:
    return [PageText(number=i + 1, text=t) for i, t in enumerate(body.split("\f"))]


def link(zone: str = "1") -> TimetableLink:
    return TimetableLink(
        url=SOURCES[zone], session_month=SessionMonth.may_june, session_year=2027, zone=zone
    )


def verdict(body: str, zone: str = "1") -> TimetableVerdict:
    return accept_timetable(link(zone), parse_timetable(pages(body)), KNOWN)


def edited(old: str, new: str, zone: str = "1", count: int = 1) -> str:
    body = text(zone)
    assert body.count(old) >= count, old
    return body.replace(old, new, count)


def codes(result: TimetableVerdict) -> set[str]:
    return {problem.code for problem in result.reasons}


def assert_rejected(result: TimetableVerdict, code: str) -> None:
    assert result.candidates == ()
    assert code in codes(result), result.reasons


# --- the reviewed session --------------------------------------------------


def test_june_2027_matches_the_reviewed_files() -> None:
    fields = (
        "subjectCode",
        "sessionMonth",
        "sessionYear",
        "paperNumber",
        "paperVariant",
        "examDate",
        "durationMinutes",
        "zone",
    )
    total = 0
    for zone in ZONES:
        result = verdict(text(zone), zone)
        assert result.reasons == ()
        got = sorted(
            (
                tuple(c.change.payload[f] for f in fields)
                for c in result.candidates
                if c.change.payload
            ),
            key=repr,
        )
        want = sorted(
            (
                tuple(r[f] for f in fields)
                for r in json.loads((REVIEWED / f"zone-{zone}.json").read_text())
                # The fixtures model the subjects in KNOWN; the reviewed files also hold
                # 0610 and 0620, checked against the real PDFs when they were added.
                if r["subjectCode"] in KNOWN
            ),
            key=repr,
        )
        assert got == want, zone
        total += len(got)
        for candidate in result.candidates:
            change = candidate.change
            assert (change.dataset, change.op) == ("exam_dates", "upsert")
            assert candidate.source_url == SOURCES[zone]
            assert change.payload is not None
            assert change.payload["startsAtLocal"] is None
            assert change.payload["source"] == SOURCES[zone]
            assert change.key == {
                k: change.payload[k]
                for k in ("subjectCode", "sessionMonth", "sessionYear", "paperVariant", "zone")
            }
            ExamDatePayload.model_validate(change.payload)
    assert total == 84


def test_unsupported_syllabus_rows_are_ignored_even_when_unreadable() -> None:
    parsed = parse_timetable(pages(text()))
    assert any(row.subject_code == "0610" for row in parsed.rows)
    assert any(p.subject_code == "0610" for p in parsed.problems)
    result = verdict(text())
    assert result.reasons == ()
    assert {str(c.change.key["subjectCode"]) for c in result.candidates} == {"0580", "0606", "0625"}


def test_duration_is_left_out_when_not_printed() -> None:
    body = edited(
        "0606/13 Additional Mathematics Paper 1 Non-calculator 2h Tue 18 May AM",
        "0606/13 Additional Mathematics Paper 1 Non-calculator Tue 18 May AM",
    ).replace(
        "0606/13 Additional Mathematics Paper 1 Non-calculator 2h\n",
        "0606/13 Additional Mathematics Paper 1 Non-calculator\n",
    )
    result = verdict(body)
    assert result.reasons == ()
    [row] = [
        c
        for c in result.candidates
        if c.change.key["paperVariant"] == "13" and c.change.key["subjectCode"] == "0606"
    ]
    assert row.change.payload is not None
    assert row.change.payload["durationMinutes"] is None


# --- official June 2027 Zone 3 pdfplumber text, with unneeded rows omitted ---


@pytest.fixture
def official_text() -> str:
    return "\f".join(
        (
            """Front page
Cambridge IGCSE™
Cambridge IGCSE™ (9\u20131)
Cambridge O Level
Cambridge International AS & A Level
Cambridge Final Exam Timetable June 2027
Administrative zone 3""",
            """Cambridge Final Exam Timetable June 2027
Test date windows
Cambridge IGCSE
Syllabus name Code Test date window
Information & Communication Technology (Practical) 0417/21 31/03/2027\u201331/03/2027""",
            """Timetable in weekly view
Cambridge Final Exam Timetable June 2027
26\u201330 April 2027
Wednesday 28 April
Syllabus/Component Code Duration Session Syllabus/Component Code Duration Session
IG Mathematics (Without Coursework) (Core) 0580/12 1h 30m AM IG French 0520/41 1h PM""",
            """Cambridge Final Exam Timetable June 2027
07\u201311 June 2027
Wednesday 09 June
Syllabus/Component Code Duration Session
IG Physics (Multiple Choice - Core) 0625/11 45m PM
Co-ordinated Sciences (Double Award) (Multiple Choice -
IG 0654/21 45m PM
Extended)""",
            """Cambridge Final Exam Timetable June 2027
Syllabus view (A\u2013Z)
Cambridge IGCSE Continued
Syllabus/Component Code Duration Date Session Syllabus/Component Code Duration Date Session
Mathematics (Without Coursework) (Core) 0580/12 1h 30m Wednesday 28 April 2027 AM S
Physics (Multiple Choice - Core) 0625/11 45m Wednesday 09 June 2027 PM""",
        )
    )


def test_official_layout_agrees_across_views(official_text: str) -> None:
    parsed = parse_timetable(pages(official_text))
    assert list(parsed.rows) == [
        TimetableRow("0580", 1, "12", date(2027, 4, 28), "AM", 90),
        TimetableRow("0625", 1, "11", date(2027, 6, 9), "PM", 45),
    ]
    result = verdict(official_text, "3")
    assert result.reasons == ()
    assert len(result.candidates) == 2
    assert all(c.change.payload["startsAtLocal"] is None for c in result.candidates)
    assert all(p.subject_code != "0417" for p in parsed.problems)


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("Administrative zone 3", "Administrative zone 2", "title_mismatch"),
        ("Administrative zone 3", "", "title_missing"),
        ("June 2027\n26\u201330 April", "June 2028\n26\u201330 April", "title_conflict"),
        ("June 2027\n26\u201330 April", "November 2027\n26\u201330 April", "title_conflict"),
        ("Timetable in weekly view\n", "", "section_missing"),
        ("Syllabus view (A\u2013Z)", "Notes", "section_missing"),
        ("Wednesday 28 April\n", "", "bad_date"),
        ("Wednesday 28 April\n", "Thursday 28 April\n", "weekday_mismatch"),
        ("Wednesday 28 April\n", "Thursday 29 April\n", "sections_disagree"),
        ("07\u201311 June 2027", "07\u201311 June", "bad_date"),
        ("0580/12 1h 30m AM IG", "0580/12 1h 30m IG", "unreadable_row"),
        ("0580/12 1h 30m AM IG", "0580/12 1h 30m PM IG", "sections_disagree"),
        ("0580/12 1h 30m AM IG", "0580/12 2h AM IG", "sections_disagree"),
        ("0625/11 45m Wednesday", "0625/21 45m Wednesday", "sections_disagree"),
    ],
)
def test_official_layout_drafts_nothing_when_checks_fail(
    official_text: str, old: str, new: str, reason: str
) -> None:
    assert old in official_text
    assert_rejected(verdict(official_text.replace(old, new, 1), "3"), reason)


@pytest.mark.parametrize("suffix", ["AM IG", "Wednesday 28 April 2027 AM"])
def test_official_layout_rejects_duration_missing_from_only_one_view(
    official_text: str, suffix: str
) -> None:
    body = official_text.replace(f"0580/12 1h 30m {suffix}", f"0580/12 {suffix}")
    assert_rejected(verdict(body, "3"), "sections_disagree")


@pytest.mark.parametrize("printed_duration", ["0m", "0h", "0h 00m"])
def test_official_layout_rejects_a_printed_zero_duration(
    official_text: str, printed_duration: str
) -> None:
    body = official_text.replace("0580/12 1h 30m", f"0580/12 {printed_duration}")
    assert_rejected(verdict(body, "3"), "bad_duration")


@pytest.mark.parametrize("separator", [" ", "\t", "\n"])
def test_official_layout_rejects_a_split_component_code_in_both_views(
    official_text: str, separator: str
) -> None:
    body = official_text.replace("0580/12", f"0580{separator}/12")
    assert_rejected(verdict(body, "3"), "unreadable_row")


def test_official_layout_allows_duration_omitted_from_both_views(official_text: str) -> None:
    body = official_text.replace("0580/12 1h 30m", "0580/12")
    result = verdict(body, "3")
    assert result.reasons == ()
    [candidate] = [c for c in result.candidates if c.change.key["subjectCode"] == "0580"]
    assert candidate.change.payload is not None
    assert candidate.change.payload["durationMinutes"] is None


def test_legacy_layout_allows_duration_omitted_from_only_one_view() -> None:
    body = edited(
        "0606/13 Additional Mathematics Paper 1 Non-calculator 2h Tue 18 May AM",
        "0606/13 Additional Mathematics Paper 1 Non-calculator Tue 18 May AM",
    )
    result = verdict(body)
    assert result.reasons == ()
    [candidate] = [
        c
        for c in result.candidates
        if c.change.key["paperVariant"] == "13" and c.change.key["subjectCode"] == "0606"
    ]
    assert candidate.change.payload is not None
    assert candidate.change.payload["durationMinutes"] == 120


# --- one test per acceptance rule --------------------------------------------


def test_wrong_weekday_drafts_nothing() -> None:
    body = edited("Wed 28 Apr AM", "Thu 28 Apr AM")
    assert_rejected(verdict(body), "weekday_mismatch")


def test_wrong_weekday_in_the_weekly_section_drafts_nothing() -> None:
    body = edited("Wednesday 28 April 2027", "Thursday 28 April 2027")
    assert_rejected(verdict(body), "weekday_mismatch")


def test_swapped_zone_drafts_nothing() -> None:
    body = text("1").replace("Zone 1", "Zone 2")
    assert_rejected(verdict(body), "title_mismatch")


def test_uk_title_must_say_uk() -> None:
    body = text("uk").replace("Zone 3 (UK)", "Zone 3")
    assert_rejected(verdict(body, "uk"), "title_mismatch")


def test_year_in_the_title_differs_drafts_nothing() -> None:
    body = text("1").replace("June 2027 Exam Timetable", "June 2028 Exam Timetable")
    assert_rejected(verdict(body), "title_mismatch")


def test_missing_title_drafts_nothing() -> None:
    body = text("1").replace("June 2027 Exam Timetable - Zone 1", "Exam Timetable")
    assert_rejected(verdict(body), "title_missing")


def test_pages_that_disagree_on_the_title_draft_nothing() -> None:
    body = edited("June 2027 Exam Timetable - Zone 1", "June 2027 Exam Timetable - Zone 4")
    assert_rejected(verdict(body), "title_conflict")


def test_sections_disagreeing_on_am_pm_draft_nothing() -> None:
    body = edited(
        "AM\n0580/31 Mathematics (Core) Paper 3 Calculator 1h 30m",
        "PM\n0580/31 Mathematics (Core) Paper 3 Calculator 1h 30m",
    )
    assert_rejected(verdict(body), "sections_disagree")


def test_sections_disagreeing_on_the_date_draft_nothing() -> None:
    body = edited(
        "0580/31 Mathematics (Core) Paper 3 Calculator 1h 30m Wed 5 May AM",
        "0580/31 Mathematics (Core) Paper 3 Calculator 1h 30m Thu 6 May AM",
    )
    assert_rejected(verdict(body), "sections_disagree")


def test_sections_disagreeing_on_duration_draft_nothing() -> None:
    body = edited(
        "0606/13 Additional Mathematics Paper 1 Non-calculator 2h Tue",
        "0606/13 Additional Mathematics Paper 1 Non-calculator 1h 45m Tue",
    )
    assert_rejected(verdict(body), "sections_disagree")


def test_component_in_one_section_only_drafts_nothing() -> None:
    body = edited("0606/23 Additional Mathematics Paper 2 Calculator 2h\n", "")
    assert_rejected(verdict(body), "sections_disagree")


@pytest.mark.parametrize("heading", ["Timetable by syllabus", "Timetable by week"])
def test_missing_section_drafts_nothing(heading: str) -> None:
    body = text("1").replace(heading, "Notes")
    assert_rejected(verdict(body), "section_missing")


def test_duplicate_component_drafts_nothing() -> None:
    line = "0606/13 Additional Mathematics Paper 1 Non-calculator 2h Tue 18 May AM"
    body = edited(
        line, f"{line}\n0606/13 Additional Mathematics Paper 1 Non-calculator 2h Wed 19 May AM"
    )
    assert_rejected(verdict(body), "duplicate_component")


def test_duplicate_in_the_weekly_section_only_drafts_nothing() -> None:
    line = "Tuesday 18 May 2027\nAM\n0606/13 Additional Mathematics Paper 1 Non-calculator 2h"
    body = edited(line, f"{line}\nWednesday 19 May 2027\nAM\n0606/13 Additional Mathematics 2h")
    assert_rejected(verdict(body), "duplicate_component")


def test_am_pm_does_not_carry_over_to_a_new_day() -> None:
    old = "Friday 7 May 2027\nAM\n0625/33"
    body = edited(old, "Friday 7 May 2027\n0625/33")
    assert_rejected(verdict(body), "unreadable_row")


def test_a_repeated_identical_line_is_not_a_second_date() -> None:
    line = "0606/13 Additional Mathematics Paper 1 Non-calculator 2h Tue 18 May AM"
    assert verdict(edited(line, f"{line}\n{line}")).reasons == ()


def test_unknown_variant_drafts_nothing() -> None:
    body = text("1").replace("0606/23 ", "0606/51 ")
    assert_rejected(verdict(body), "unknown_variant")


def test_date_outside_the_session_window_drafts_nothing() -> None:
    body = text("1")
    weekly = "0625/13 Physics Multiple Choice (Core) 45m"
    old = f"{weekly} Wed 9 Jun AM"
    assert old in body
    body = body.replace(old, f"{weekly} Mon 5 Jul AM").replace(f"{weekly}\n", "", 1)
    body = body.rstrip("\n") + f"\nMonday 5 July 2027\nAM\n{weekly}\n"
    assert_rejected(verdict(body), "outside_session_window")


def test_unreadable_supported_row_drafts_nothing() -> None:
    body = edited("Tue 18 May AM", "Tue 18 May (see notice)")
    assert_rejected(verdict(body), "unreadable_row")


def test_impossible_date_drafts_nothing() -> None:
    body = edited("Wed 28 Apr AM", "Wed 31 Apr AM")
    assert_rejected(verdict(body), "bad_date")


def test_no_supported_rows_drafts_nothing() -> None:
    body = "\f".join(
        "\n".join(
            line for line in page.splitlines() if not line.startswith(("0580", "0606", "0625"))
        )
        for page in text("1").split("\f")
    )
    assert_rejected(verdict(body), "no_supported_rows")


# --- zones, past sessions ----------------------------------------------------


def test_zone_differences_are_listed_not_corrected() -> None:
    rows = {
        "1": [TimetableRow("0580", 1, "11", date(2027, 4, 28), "AM", 90)],
        "uk": [TimetableRow("0580", 1, "11", date(2027, 4, 29), "AM", 90)],
        "2": [TimetableRow("0580", 1, "11", date(2027, 4, 28), "AM", 90)],
    }
    [line] = zone_differences(rows)
    assert "0580/11" in line and "2027-04-28" in line and "2027-04-29" in line
    assert zone_differences({"1": rows["1"], "2": rows["2"]}) == []


def test_past_sessions_are_past() -> None:
    june = link("1")
    assert not is_past(june, date(2027, 6, 30))
    assert is_past(june, date(2027, 7, 1))


# --- index page -------------------------------------------------------------


def _anchor(href: str, extra: str = "") -> str:
    return f'<a href="{href}"{extra}>Timetable</a>'


def test_index_links_are_found_with_session_and_zone() -> None:
    html = "".join(
        [
            _anchor("/Images/766278-june-2027-zone-1-timetable.pdf"),
            _anchor("/Images/766280-june-2027-zone-3-uk-timetable.pdf"),
            _anchor(f"{INDEX_HOST}/Images/700001-november-2026-zone-6-timetable.pdf"),
            _anchor("/Images/700002-march-2027-zone-4-timetable.pdf"),
            _anchor("/Images/766278-june-2027-zone-1-timetable.pdf"),
            _anchor("/Images/123-june-2027-checkpoint-timetable.pdf"),
            _anchor("/Images/124-june-2027-pls-timetable.pdf"),
        ]
    ).encode()
    assert find_timetables(html) == [
        TimetableLink(
            f"{INDEX_HOST}/Images/766278-june-2027-zone-1-timetable.pdf",
            SessionMonth.may_june,
            2027,
            "1",
        ),
        TimetableLink(
            f"{INDEX_HOST}/Images/766280-june-2027-zone-3-uk-timetable.pdf",
            SessionMonth.may_june,
            2027,
            "uk",
        ),
        TimetableLink(
            f"{INDEX_HOST}/Images/700001-november-2026-zone-6-timetable.pdf",
            SessionMonth.oct_nov,
            2026,
            "6",
        ),
        TimetableLink(
            f"{INDEX_HOST}/Images/700002-march-2027-zone-4-timetable.pdf",
            SessionMonth.feb_mar,
            2027,
            "4",
        ),
    ]


@pytest.mark.parametrize(
    "html",
    [
        _anchor("https://evil.example/Images/1-june-2027-zone-1-timetable.pdf"),
        _anchor("//evil.example/Images/1-june-2027-zone-1-timetable.pdf"),
        _anchor("http://www.cambridgeinternational.org/Images/1-june-2027-zone-1-timetable.pdf"),
        _anchor(
            "https://www.cambridgeinternational.org.evil.example/Images/1-june-2027-zone-1-timetable.pdf"
        ),
        _anchor("https://u@www.cambridgeinternational.org/Images/1-june-2027-zone-1-timetable.pdf"),
        _anchor(
            "https://www.cambridgeinternational.org:8443/Images/1-june-2027-zone-1-timetable.pdf"
        ),
        _anchor("/Images/1-june-2027-zone-1-timetable.pdf?x=1"),
        _anchor("/Images/1-june-2027-zone-1-timetable.pdf#p2"),
        _anchor("/Images/1-june-2027-zone-7-timetable.pdf"),
        _anchor("/Images/1-june-2027-zone-1-uk-timetable.pdf"),
        _anchor("/other/Images/1-june-2027-zone-1-timetable.pdf"),
        _anchor("/Images/1-june-2027-zone-1-timetable.pdf", " hidden"),
        _anchor("/Images/1-june-2027-zone-1-timetable.pdf", ' aria-hidden="true"'),
        _anchor("/Images/1-june-2027-zone-1-timetable.pdf", ' style="display: none"'),
        "<!-- " + _anchor("/Images/1-june-2027-zone-1-timetable.pdf") + " -->",
        "<template>" + _anchor("/Images/1-june-2027-zone-1-timetable.pdf") + "</template>",
    ],
)
def test_hidden_or_off_host_link_is_ignored(html: str) -> None:
    assert find_timetables(html.encode()) == []


def test_index_redesign_finds_no_links() -> None:
    html = b"<html><body><a href='/exam-timetables/june-2027'>June 2027</a></body></html>"
    assert find_timetables(html) == []


# --- sandbox ----------------------------------------------------------------


def test_extract_and_parse_is_a_sandbox_target() -> None:
    assert EXTRACT_AND_PARSE_TARGET == "lemely.io.timetable_pdf.extract_and_parse"
    assert callable(sandbox._resolve(EXTRACT_AND_PARSE_TARGET))


def test_extract_and_parse_reads_page_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from lemely.io import timetable_pdf

    class Page:
        def __init__(self, body: str) -> None:
            self.body = body

        def extract_text(self) -> str:
            return self.body

    class Doc:
        def __init__(self) -> None:
            self.pages = [Page(t) for t in text("1").split("\f")]

        def __enter__(self) -> Doc:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr("pdfplumber.open", lambda _stream: Doc())
    parsed = timetable_pdf.extract_and_parse(b"%PDF-")
    assert parsed == parse_timetable(pages(text("1")))
