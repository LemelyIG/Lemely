"""The grade-boundary import files must pass the admin console's own preview.

The files are the console's "import" input for the ``grade_boundaries`` dataset: the
sessions the automated ingest cannot verify (November 2022, the March series of 2023 to
2025), every 2026 series, all of 5070, and every published 0610 and 0620 series from 2016.
Each row was read from the official Cambridge document for its session; ``sourceUrl`` names
the copy that was read, and ``reference/grade_boundaries/sources/<code>.json`` records its
sha256.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from typing import cast

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.io.threshold_pdf import parse_threshold_pdf
from lemely.reference_admin.imports import preview_import
from lemely.runtime.config import DatabaseSettings

import_all_models()

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "reference" / "grade_boundaries"
FIXTURES = Path(__file__).parent / "fixtures"
SUBJECTS = ("0580", "0610", "0620", "0625", "5070")

type Row = dict[str, object]

#: The sessions the CAIE files must hold, with the reason each is there.
CAIE_SESSIONS = {
    (2022, "oct_nov"),
    (2023, "feb_mar"),
    (2024, "feb_mar"),
    (2025, "feb_mar"),
    (2026, "feb_mar"),
    (2026, "may_june"),
}
#: 0610 holds every series from March 2016 to June 2026, read from the official documents,
#: because the automated ingest does not cover it and its window widens to 2016. June 2020
#: has no thresholds (exams cancelled); November 2026 is not published yet.
EXTRA_0610_SESSIONS = {
    (year, month)
    for year in range(2016, 2026)
    for month in ("feb_mar", "may_june", "oct_nov")
    if (year, month) != (2020, "may_june")
} - CAIE_SESSIONS
EXPECTED_CAIE_SESSIONS = {
    "0580": CAIE_SESSIONS,
    "0610": CAIE_SESSIONS | EXTRA_0610_SESSIONS,
    "0625": CAIE_SESSIONS,
}
#: 5070 sits no March series, and June 2020 was never held, so Cambridge published no
#: thresholds for it.
O_LEVEL_SESSIONS = {
    (year, month)
    for year in range(2019, 2026)
    for month in ("may_june", "oct_nov")
    if (year, month) != (2020, "may_june")
} | {(2026, "may_june")}


def _rows(code: str) -> list[Row]:
    rows = json.loads((DIRECTORY / f"{code}.json").read_text(encoding="utf-8"))
    assert isinstance(rows, list)
    return cast("list[Row]", rows)


def _sessions(rows: list[Row]) -> set[tuple[object, object]]:
    return {(r["sessionYear"], r["sessionMonth"]) for r in rows}


@pytest.mark.parametrize("code", SUBJECTS)
def test_every_row_belongs_to_its_file_and_is_read_from_a_document(code: str) -> None:
    rows = _rows(code)
    assert rows
    for row in rows:
        assert row["subjectCode"] == code
        assert row["board"] == "caie"
        assert str(row["sourceUrl"]).startswith("https://")
        if row["kind"] == "component":
            assert row["verified"] is True
        else:
            assert row["kind"] == "option"
            assert row["parseIncomplete"] is False


@pytest.mark.parametrize("code", ["0580", "0610", "0625"])
def test_the_igcse_files_hold_the_unverified_and_2026_sessions(code: str) -> None:
    rows = _rows(code)
    assert _sessions(rows) == EXPECTED_CAIE_SESSIONS[code]
    for session in EXPECTED_CAIE_SESSIONS[code]:
        kinds = {r["kind"] for r in rows if (r["sessionYear"], r["sessionMonth"]) == session}
        assert kinds == {"component", "option"}, session


#: The twelve options a May/June or Oct/Nov 0610 document prints before 2026.
_0610_OPTIONS = {"BX", "BY", "BZ", "CX", "CY", "CZ", "FX", "FY", "FZ", "GX", "GY", "GZ"}
#: Options a document leaves out of its table: no candidates sat that combination.
_0610_NOT_PRINTED = {
    (2020, "oct_nov"): {"FX"},
    (2021, "may_june"): {"FZ"},
    (2023, "may_june"): {"FZ"},
    (2024, "may_june"): {"FZ"},
}


def test_0610_sessions_hold_every_component_and_option_the_document_prints() -> None:
    """Every 0610 series before 2026 holds its full component and option tables.

    May/June and Oct/Nov print papers 1 to 6 in variants 1 to 3; March prints variant 2 only.
    """
    rows = _rows("0610")
    for session in EXPECTED_CAIE_SESSIONS["0610"]:
        if session[0] >= 2026:
            continue  # 2026 tables name options by their components; checked against the fixture
        in_session = [r for r in rows if (r["sessionYear"], r["sessionMonth"]) == session]
        components = {
            (r["paperNumber"], r["paperVariant"]) for r in in_session if r["kind"] == "component"
        }
        options = {r["optionCode"] for r in in_session if r["kind"] == "option"}
        if session[1] == "feb_mar":
            assert {(p, 2) for p in range(1, 7)} <= components, session
            assert options == {"BY", "CY", "FY", "GY"}, session
            continue
        assert {(p, v) for p in range(1, 7) for v in (1, 2, 3)} <= components, session
        expected = _0610_OPTIONS - _0610_NOT_PRINTED.get(session, set())
        assert options - {"P1"} == expected, session


def test_0610_component_50_always_has_its_p1_option() -> None:
    """The parser drops the P1 row (its code has a digit); it is entered by hand, never lost."""
    rows = _rows("0610")
    for session in EXPECTED_CAIE_SESSIONS["0610"]:
        if session[0] >= 2026:
            continue
        in_session = [r for r in rows if (r["sessionYear"], r["sessionMonth"]) == session]
        has_50 = any(
            r["kind"] == "component" and r["paperNumber"] == 5 and r["paperVariant"] == 0
            for r in in_session
        )
        p1 = [r for r in in_session if r["kind"] == "option" and r["optionCode"] == "P1"]
        assert has_50 == bool(p1), session
        for row in p1:
            assert row["componentNumbers"] == [50]
            assert row["maxMarkAfterWeighting"] == 90


def test_0610_every_series_names_its_source_document_with_a_checksum() -> None:
    """Each series' ``sourceUrl`` appears in the provenance manifest with the sha256 read."""
    manifest = json.loads((DIRECTORY / "sources" / "0610.json").read_text(encoding="utf-8"))
    documents = {(d["sessionYear"], d["sessionMonth"]): d for d in manifest["documents"]}
    rows = _rows("0610")
    assert set(documents) == _sessions(rows)
    for row in rows:
        document = documents[(row["sessionYear"], row["sessionMonth"])]
        assert row["sourceUrl"] == document["sourceUrl"]
        assert len(document["sha256"]) == 64


