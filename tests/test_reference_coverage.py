"""Coverage of the reference datasets: every cell state, on both sides of each D15 date."""

# ruff: noqa: F401, F811
from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin import coverage as coverage_module
from lemely.reference_admin.coverage import (
    Cell,
    Coverage,
    compute_coverage,
    coverage_figures,
    expected_from,
    session_code,
)
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.types import DatasetId
from tests.reference_admin_db import admin, engine, sm

LATE = date(2026, 12, 1)
MONTHS = ("feb_mar", "may_june", "oct_nov")


def _exec(sm: sessionmaker[Session], sql: str, **params: Any) -> None:
    with sm.begin() as s:
        s.execute(sa.text(sql), params)


def _syllabus(sm: sessionmaker[Session], number: int, *, subject: str = "0606") -> None:
    _exec(
        sm,
        "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, duration_minutes, "
        "total_marks, practical, source_document, source_url, syllabus_version) VALUES "
        "('caie', :c, :n, 'P', 60, 80, false, 'd', 'https://x.example/d', '2025')",
        c=subject,
        n=number,
    )


def _paper(
    sm: sessionmaker[Session],
    number: int,
    variant: int,
    *,
    month: str = "may_june",
    year: int | None = 2024,
) -> None:
    _exec(
        sm,
        "INSERT INTO papers (board, subject_code, session_month, session_year, paper_number, "
        "paper_variant) VALUES ('caie', '0606', :m, :y, :n, :v)",
        m=month,
        y=year,
        n=number,
        v=variant,
    )


def _threshold(
    sm: sessionmaker[Session],
    number: int,
    variant: int,
    *,
    month: str = "may_june",
    year: int = 2024,
    board: str = "caie",
) -> None:
    _exec(
        sm,
        "INSERT INTO component_thresholds (board, subject_code, session_month, session_year, "
        "paper_number, paper_variant, max_mark, thresholds, verified, source_url) VALUES "
        "(:b, '0606', :m, :y, :n, :v, 80, '{\"A\": 50}', false, 'https://x.example/g')",
        b=board,
        m=month,
        y=year,
        n=number,
        v=variant,
    )


def _date(
    sm: sessionmaker[Session],
    number: int,
    variant: str,
    *,
    month: str = "may_june",
    year: int = 2024,
    zone: str = "3",
) -> None:
    _exec(
        sm,
        "INSERT INTO exam_dates (subject_code, session_month, session_year, paper_number, "
        "paper_variant, zone, exam_date, source) VALUES "
        "('0606', :m, :y, :n, :v, :z, '2024-05-02', 's')",
        m=month,
        y=year,
        n=number,
        v=variant,
        z=zone,
    )


def _draft(
    sm: sessionmaker[Session],
    dataset: str,
    payload: dict[str, Any],
    *,
    op: str = "upsert",
    status: str = "pending",
) -> None:
    from lemely.reference_admin.canonical import canonical_json

    _exec(
        sm,
        "INSERT INTO reference_drafts (dataset, key_id, natural_key, op, payload, origin, status) "
        "VALUES (:d, :k, CAST(:n AS jsonb), :o, CAST(:p AS jsonb), 'admin', :s)",
        d=dataset,
        k=uuid.uuid4().hex * 2,
        n=canonical_json(payload).decode(),
        o=op,
        p=None if op == "delete" else canonical_json(payload).decode(),
        s=status,
    )


def _component(number: int, variant: int) -> dict[str, Any]:
    return {
        "kind": "component",
        "board": "caie",
        "subjectCode": "0606",
        "sessionMonth": "may_june",
        "sessionYear": 2024,
        "paperNumber": number,
        "paperVariant": variant,
    }


def _coverage(
    sm: sessionmaker[Session], dataset: DatasetId = "grade_boundaries", today: date = LATE
) -> Coverage:
    with sm() as s:
        return compute_coverage(s, dataset, today=today)


def _cell(coverage: Coverage, session: str = "s24", subject: str = "0606") -> Cell:
    [found] = [x for x in coverage.subjects if x.code == subject]
    assert [c.session for c in found.cells] == coverage.sessions
    return next(c for c in found.cells if c.session == session)


def test_sessions_are_the_window_from_2019_to_this_year(sm: sessionmaker[Session]) -> None:
    for dataset in ("grade_boundaries", "mark_schemes", "corpus_files"):
        sessions = _coverage(sm, dataset, today=date(2026, 1, 1)).sessions  # type: ignore[arg-type]
        assert len(sessions) == 24
        assert sessions[:3] == ["m19", "s19", "w19"]
        assert sessions[-3:] == ["m26", "s26", "w26"]
    assert session_code("oct_nov", 2007) == "w07"


