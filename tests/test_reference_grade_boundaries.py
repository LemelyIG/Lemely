"""The grade-boundary import files must pass the admin console's own preview.

The files are the console's "import" input for the ``grade_boundaries`` dataset: the
sessions the automated ingest cannot verify (November 2022, the March series of 2023 to
2025), every 2026 series, and all of 5070. Each row was read from the official Cambridge
document for its session; ``sourceUrl`` names the copy that was read.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Iterator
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
SUBJECTS = ("0580", "0610", "0625", "5070")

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
    assert _sessions(rows) == CAIE_SESSIONS
    for session in CAIE_SESSIONS:
        kinds = {r["kind"] for r in rows if (r["sessionYear"], r["sessionMonth"]) == session}
        assert kinds == {"component", "option"}, session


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