#: 0620 holds every series from 2016 to the latest published: Feb/Mar, May/June and Oct/Nov,
#: except June 2020 (exams cancelled, no document) and November 2026 (results not yet out).
SESSIONS_0620 = {
    (year, month)
    for year in range(2016, 2027)
    for month in ("feb_mar", "may_june", "oct_nov")
    if (year, month) not in {(2020, "may_june"), (2026, "oct_nov")}
}
#: The private-candidate route (component 50, option P1) that the threshold parser drops;
#: these rows were read from the printed table.
P1_SESSIONS_0620 = {(2022, "may_june"), (2022, "oct_nov"), (2023, "may_june")}
SOURCES = DIRECTORY / "sources"


def test_0620_holds_every_published_session_from_2016() -> None:
    rows = _rows("0620")
    assert _sessions(rows) == SESSIONS_0620
    for session in SESSIONS_0620:
        kinds = {r["kind"] for r in rows if (r["sessionYear"], r["sessionMonth"]) == session}
        assert kinds == {"component", "option"}, session


def test_0620_every_option_is_built_from_components_of_its_own_session() -> None:
    rows = _rows("0620")
    for session in SESSIONS_0620:
        in_session = [r for r in rows if (r["sessionYear"], r["sessionMonth"]) == session]
        components = {
            cast("int", r["paperNumber"]) * 10 + cast("int", r["paperVariant"])
            for r in in_session
            if r["kind"] == "component"
        }
        for r in in_session:
            if r["kind"] == "option":
                assert set(cast("list[int]", r["componentNumbers"])) <= components, (session, r)


def test_0620_keeps_the_p1_option_the_parser_drops() -> None:
    rows = _rows("0620")
    for session in P1_SESSIONS_0620:
        [p1] = [
            r
            for r in rows
            if (r["sessionYear"], r["sessionMonth"]) == session and r.get("optionCode") == "P1"
        ]
        assert p1["componentNumbers"] == [50]
        assert p1["maxMarkAfterWeighting"] == 90
        assert set(cast("dict[str, int]", p1["thresholds"])) == {
            "A*",
            "A",
            "B",
            "C",
            "D",
            "E",
            "F",
            "G",
        }
        assert any(
            r["kind"] == "component"
            and (r["sessionYear"], r["sessionMonth"]) == session
            and (r["paperNumber"], r["paperVariant"]) == (5, 0)
            for r in rows
        ), session


def test_0620_cites_one_hashed_document_per_session() -> None:
    manifest = json.loads((SOURCES / "0620.json").read_text(encoding="utf-8"))
    documents = manifest["documents"]
    by_session = {(d["sessionYear"], d["sessionMonth"]): d for d in documents}
    assert len(by_session) == len(documents)
    assert set(by_session) == SESSIONS_0620
    for document in documents:
        assert len(document["sha256"]) == 64
        assert str(document["sourceUrl"]).startswith("https://")
    for row in _rows("0620"):
        assert (
            row["sourceUrl"] == by_session[(row["sessionYear"], row["sessionMonth"])]["sourceUrl"]
        )


