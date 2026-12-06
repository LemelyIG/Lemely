"""The 0610 Biology catalogue import file must pass the admin console's own preview."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import NotRequired, TypedDict, cast

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.io.det.profiles import get_profile
from lemely.reference_admin.imports import preview_import
from lemely.runtime.config import DatabaseSettings

import_all_models()

FILE = Path(__file__).resolve().parents[1] / "reference" / "catalogue" / "0610.json"


class Row(TypedDict):
    kind: str
    code: NotRequired[str]
    board: NotRequired[str]
    active: NotRequired[bool]
    qualificationLevel: NotRequired[str]
    syllabusVersion: NotRequired[str]
    sourceUrl: NotRequired[str]
    subjectCode: NotRequired[str]
    paperNumber: NotRequired[int]
    tier: NotRequired[str | None]
    durationMinutes: NotRequired[int]
    practical: NotRequired[bool]
    parentCode: NotRequired[str | None]
    strong: NotRequired[list[str]]
    keywords: NotRequired[list[str]]


def _rows() -> list[Row]:
    rows = json.loads(FILE.read_text(encoding="utf-8"))
    assert isinstance(rows, list)
    return cast("list[Row]", rows)


def _of(kind: str) -> list[Row]:
    return [r for r in _rows() if r["kind"] == kind]


def test_subject_row() -> None:
    (subject,) = _of("subject")
    assert subject["code"] == "0610"
    assert subject["board"] == "caie"
    assert subject["active"] is False
    assert subject["qualificationLevel"] == "igcse"
    assert subject["syllabusVersion"]
    assert subject["sourceUrl"].startswith("https://www.cambridgeinternational.org/")


def test_papers_match_profile_and_practical_only_p5() -> None:
    papers = _of("paper")
    numbers = {p["paperNumber"] for p in papers}
    profile_numbers = set(get_profile("0610").paper_type_by_number) or {1, 2, 3, 4, 5, 6}
    assert numbers == profile_numbers == {1, 2, 3, 4, 5, 6}
    assert {p["paperNumber"] for p in papers if p["practical"]} == {5}
    assert all(p["subjectCode"] == "0610" and p["durationMinutes"] > 0 for p in papers)
    by_number = {p["paperNumber"]: p for p in papers}
    assert [by_number[n]["tier"] for n in range(1, 7)] == [
        "core",
        "extended",
        "core",
        "extended",
        None,
        None,
    ]


def test_topic_tree_is_closed_and_leaves_have_keywords() -> None:
    topics = _of("topic")
    codes = [t["code"] for t in topics]
    assert not [c for c, n in Counter(codes).items() if n > 1]
    assert {c for c in codes if "." not in c} == {str(n) for n in range(1, 22)}
    code_set = set(codes)
    parents = {t["parentCode"] for t in topics if t["parentCode"] is not None}
    assert parents <= code_set
    for t in topics:
        if "." in t["code"]:
            assert t["parentCode"] == t["code"].split(".")[0]
        else:
            assert t["parentCode"] is None
        assert t["subjectCode"] == "0610"
    for t in topics:
        if t["code"] not in parents:
            assert 3 <= len(t["keywords"]) <= 8, t["code"]
            assert 2 <= len(t["strong"]) <= 4, t["code"]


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
    dbname = f"lemely_cat0610_{uuid.uuid4().hex[:12]}"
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


def test_preview_import_has_no_blocking_issues(session: Session) -> None:
    preview = preview_import(
        session, dataset="catalogue", format="json", content=FILE.read_text(encoding="utf-8")
    )
    assert [i for i in preview.issues if i.level == "error"] == []
    assert preview.counts == {"added": len(_rows()), "changed": 0, "unchanged": 0}