def test_exam_dates_keep_the_five_year_look_back(sm: sessionmaker[Session]) -> None:
    sessions = _coverage(sm, "exam_dates", today=date(2026, 1, 1)).sessions
    assert len(sessions) == 18
    assert sessions[:3] == ["m21", "s21", "w21"]
    assert sessions[-3:] == ["m26", "s26", "w26"]


def test_a_gap_in_2019_to_2021_is_red_not_hidden(sm: sessionmaker[Session]) -> None:
    _syllabus(sm, 1)
    assert _cell(_coverage(sm), "s19") == Cell("s19", "missing", 0, 1)
    assert _cell(_coverage(sm), "s21") == Cell("s21", "missing", 0, 1)
    _threshold(sm, 1, 1, year=2019)
    assert _cell(_coverage(sm), "s19") == Cell("s19", "loaded", 1, 1)


def test_june_2020_grade_boundaries_are_not_expected_of_cambridge(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.core import coverage_window

    _syllabus(sm, 1)
    # Cambridge published none: the grid does not call it a gap.
    assert _cell(_coverage(sm), "s20") == Cell("s20", "not_offered", 0, 0)
    assert _cell(_coverage(sm, "mark_schemes"), "s20").state == "missing"
    assert _cell(_coverage(sm, "corpus_files"), "s20").state == "missing"
    monkeypatch.setattr(coverage_window, "NO_THRESHOLDS", {})
    assert _cell(_coverage(sm), "s20") == Cell("s20", "missing", 0, 1)


def test_a_subject_with_a_later_first_year_has_no_cells_before_it(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.core import coverage_window

    _syllabus(sm, 1)
    _exec(
        sm,
        "INSERT INTO subjects (code, name, board, active) VALUES ('0580', 'Maths', 'caie', true)",
    )
    monkeypatch.setitem(coverage_window.FIRST_YEAR_BY_SUBJECT, "0606", 2023)
    coverage = _coverage(sm)
    # The grid starts where the earliest subject's window does: 0580's, in 2016.
    assert coverage.sessions[0] == "m16"
    assert _cell(coverage, "w22") == Cell("w22", "not_offered", 0, 0)
    assert _cell(coverage, "s23") == Cell("s23", "missing", 0, 1)


def test_science_and_maths_cells_start_in_2016_o_level_chemistry_in_2023_others_in_2019(
    sm: sessionmaker[Session],
) -> None:
    # The real defaults, no monkeypatch: T0.3a (2016) and owner decision 149 (5070 in 2023).
    _syllabus(sm, 1)  # 0606, listed by the fixture
    for code in ("0610", "5070"):
        _exec(
            sm,
            "INSERT INTO subjects (code, name, board, active) VALUES (:c, 'S', 'caie', true)",
            c=code,
        )
        _syllabus(sm, 1, subject=code)
    coverage = _coverage(sm)
    assert coverage.sessions[0] == "m16"
    assert _cell(coverage, "s16", "0610") == Cell("s16", "missing", 0, 1)
    assert _cell(coverage, "s18", "0606") == Cell("s18", "not_offered", 0, 0)
    assert _cell(coverage, "s19", "0606") == Cell("s19", "missing", 0, 1)
    assert _cell(coverage, "m19", "5070") == Cell("m19", "not_offered", 0, 0)
    assert _cell(coverage, "w22", "5070") == Cell("w22", "not_offered", 0, 0)
    assert _cell(coverage, "s23", "5070") == Cell("s23", "missing", 0, 1)


def test_practical_papers_are_never_expected(sm: sessionmaker[Session]) -> None:
    _syllabus(sm, 1)
    _exec(
        sm,
        "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, duration_minutes, "
        "total_marks, practical, source_document, source_url, syllabus_version) VALUES "
        "('caie', '0606', 5, 'Practical', 60, 40, true, 'd', 'https://x.example/d', '2025')",
    )
    _paper(sm, 5, 1)  # a practical paper row the corpus holds
    _threshold(sm, 1, 1)
    assert _cell(_coverage(sm)) == Cell("s24", "loaded", 1, 1)


def test_a_science_practical_test_is_expected_like_any_paper(sm: sessionmaker[Session]) -> None:
    # The IGCSE sciences mark their practical test (T0.3b), so the grid expects it.
    _exec(
        sm,
        "INSERT INTO subjects (code, name, board, active) VALUES ('0620', 'S', 'caie', true)",
    )
    _syllabus(sm, 4, subject="0620")
    _exec(
        sm,
        "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, duration_minutes, "
        "total_marks, practical, source_document, source_url, syllabus_version) VALUES "
        "('caie', '0620', 5, 'Practical Test', 75, 40, true, 'd', 'https://x.example/d', '2025')",
    )
    assert _cell(_coverage(sm), "s24", "0620") == Cell("s24", "missing", 0, 2)


def test_pearson_newest_series_are_not_due_until_the_board_opens_them(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.core import coverage_window

    monkeypatch.setattr(coverage_window, "NOT_PUBLIC_FROM", {"edexcel": (2026, "may_june")})
    _exec(
        sm,
        "INSERT INTO subjects (code, name, board, active) "
        "VALUES ('4MA1', 'Mathematics A', 'edexcel', true)",
    )
    _exec(
        sm,
        "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, duration_minutes, "
        "total_marks, practical, source_document, source_url, syllabus_version) VALUES "
        "('edexcel', '4MA1', 1, 'P', 60, 80, false, 'd', 'https://x.example/d', '2025')",
    )
    assert _cell(_coverage(sm), "s25", "4MA1").state == "missing"
    assert _cell(_coverage(sm), "s26", "4MA1") == Cell("s26", "not_expected", 0, 1)
    monkeypatch.setattr(coverage_window, "NOT_PUBLIC_FROM", {})
    assert _cell(_coverage(sm), "s26", "4MA1").state == "missing"


def test_a_session_the_board_never_published_is_not_offered(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.core import coverage_window

    _syllabus(sm, 1)
    assert _cell(_coverage(sm), "s21").state == "missing"
    monkeypatch.setattr(coverage_window, "NOT_PUBLISHED", frozenset({("0606", "s21", None)}))
    assert _cell(_coverage(sm), "s21") == Cell("s21", "not_offered", 0, 0)


def test_a_paper_no_source_has_is_excepted_not_missing(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.core import coverage_window

    _syllabus(sm, 1)
    _paper(sm, 1, 1)
    _paper(sm, 1, 2)
    _threshold(sm, 1, 2)  # variant 2 is loaded; variant 1 has nothing anywhere
    assert _cell(_coverage(sm)) == Cell("s24", "missing", 1, 2)
    monkeypatch.setattr(coverage_window, "NOT_PUBLISHED", frozenset({("0606", "s24", "11")}))
    assert _cell(_coverage(sm)) == Cell("s24", "loaded", 1, 1)
    # Only that paper: another variant of the same number is still judged.
    monkeypatch.setattr(coverage_window, "NOT_PUBLISHED", frozenset({("0606", "s24", "12")}))
    assert _cell(_coverage(sm)).state == "missing"


def test_a_session_whose_only_paper_is_excepted_is_not_offered(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.core import coverage_window

    _syllabus(sm, 1)
    _paper(sm, 1, 1)
    monkeypatch.setattr(coverage_window, "NOT_PUBLISHED", frozenset({("0606", "s24", "11")}))
    assert _cell(_coverage(sm)) == Cell("s24", "not_offered", 0, 0)


def test_a_switched_off_subject_can_be_judged_as_it_would_be_on(sm: sessionmaker[Session]) -> None:
    _syllabus(sm, 1)
    _exec(sm, "UPDATE subjects SET active = false")
    with sm() as s:
        off = compute_coverage(s, "grade_boundaries", today=LATE)
        on = compute_coverage(s, "grade_boundaries", today=LATE, only="0606", assume_active=True)
    assert {c.state for c in off.subjects[0].cells} == {"not_offered"}
    assert [x.code for x in on.subjects] == ["0606"]
    assert _cell(on, "s24").state == "missing"


@pytest.mark.parametrize(
    ("dataset", "month", "expected"),
    [
        *(
            (d, m, when)
            for d in ("grade_boundaries", "mark_schemes", "corpus_files")
            for m, when in (
                ("feb_mar", date(2025, 6, 1)),
                ("may_june", date(2025, 9, 1)),
                ("oct_nov", date(2026, 2, 1)),
            )
        ),
        ("exam_dates", "feb_mar", date(2024, 9, 1)),
        ("exam_dates", "may_june", date(2024, 12, 1)),
        ("exam_dates", "oct_nov", date(2025, 5, 1)),
    ],
)
def test_each_d15_date_has_two_sides(
    sm: sessionmaker[Session], dataset: DatasetId, month: str, expected: date
) -> None:
    assert expected_from(dataset, month, 2025) == expected
    _paper(sm, 1, 1, month=month, year=2025)
    code = session_code(month, 2025)
    before = expected - timedelta(days=1)
    if before.year >= 2025:
        assert _cell(_coverage(sm, dataset, before), code) == Cell(code, "not_expected", 0, 1)
    else:  # next year's session: a column only once it is expected
        assert code not in _coverage(sm, dataset, before).sessions
    assert _cell(_coverage(sm, dataset, expected), code) == Cell(code, "missing", 0, 1)


def test_not_expected_even_when_complete(sm: sessionmaker[Session]) -> None:
    _paper(sm, 1, 1, year=2025)
    _threshold(sm, 1, 1, year=2025)
    assert _cell(_coverage(sm, today=date(2025, 8, 31)), "s25") == Cell("s25", "not_expected", 1, 1)
    assert _cell(_coverage(sm, today=date(2025, 9, 1)), "s25") == Cell("s25", "loaded", 1, 1)


def test_papers_decide_the_expected_components(sm: sessionmaker[Session]) -> None:
    for number in (1, 2, 3):
        _syllabus(sm, number)
    _paper(sm, 1, 1)
    _paper(sm, 1, 2)
    _paper(sm, 1, 1, year=None)
    _paper(sm, 9, 9, month="specimen")
    _threshold(sm, 1, 1)
    _threshold(sm, 2, 1)  # not an expected component
    assert _cell(_coverage(sm)) == Cell("s24", "missing", 1, 2)
    _threshold(sm, 1, 2)
    assert _cell(_coverage(sm)) == Cell("s24", "loaded", 2, 2)


def test_without_papers_one_row_per_syllabus_paper(sm: sessionmaker[Session]) -> None:
    _syllabus(sm, 1)
    _syllabus(sm, 2)
    _threshold(sm, 1, 1)
    _threshold(sm, 1, 2)
    _threshold(sm, 2, 3, board="edexcel")  # another board's row says nothing about this subject
    assert _cell(_coverage(sm)) == Cell("s24", "missing", 1, 2)
    _threshold(sm, 2, 3)
    assert _cell(_coverage(sm)) == Cell("s24", "loaded", 2, 2)


def test_ready_needs_drafts_for_every_gap(sm: sessionmaker[Session]) -> None:
    for number in (1, 2, 3):
        _paper(sm, number, 1)
    _threshold(sm, 1, 1)
    _draft(sm, "grade_boundaries", _component(2, 1))
    assert _cell(_coverage(sm)) == Cell("s24", "missing", 1, 3)
    _draft(sm, "grade_boundaries", _component(3, 1), op="delete")
    _draft(sm, "grade_boundaries", _component(3, 1), status="discarded")
    _draft(sm, "grade_boundaries", _component(3, 1) | {"kind": "option"})
    _draft(sm, "mark_schemes", _component(3, 1))
    assert _cell(_coverage(sm)) == Cell("s24", "missing", 1, 3)
    _draft(sm, "grade_boundaries", _component(3, 1))
    assert _cell(_coverage(sm)) == Cell("s24", "ready", 1, 3)


def test_exam_dates_match_the_full_variant(sm: sessionmaker[Session]) -> None:
    _paper(sm, 2, 1)
    _paper(sm, 2, 2)
    _date(sm, 2, "21")
    _date(sm, 2, "21", zone="4")
    assert _cell(_coverage(sm, "exam_dates")) == Cell("s24", "missing", 1, 2)
    _draft(
        sm,
        "exam_dates",
        {
            "subjectCode": "0606",
            "sessionMonth": "may_june",
            "sessionYear": 2024,
            "paperNumber": 2,
            "paperVariant": "22",
            "zone": "3",
        },
    )
    assert _cell(_coverage(sm, "exam_dates")) == Cell("s24", "ready", 1, 2)
    _date(sm, 2, "22")
    assert _cell(_coverage(sm, "exam_dates")) == Cell("s24", "loaded", 2, 2)


def test_mark_schemes_and_question_papers_match_their_paper(sm: sessionmaker[Session]) -> None:
    _paper(sm, 1, 1)
    _paper(sm, 1, 2)
    _exec(
        sm,
        "INSERT INTO mark_schemes (paper_id, maximum_mark, parsed_payload, provenance) "
        "SELECT id, 80, '{}', NULL FROM papers WHERE paper_variant = 1",
    )
    _exec(
        sm,
        "INSERT INTO corpus_files (sha256, kind, paper_id, filename, content_type, bytes, origin) "
        "SELECT repeat('a', 64), 'question_paper', id, 'q.pdf', 'application/pdf', 1, 'x' "
        "FROM papers WHERE paper_variant = 2",
    )
    _exec(
        sm,
        "INSERT INTO corpus_files (sha256, kind, paper_id, filename, content_type, bytes, origin) "
        "SELECT repeat('b', 64), 'mark_scheme', id, 'm.pdf', 'application/pdf', 1, 'x' "
        "FROM papers WHERE paper_variant = 1",
    )
    assert _cell(_coverage(sm, "mark_schemes")) == Cell("s24", "missing", 1, 2)
    assert _cell(_coverage(sm, "corpus_files")) == Cell("s24", "missing", 1, 2)
    identity = {k: v for k, v in _component(1, 2).items() if k != "kind"}
    _draft(sm, "mark_schemes", identity)
    assert _cell(_coverage(sm, "mark_schemes")) == Cell("s24", "ready", 1, 2)
    first = identity | {"paperVariant": 1}
    _draft(sm, "corpus_files", {"kind": "mark_scheme", "paper": first})
    _draft(sm, "corpus_files", {"kind": "question_paper", "paper": None})
    assert _cell(_coverage(sm, "corpus_files")) == Cell("s24", "missing", 1, 2)
    _draft(sm, "corpus_files", {"kind": "question_paper", "paper": first})
    assert _cell(_coverage(sm, "corpus_files")) == Cell("s24", "ready", 1, 2)


def test_not_offered(sm: sessionmaker[Session]) -> None:
    # No syllabus papers and no papers.
    assert _cell(_coverage(sm)) == Cell("s24", "not_offered", 0, 0)
    _syllabus(sm, 1)
    assert _cell(_coverage(sm)).state == "missing"
    # Feb/Mar, no papers, no row in any dataset.
    assert _cell(_coverage(sm), "m24") == Cell("m24", "not_offered", 0, 0)
    _exec(sm, "UPDATE subjects SET active = false")
    assert _cell(_coverage(sm)) == Cell("s24", "not_offered", 0, 0)


@pytest.mark.parametrize("sign", ["paper", "component", "option", "date"])
def test_any_row_shows_a_feb_mar_session_is_offered(sm: sessionmaker[Session], sign: str) -> None:
    _syllabus(sm, 1)
    if sign == "paper":
        _paper(sm, 1, 2, month="feb_mar")
    elif sign == "component":
        _threshold(sm, 7, 2, month="feb_mar")
    elif sign == "date":
        _date(sm, 7, "72", month="feb_mar")
    else:
        _exec(
            sm,
            "INSERT INTO option_thresholds (board, subject_code, session_month, session_year, "
            "option_code, component_numbers, thresholds, source_url) VALUES "
            "('caie', '0606', 'feb_mar', 2024, 'AX', '[1]', '{}', 'https://x.example/g')",
        )
    for dataset in ("grade_boundaries", "mark_schemes", "exam_dates", "corpus_files"):
        assert _cell(_coverage(sm, dataset), "m24").state == "missing"  # type: ignore[arg-type]
    assert _cell(_coverage(sm), "m23").state == "not_offered"


def test_catalogue_has_no_coverage(sm: sessionmaker[Session]) -> None:
    with sm() as s, pytest.raises(AdminError) as caught:
        compute_coverage(s, "catalogue", today=LATE)
    assert (caught.value.code, caught.value.status) == ("dataset_unavailable", 404)


def test_figures_count_only_expected_cells(sm: sessionmaker[Session]) -> None:
    assert coverage_figures(_coverage(sm)) == (None, 0)
    for year in (2021, 2022, 2023):
        _paper(sm, 1, 1, year=year)
    _paper(sm, 1, 1, year=2026, month="oct_nov")  # not expected before 1 Feb 2027
    _threshold(sm, 1, 1, year=2021)
    _threshold(sm, 1, 1, year=2022)
    assert coverage_figures(_coverage(sm)) == (66.6, 1)
    _draft(sm, "grade_boundaries", _component(1, 1) | {"sessionYear": 2023})
    assert coverage_figures(_coverage(sm)) == (66.6, 0)
    _threshold(sm, 1, 1, year=2023)
    assert coverage_figures(_coverage(sm)) == (100.0, 0)


@pytest.mark.parametrize(
    ("today", "extra"),
    [
        (date(2025, 8, 31), []),
        (date(2025, 9, 1), ["m26"]),
        (date(2025, 11, 30), ["m26"]),
        (date(2025, 12, 1), ["m26", "s26"]),
    ],
)
def test_next_year_exam_dates_show_once_expected(
    sm: sessionmaker[Session], today: date, extra: list[str]
) -> None:
    sessions = _coverage(sm, "exam_dates", today).sessions
    assert sessions[:3] == ["m20", "s20", "w20"]
    assert [s for s in sessions if s.endswith("26")] == extra
    for dataset in ("grade_boundaries", "mark_schemes", "corpus_files"):
        assert not any(s.endswith("26") for s in _coverage(sm, dataset, today).sessions)


def test_today_is_the_utc_date_in_any_local_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    instant = datetime(2025, 8, 31, 23, 30, tzinfo=UTC)  # already 1 September in Kiritimati
    local = ZoneInfo("Pacific/Kiritimati")

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return instant.astimezone(tz) if tz else instant.astimezone(local).replace(tzinfo=None)

    monkeypatch.setattr(coverage_module, "datetime", _Clock)
    assert coverage_module.today_utc() == date(2025, 8, 31)


def _allow_january(sm: sessionmaker[Session]) -> None:
    """Stands in for migration 0081 (#458), which adds the value; idempotent once it lands."""
    with sm.kw["bind"].connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sa.text("ALTER TYPE sessionmonth ADD VALUE IF NOT EXISTS 'january'"))


def _pearson(sm: sessionmaker[Session]) -> None:
    _allow_january(sm)
    _exec(
        sm,
        "INSERT INTO subjects (code, name, board, active) "
        "VALUES ('4MA1', 'Mathematics A', 'edexcel', true)",
    )
    _exec(
        sm,
        "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, duration_minutes, "
        "total_marks, practical, source_document, source_url, syllabus_version) VALUES "
        "('edexcel', '4MA1', 1, 'P', 60, 80, false, 'd', 'https://x.example/d', '2025')",
    )


def _pearson_january(sm: sessionmaker[Session], year: int, *, threshold: bool = False) -> None:
    _exec(
        sm,
        "INSERT INTO papers (board, subject_code, session_month, session_year, paper_number, "
        "paper_variant) VALUES ('edexcel', '4MA1', 'january', :y, 1, 1)",
        y=year,
    )
    if threshold:
        _threshold(sm, 1, 1, month="january", year=year, board="edexcel")
        _exec(
            sm,
            "UPDATE component_thresholds SET subject_code = '4MA1' WHERE session_month = 'january'",
        )


def test_january_is_a_column_only_when_a_pearson_subject_is_listed(
    sm: sessionmaker[Session],
) -> None:
    assert not [s for s in _coverage(sm).sessions if s.startswith("j")]
    _pearson(sm)
    sessions = _coverage(sm).sessions
    # 4MA1's window starts in 2016 (T0.3a): 11 years of four columns.
    assert len(sessions) == 44
    assert sessions[:4] == ["j16", "m16", "s16", "w16"]
    assert sessions[-4:] == ["j26", "m26", "s26", "w26"]
    assert session_code("january", 2021) == "j21"


def test_a_january_series_a_pearson_subject_sat_is_judged(sm: sessionmaker[Session]) -> None:
    _pearson(sm)
    _pearson_january(sm, 2021)
    coverage = _coverage(sm)
    assert _cell(coverage, "j21", "4MA1") == Cell("j21", "missing", 0, 1)
    # A January nothing was sat in is not a gap, and Cambridge has none at all.
    assert _cell(coverage, "j24", "4MA1") == Cell("j24", "not_offered", 0, 0)
    assert _cell(coverage, "j21", "0606") == Cell("j21", "not_offered", 0, 0)
    _pearson_january(sm, 2022, threshold=True)
    assert _cell(_coverage(sm), "j22", "4MA1") == Cell("j22", "loaded", 1, 1)


def test_exam_dates_and_the_switch_on_check_see_january_too(sm: sessionmaker[Session]) -> None:
    from lemely.reference_admin.coverage import window_gaps

    _pearson(sm)
    _pearson_january(sm, 2021)
    assert "j21" in _coverage(sm, "exam_dates").sessions
    with sm() as s:
        gaps = window_gaps(s, "4MA1", today=LATE)
    assert "j21" in gaps["grade_boundaries"]
