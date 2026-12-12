"""The 0625 Physics catalogue import file must pass the admin console's own preview.

0625 is a live subject seeded by migration 0024, so this file updates it rather
than adding it: it stays ``active: true`` (shipping ``false`` would switch
Physics off on import), papers 5 and 6 stay ``practical`` as seeded, and the
topic keywords are the seeded ones, which were tuned against the real 0625 bank.
"""

from __future__ import annotations

import importlib.util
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
from lemely.db.models.academic import Subject
from lemely.db.models.catalogue import SubjectTopic, SyllabusPaper
from lemely.db.models.enums import ExamBoard, PaperTier, QualificationLevel
from lemely.io.det.profiles import get_profile
from lemely.reference_admin.imports import preview_import
from lemely.runtime.config import DatabaseSettings

import_all_models()

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "reference" / "catalogue" / "0625.json"
SEED = ROOT / "lemely" / "db" / "migrations" / "versions" / "0024_reference_catalogue.py"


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
    assert subject["code"] == "0625"
    assert subject["board"] == "caie"
    assert subject["active"] is True
    assert subject["qualificationLevel"] == "igcse"
    assert subject["syllabusVersion"]
    assert subject["sourceUrl"].startswith("https://www.cambridgeinternational.org/")


def test_papers_match_profile_and_keep_the_seeded_practical_flags() -> None:
    papers = _of("paper")
    numbers = {p["paperNumber"] for p in papers}
    # The profile also knows the old split Alternative to Practical numbers 61 and 62.
    profile_numbers = set(get_profile("0625").paper_type_by_number)
    assert numbers == {1, 2, 3, 4, 5, 6} <= profile_numbers
    assert {p["paperNumber"] for p in papers if p["practical"]} == {5, 6}
    assert all(p["subjectCode"] == "0625" and p["durationMinutes"] > 0 for p in papers)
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
    assert {c for c in codes if "." not in c} == {str(n) for n in range(1, 7)}
    code_set = set(codes)
    parents = {t["parentCode"] for t in topics if t["parentCode"] is not None}
    assert parents <= code_set
    for t in topics:
        if "." in t["code"]:
            assert t["parentCode"] == t["code"].split(".")[0]
        else:
            assert t["parentCode"] is None
        assert t["subjectCode"] == "0625"
    for t in topics:
        if t["code"] not in parents:
            assert t["keywords"], t["code"]
            assert t["strong"], t["code"]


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
    dbname = f"lemely_cat0625_{uuid.uuid4().hex[:12]}"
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


def _seed_live_0625(session: Session) -> None:
    """Load 0625 as migration 0024 seeded it: the state this file updates."""
    spec = importlib.util.spec_from_file_location("seed_0024", SEED)
    assert spec is not None and spec.loader is not None
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    (subject,) = [s for s in seed.SUBJECTS if s["code"] == "0625"]
    session.add(
        Subject(
            code="0625",
            name=subject["name"],
            board=ExamBoard.caie,
            active=True,
            qualification_level=QualificationLevel.igcse,
            syllabus_version=subject["syllabus_version"],
            source_url=subject["source_url"],
        )
    )
    session.flush()
    for p in seed.PAPERS:
        if p["subject_code"] != "0625":
            continue
        session.add(
            SyllabusPaper(
                board=ExamBoard.caie,
                subject_code="0625",
                paper_number=p["paper_number"],
                name=p["name"],
                tier=None if p["tier"] is None else PaperTier(p["tier"]),
                duration_minutes=p["duration_minutes"],
                total_marks=p["total_marks"],
                practical=p["practical"],
                source_document=p["source_document"],
                source_url=p["source_url"],
                syllabus_version=p["syllabus_version"],
            )
        )
    ids: dict[str, uuid.UUID] = {}
    for code, name, parent, strong, keywords in seed.TOPICS["0625"]:
        topic = SubjectTopic(
            board=ExamBoard.caie,
            subject_code="0625",
            parent_id=None if parent is None else ids[parent],
            code=code,
            name=name,
            strong=strong,
            keywords=keywords,
        )
        session.add(topic)
        session.flush()
        ids[code] = topic.id
    session.commit()


def test_preview_against_the_live_seed_changes_only_what_the_syllabus_changed(
    session: Session,
) -> None:
    _seed_live_0625(session)
    preview = preview_import(
        session, dataset="catalogue", format="json", content=FILE.read_text(encoding="utf-8")
    )
    assert [i for i in preview.issues if i.level == "error"] == []
    changed = sorted(
        (r.payload["kind"], r.payload.get("code") or r.payload.get("paperNumber"))
        for r in preview.rows
        if r.status != "unchanged"
    )
    # 2023-2025 -> 2026-2028 syllabus provenance on the subject and its six papers, and the
    # one topic the new syllabus renames. Nothing is added; keywords are untouched.
    assert changed == sorted(
        [("subject", "0625"), ("topic", "6.1")] + [("paper", n) for n in range(1, 7)]
    )
    assert preview.counts == {"added": 0, "changed": 8, "unchanged": len(_rows()) - 8}