def test_0620_june_2020_is_a_documented_exception() -> None:
    body = json.loads((ROOT / "corpus" / "coverage-exceptions.json").read_text(encoding="utf-8"))
    entries = [
        e
        for e in body["grade_boundary_exceptions"]
        if (e["subjectCode"], e["sessionYear"], e["sessionMonth"]) == ("0620", 2020, "may_june")
    ]
    assert len(entries) == 1
    assert entries[0]["status"] == "NOT_PUBLISHED"
    assert entries[0]["reason"]


def test_5070_holds_every_session_cambridge_published() -> None:
    assert _sessions(_rows("5070")) == O_LEVEL_SESSIONS


def test_5070_offers_no_grade_below_e() -> None:
    """O Level Chemistry is graded A* to E: an F or G would be a grade it does not award."""
    for row in _rows("5070"):
        thresholds = cast("dict[str, int]", row["thresholds"])
        assert set(thresholds) <= {"A*", "A", "B", "C", "D", "E"}


def test_june_2020_has_no_rows_anywhere() -> None:
    """No grade thresholds were published for June 2020, so no file may invent them."""
    for code in SUBJECTS:
        assert (2020, "may_june") not in _sessions(_rows(code))


def test_a_2026_session_matches_the_document_it_was_read_from() -> None:
    """Re-read the committed June 2026 fixture and compare it with the 2026 rows."""
    for code, fixture in (("0580", "0580_s26_gt.pdf"), ("0610", "0610_s26_gt.pdf")):
        components, options = parse_threshold_pdf((FIXTURES / fixture).read_bytes())
        rows = [
            r for r in _rows(code) if (r["sessionYear"], r["sessionMonth"]) == (2026, "may_june")
        ]
        by_component = {
            (r["paperNumber"], r["paperVariant"]): r for r in rows if r["kind"] == "component"
        }
        by_option = {r["optionCode"]: r for r in rows if r["kind"] == "option"}
        assert len(by_component) == len(components)
        assert len(by_option) == len(options)
        for c in components:
            row = by_component[(c.paper_number, c.paper_variant)]
            assert row["thresholds"] == c.thresholds
            assert row["maxMark"] == c.max_mark
        for o in options:
            row = by_option[o.option_code]
            assert row["thresholds"] == o.thresholds
            assert row["componentNumbers"] == o.component_numbers
            assert row["maxMarkAfterWeighting"] == o.max_mark_after_weighting


def test_no_row_key_appears_twice_in_a_file() -> None:
    for code in SUBJECTS:
        keys = Counter(
            (
                r["kind"],
                r["sessionYear"],
                r["sessionMonth"],
                r.get("paperNumber"),
                r.get("paperVariant"),
                r.get("optionCode"),
            )
            for r in _rows(code)
        )
        assert [k for k, n in keys.items() if n > 1] == [], code


@pytest.fixture
def session() -> Iterator[Session]:
    base_url = DatabaseSettings().url
    try:
        probe = create_engine(make_url(base_url).set(database="postgres"))
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    dbname = f"lemely_gb_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        with sessionmaker(bind=engine, expire_on_commit=False)() as s:
            yield s
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.mark.parametrize("code", SUBJECTS)
def test_preview_import_has_no_blocking_issues(session: Session, code: str) -> None:
    path = DIRECTORY / f"{code}.json"
    preview = preview_import(
        session, dataset="grade_boundaries", format="json", content=path.read_text(encoding="utf-8")
    )
    assert [i for i in preview.issues if i.level == "error"] == []
    assert preview.counts == {"added": len(_rows(code)), "changed": 0, "unchanged": 0}


def test_0610_thresholds_fall_grade_by_grade_and_letter_options_weigh_200() -> None:
    """A value typo that breaks the grade order, or a wrong option ceiling, fails here."""
    order = ("A*", "A", "B", "C", "D", "E", "F", "G")
    for row in _rows("0610"):
        thresholds = cast("dict[str, int]", row["thresholds"])
        present = [g for g in order if g in thresholds]
        assert present == list(order[order.index(present[0]) :]), row
        marks = [thresholds[g] for g in present]
        assert all(a > b for a, b in pairwise(marks)), row
        if row["kind"] == "option" and str(row["optionCode"]).isalpha():
            assert row["maxMarkAfterWeighting"] == 200, row
        if row["kind"] == "component" and row["paperNumber"] in (1, 3):
            assert set(thresholds) == {"C", "D", "E", "F", "G"}, row


def test_0610_june_2020_is_a_documented_exception() -> None:
    body = json.loads((ROOT / "corpus" / "coverage-exceptions.json").read_text(encoding="utf-8"))
    entries = [
        e
        for e in body["grade_boundary_exceptions"]
        if (e["subjectCode"], e["sessionYear"], e["sessionMonth"]) == ("0610", 2020, "may_june")
    ]
    assert len(entries) == 1
    assert entries[0]["status"] == "NOT_PUBLISHED"
