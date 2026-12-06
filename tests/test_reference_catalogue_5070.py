"""The 5070 O Level Chemistry catalogue import file is valid and consistent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from sqlalchemy.orm import Session, sessionmaker

from lemely.io.det.profiles import get_profile
from lemely.reference_admin.imports import preview_import
from tests.reference_admin_db import engine, sm  # noqa: F401  -- pytest fixtures

FILE = Path(__file__).parent.parent / "reference" / "catalogue" / "5070.json"


def _rows(kind: str) -> list[dict[str, object]]:
    return [r for r in json.loads(FILE.read_text("utf-8")) if r["kind"] == kind]


def test_preview_has_no_blocking_issues(sm: sessionmaker[Session]) -> None:  # noqa: F811
    with sm() as s:
        preview = preview_import(
            s, dataset="catalogue", format="json", content=FILE.read_text("utf-8")
        )
    assert [i for i in preview.issues if i.level != "warning"] == []
    assert preview.rows


def test_subject_row() -> None:
    (subject,) = _rows("subject")
    assert subject["code"] == "5070"
    assert subject["board"] == "caie"
    assert subject["active"] is False
    assert subject["qualificationLevel"] == "o_level"


def test_papers_match_profile() -> None:
    papers = _rows("paper")
    numbers = {p["paperNumber"] for p in papers}
    assert numbers == {1, 2, 3, 4}
    assert numbers <= set(get_profile("5070").paper_type_by_number)
    assert {p["paperNumber"] for p in papers if p["practical"]} == {3}
    assert all(p["tier"] is None for p in papers)
    assert {p["paperNumber"]: (p["durationMinutes"], p["totalMarks"]) for p in papers} == {
        1: (60, 40),
        2: (105, 80),
        3: (90, 40),
        4: (60, 40),
    }


def test_topic_tree() -> None:
    topics = _rows("topic")
    codes = {t["code"] for t in topics}
    assert len(codes) == len(topics)
    parents = {t["parentCode"] for t in topics if t["parentCode"]}
    assert parents <= codes
    assert {t["code"] for t in topics if t["parentCode"] is None} == {str(n) for n in range(1, 13)}
    assert len(topics) == 12 + 49
    for t in topics:
        if t["code"] not in parents:
            assert t["keywords"], t["code"]
            assert 2 <= len(cast("list[str]", t["strong"])) <= 4, t["code"]
            assert 3 <= len(cast("list[str]", t["keywords"])) <= 8, t["code"]
