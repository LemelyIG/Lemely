"""Boundary, exam-date and catalogue datasets of the reference admin console.

Each dataset decides what a publish or a rollback writes to tables students are
graded against, so every test here runs against a real Postgres database built
with ``create_all`` (which carries the same triggers as migration 0064).
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.base import Base
from lemely.db.exam_calendar_repo import ExamCalendarService, TimetableEntry
from lemely.db.models import import_all_models
from lemely.db.models.enums import SessionMonth
from lemely.io.ciegt import ComponentRow
from lemely.io.threshold_pdf import ParsedComponent, ParsedOption
from lemely.reference_admin.canonical import canonical_json, key_id, state_sha256
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import (
    Change,
    ChangeRow,
    Dataset,
    ReferenceConflict,
    ReferenceInvalid,
    RowQuery,
    RowState,
)
from lemely.runtime.config import DatabaseSettings

import_all_models()

GT = "https://www.cambridgeinternational.org/Images/0606_s24_gt.pdf"
TIMETABLE = "https://www.cambridgeinternational.org/Images/timetable-june-2025-zone-3.pdf"


# ---------------------------------------------------------------------------
# Database.
# ---------------------------------------------------------------------------


def _server_reachable(url: str) -> bool:
    try:
        probe = create_engine(make_url(url).set(database="postgres"))
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        return False
    return True


@pytest.fixture(scope="module")
def engine() -> Iterator[sa.Engine]:
    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")
    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    dbname = f"lemely_refds_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    eng = create_engine(make_url(base_url).set(database=dbname), pool_size=8)
    Base.metadata.create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def sm(engine: sa.Engine) -> sessionmaker[Session]:
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "TRUNCATE subjects, component_thresholds, option_thresholds, "
                "reference_changesets, corpus_uploads, users CASCADE"
            )
        )
        conn.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0606', 'Add Maths')"))
    return sessionmaker(bind=engine, expire_on_commit=False)


def _changeset(session: Session) -> str:
    return str(
        session.execute(
            sa.text(
                "INSERT INTO reference_changesets "
                "(kind, datasets, summary, reason, request_id, request_sha256) "
                "VALUES ('publish', ARRAY['x'], '{}'::jsonb, 'test', gen_random_uuid(), "
                "repeat('a', 64)) RETURNING id"
            )
        ).scalar_one()
    )


# ---------------------------------------------------------------------------
# Row factories, one per kind.
# ---------------------------------------------------------------------------


def component(**over: Any) -> dict[str, Any]:
    return {
        "kind": "component",
        "board": "caie",
        "subjectCode": "0606",
        "sessionMonth": "may_june",
        "sessionYear": 2024,
        "paperNumber": 1,
        "paperVariant": 1,
        "maxMark": 80,
        "thresholds": {"A": 53, "B": 38},
        "verified": True,
        "sourceUrl": GT,
    } | over


def option(**over: Any) -> dict[str, Any]:
    return {
        "kind": "option",
        "board": "caie",
        "subjectCode": "0606",
        "sessionMonth": "may_june",
        "sessionYear": 2024,
        "optionCode": "AX",
        "componentNumbers": [11, 21],
        "maxMarkAfterWeighting": 200,
        "thresholds": {"A*": 180, "A": 150, "B": 120},
        "parseIncomplete": False,
        "sourceUrl": GT,
    } | over


def exam_date(**over: Any) -> dict[str, Any]:
    return {
        "subjectCode": "0606",
        "sessionMonth": "may_june",
        "sessionYear": 2025,
        "paperNumber": 1,
        "paperVariant": "11",
        "zone": "3",
        "examDate": "2025-05-02",
        "startsAtLocal": "09:00",
        "durationMinutes": 120,
        "source": TIMETABLE,
    } | over


def subject(**over: Any) -> dict[str, Any]:
    return {
        "kind": "subject",
        "code": "9709",
        "name": "Mathematics",
        "board": "caie",
        "active": False,  # a new subject is added off: switching on needs its catalogue loaded
        "qualificationLevel": "a_level",
        "syllabusVersion": None,
        "sourceUrl": None,
    } | over


def paper(**over: Any) -> dict[str, Any]:
    return {
        "kind": "paper",
        "board": "caie",
        "subjectCode": "0606",
        "paperNumber": 1,
        "name": "Paper 1",
        "tier": None,
        "durationMinutes": 120,
        "totalMarks": 80,
        "practical": False,
        "sourceDocument": "0606 syllabus 2025-2027",
        "sourceUrl": "https://www.cambridgeinternational.org/Images/0606.pdf",
        "syllabusVersion": "2025-2027",
    } | over


def topic(**over: Any) -> dict[str, Any]:
    return {
        "kind": "topic",
        "board": "caie",
        "subjectCode": "0606",
        "code": "1",
        "name": "Functions",
        "parentCode": None,
        "strong": [],
        "keywords": ["f(x)"],
    } | over


KINDS: dict[str, tuple[str, Callable[..., dict[str, Any]], dict[str, Any]]] = {
    # kind: (dataset, factory, fields a "change" alters)
    "component": ("grade_boundaries", component, {"thresholds": {"A": 55, "B": 40}}),
    "option": (
        "grade_boundaries",
        option,
        {"componentNumbers": [11], "maxMarkAfterWeighting": None},
    ),
    "exam_date": ("exam_dates", exam_date, {"examDate": "2025-05-03", "startsAtLocal": None}),
    "subject": ("catalogue", subject, {"name": "Further Maths", "active": False}),
    "paper": ("catalogue", paper, {"name": "Paper 1 (Pure)", "tier": "extended"}),
    "topic": ("catalogue", topic, {"name": "Functions and graphs", "keywords": []}),
}


def _ds(dataset: str) -> Dataset:
    return REGISTRY[dataset]  # type: ignore[index]


def _upsert(dataset: str, row: dict[str, Any]) -> Change:
    ds = _ds(dataset)
    return Change(dataset=ds.id, key=ds.key(row), op="upsert", payload=row)


def _delete(dataset: str, row: dict[str, Any]) -> Change:
    ds = _ds(dataset)
    return Change(dataset=ds.id, key=ds.key(row), op="delete", payload=None)


def _snapshot(session: Session, ds: Dataset) -> list[tuple[str, str]]:
    page = ds.list(session, RowQuery(page_size=200))
    return sorted((row.key_id, row.row_sha256) for row in page.rows)


def _state(session: Session, ds: Dataset, row: dict[str, Any]) -> RowState | None:
    key = ds.key(row)
    return ds.state(session, [key], lock=False).get(key_id(key))


def _errors(session: Session, ds: Dataset, changes: list[Change]) -> list[str | None]:
    return [i.field for i in ds.validate(session, changes) if i.level == "error"]


def _warnings(session: Session, ds: Dataset, changes: list[Change]) -> list[str]:
    return [i.message for i in ds.validate(session, changes) if i.level == "warning"]


# ---------------------------------------------------------------------------
# Canonical form.
# ---------------------------------------------------------------------------


def test_canonical_json_is_sorted_compact_utf8() -> None:
    value = {"b": 1, "a": [1, "é", None, True], "d": date(2025, 5, 2), "m": SessionMonth.oct_nov}
    assert canonical_json(value) == (
        '{"a":[1,"é",null,true],"b":1,"d":"2025-05-02","m":"oct_nov"}'.encode()
    )
    assert key_id({"x": 1, "y": 2}) == key_id({"y": 2, "x": 1})
    assert state_sha256(RowState(row={"a": 1}, owner=None)) != state_sha256(
        RowState(row={"a": 1}, owner="x")
    )


def test_canonical_hash_is_stable_across_a_jsonb_round_trip(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    row = topic(name="Équations — ∑ «x»", keywords=["ζ", "a b", "1.5"], strong=["Z", "a"])
    with sm.begin() as s:
        cs = _changeset(s)
        [written] = ds.apply(s, [_upsert("catalogue", row)], owner=cs)
    expected = RowState(row=row, owner=None)
    assert written.after is not None
    assert state_sha256(written.after) == state_sha256(expected)
    with sm.begin() as s:
        echoed = s.execute(
            sa.text("SELECT CAST(:v AS jsonb)"),
            {"v": canonical_json({"z": 1, "ab": {"y": [2, 1]}}).decode()},
        ).scalar_one()
        live = _state(s, ds, row)
    assert canonical_json(echoed) == b'{"ab":{"y":[2,1]},"z":1}'
    assert live is not None
    assert state_sha256(live) == state_sha256(expected)
    assert key_id(ds.key(live.row)) == key_id(ds.key(row))


# ---------------------------------------------------------------------------
# Apply then restore: the exact state comes back, owner included.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["add", "change", "delete"])
@pytest.mark.parametrize("kind", list(KINDS))
def test_apply_then_restore_returns_the_exact_state(
    sm: sessionmaker[Session], kind: str, op: str
) -> None:
    dataset, factory, altered = KINDS[kind]
    if kind == "subject" and op == "delete":
        pytest.skip("subjects are never deleted (D9): test_subject_delete_is_refused")
    ds = _ds(dataset)
    row = factory()
    if op != "add":
        with sm.begin() as s:  # an ingest-owned row: owner NULL
            ds.apply(s, [_upsert(dataset, row)], owner=None)
    with sm.begin() as s:
        snapshot_before = _snapshot(s, ds)
        live_before = _state(s, ds, row)

    change = {
        "add": _upsert(dataset, row),
        "change": _upsert(dataset, row | altered),
        "delete": _delete(dataset, row),
    }[op]
    with sm.begin() as s:
        cs = _changeset(s)
        assert _errors(s, ds, [change]) == []
        applied = ds.apply(s, [change], owner=cs)
    [one] = applied
    assert one.before == live_before
    with sm.begin() as s:
        live_after = _state(s, ds, row)
    assert one.after == live_after
    if op == "delete":
        assert live_after is None
    else:
        assert live_after is not None
        assert live_after.row == change.payload
        # Topics and syllabus papers have no owner column (R7).
        assert live_after.owner == (None if kind in {"paper", "topic"} else cs)

    with sm.begin() as s:
        restored = ds.restore(s, applied)
    assert [r.before for r in restored] == [live_after]
    with sm.begin() as s:
        assert _state(s, ds, row) == live_before
        assert [r.after for r in restored] == [live_before]
        assert _snapshot(s, ds) == snapshot_before


def test_topic_tree_added_in_one_change_round_trips(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    parent = topic(code="2", name="Algebra")
    child = topic(code="2.1", name="Quadratics", parentCode="2")
    grandchild = topic(code="2.1.1", name="Roots", parentCode="2.1")
    with sm.begin() as s:
        before = _snapshot(s, ds)
        cs = _changeset(s)
        changes = [_upsert("catalogue", r) for r in (grandchild, child, parent)]
        assert _errors(s, ds, changes) == []
        applied = ds.apply(s, changes, owner=cs)
    with sm.begin() as s:
        assert _state(s, ds, grandchild) == RowState(row=grandchild, owner=None)
        ds.restore(s, applied)
    with sm.begin() as s:
        assert _snapshot(s, ds) == before


def test_new_subject_with_paper_and_topic_round_trips(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    rows = [paper(subjectCode="9709"), topic(subjectCode="9709"), subject()]
    with sm.begin() as s:
        before = _snapshot(s, ds)
        cs = _changeset(s)
        changes = [_upsert("catalogue", r) for r in rows]
        assert _errors(s, ds, changes) == []
        applied = ds.apply(s, changes, owner=cs)
    with sm.begin() as s:
        ds.restore(s, applied)
    with sm.begin() as s:
        assert _snapshot(s, ds) == before


def test_restoring_a_subject_still_referenced_is_refused(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    with sm.begin() as s:
        cs = _changeset(s)
        applied = ds.apply(s, [_upsert("catalogue", subject())], owner=cs)
    with sm.begin() as s:
        uid = s.execute(
            sa.text(
                "INSERT INTO users (id, email, role) VALUES "
                "(gen_random_uuid(), 'x@example.com', 'student') RETURNING id"
            )
        ).scalar_one()
        s.execute(
            sa.text(
                "INSERT INTO xp_events (user_id, source, amount, awarded_on, subject_code) "
                "VALUES (:u, 'quiz_completed', 5, current_date, '9709')"
            ),
            {"u": uid},
        )
    with sm() as s, s.begin(), pytest.raises(ReferenceConflict) as caught:
        ds.restore(s, applied)
    assert caught.value.code == "has_dependents"
    with sm.begin() as s:
        assert s.execute(sa.text("SELECT subject_code FROM xp_events")).scalar_one() == "9709"


def test_unique_violation_becomes_rows_changed(sm: sessionmaker[Session]) -> None:
    """An insert that loses a race to an ingest must not overwrite it."""
    ds = _ds("grade_boundaries")
    row = component()
    with sm() as s, s.begin():
        cs = _changeset(s)
        assert ds.state(s, [ds.key(row)], lock=True) == {}
        with sm.begin() as other:
            ds.apply(other, [_upsert("grade_boundaries", row | {"maxMark": 90})], owner=None)
        with pytest.raises(ReferenceConflict) as caught:
            ds.apply(s, [_upsert("grade_boundaries", row)], owner=cs)
    assert caught.value.code == "rows_changed"
    with sm.begin() as s:
        live = _state(s, ds, row)
    assert live is not None
    assert live.row["maxMark"] == 90


def test_unique_violation_in_a_batch_still_becomes_rows_changed(
    sm: sessionmaker[Session],
) -> None:
    """A batched insert that loses the race falls back to row by row and names the row."""
    ds = _ds("grade_boundaries")
    calm, raced = component(paperVariant=1), component(paperVariant=2)
    with sm() as s, s.begin():
        cs = _changeset(s)
        assert ds.state(s, [ds.key(calm), ds.key(raced)], lock=True) == {}
        with sm.begin() as other:
            ds.apply(other, [_upsert("grade_boundaries", raced | {"maxMark": 90})], owner=None)
        with pytest.raises(ReferenceConflict) as caught:
            ds.apply(
                s,
                [_upsert("grade_boundaries", calm), _upsert("grade_boundaries", raced)],
                owner=cs,
            )
    assert caught.value.code == "rows_changed"
    assert caught.value.rows == [ds.key(raced)]


def _release_sized(n: int, **over: Any) -> list[dict[str, Any]]:
    return [
        component(
            sessionYear=2000 + i // 81, paperNumber=1 + (i // 9) % 9, paperVariant=1 + i % 9, **over
        )
        for i in range(n)
    ]


def test_a_release_sized_apply_takes_few_statements_and_writes_what_row_by_row_did(
    sm: sessionmaker[Session], engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1,000 updates and 1,000 inserts: a few statements, not thousands (a release's budget)."""
    from sqlalchemy import event

    from lemely.reference_admin.datasets import _table

    ds = _ds("grade_boundaries")
    old = _release_sized(1000)
    with sm.begin() as s:
        ds.apply(s, [_upsert("grade_boundaries", r) for r in old], owner=None)
    rows = [r | {"maxMark": 90} for r in old] + _release_sized(2000)[1000:]
    changes = [_upsert("grade_boundaries", r) for r in rows]

    def written(batched: bool) -> tuple[list[tuple[Any, ...]], int]:
        statements: list[str] = []

        def count(*args: Any) -> None:
            statements.append(args[2])

        if not batched:
            monkeypatch.setattr(_table, "_batchable", lambda kind: False)
        with sm() as s:  # rolled back on close: both runs start from the same rows
            cs = _changeset(s)
            ds.state(s, [c.key for c in changes], lock=True)
            event.listen(engine, "before_cursor_execute", count)
            try:
                done = ds.apply(s, changes, owner=cs)
            finally:
                event.remove(engine, "before_cursor_execute", count)
        monkeypatch.undo()
        owner_free = [(r.key, r.before, None if r.after is None else r.after.row) for r in done]
        return owner_free, len(statements)

    one_by_one, many = written(batched=False)
    batched, few = written(batched=True)
    assert batched == one_by_one
    assert many >= 2000
    assert few <= 20, few


# ---------------------------------------------------------------------------
# Shape.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        (component() | {"extra": 1}, "extra"),
        ({k: v for k, v in component().items() if k != "maxMark"}, "maxMark"),
        (component(maxMark="80"), "maxMark"),
        (component(verified=1), "verified"),
        (component(sessionMonth="june"), "sessionMonth"),
        (component(paperVariant=True), "paperVariant"),
    ],
)
def test_malformed_payload_is_refused(
    sm: sessionmaker[Session], payload: dict[str, Any], field: str
) -> None:
    ds = _ds("grade_boundaries")
    change = Change(dataset=ds.id, key=ds.key(component()), op="upsert", payload=payload)
    with sm.begin() as s:
        assert field in _errors(s, ds, [change])


def test_key_must_match_payload(sm: sessionmaker[Session]) -> None:
    """Subject code is immutable: a payload naming another code is refused."""
    ds = _ds("catalogue")
    change = Change(dataset=ds.id, key=ds.key(subject()), op="upsert", payload=subject(code="9708"))
    with sm.begin() as s:
        assert "key" in _errors(s, ds, [change])


# ---------------------------------------------------------------------------
# Boundary rules: one accepted and one refused case each.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("good", "bad", "field"),
    [
        (component(thresholds={"A": 1}), component(thresholds={"A": 0}), "thresholds"),
        (component(thresholds={"A": 80}), component(thresholds={"A": 81}), "thresholds"),
        (component(maxMark=1, thresholds={"A": 1}), component(maxMark=0), "maxMark"),
        (
            component(thresholds={"A": 53, "B": 38}),
            component(thresholds={"A": 30, "B": 38}),
            "thresholds",
        ),
        (
            option(thresholds={"A*": 190, "A": 150}),
            component(thresholds={"A*": 70, "A": 53}),
            "thresholds",
        ),
        (component(thresholds={"C": 20}), component(thresholds={}), "thresholds"),
        (component(thresholds={"G": 5}), component(thresholds={"U": 0}), "thresholds"),
        (
            component(),
            component(sourceUrl="http://www.cambridgeinternational.org/x.pdf"),
            "sourceUrl",
        ),
        (
            component(verified=False, sourceUrl="https://ciegt.pooruli.com/0606"),
            component(verified=True, sourceUrl="https://ciegt.pooruli.com/0606"),
            "verified",
        ),
        (option(componentNumbers=[11]), option(componentNumbers=[]), "componentNumbers"),
        (option(maxMarkAfterWeighting=None), option(thresholds={"A": 201}), "thresholds"),
    ],
)
def test_boundary_rules(
    sm: sessionmaker[Session], good: dict[str, Any], bad: dict[str, Any], field: str
) -> None:
    ds = _ds("grade_boundaries")
    with sm.begin() as s:
        assert _errors(s, ds, [_upsert("grade_boundaries", good)]) == []
        assert field in _errors(s, ds, [_upsert("grade_boundaries", bad)])


def test_equal_grades_are_a_warning(sm: sessionmaker[Session]) -> None:
    ds = _ds("grade_boundaries")
    change = _upsert("grade_boundaries", component(thresholds={"A": 38, "B": 38}))
    with sm.begin() as s:
        assert _errors(s, ds, [change]) == []
        assert len(_warnings(s, ds, [change])) == 1


# ---------------------------------------------------------------------------
# Exam-date rules.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("good", "bad", "field"),
    [
        (exam_date(zone="uk"), exam_date(zone="7"), "zone"),
        (exam_date(examDate="2025-01-01"), exam_date(examDate="2024-12-31"), "examDate"),
        (
            exam_date(source="https://cambridgeinternational.org/t.pdf"),
            exam_date(source="https://evil.example/t.pdf"),
            "source",
        ),
        (
            exam_date(source="https://a.b.cambridgeinternational.org/t"),
            exam_date(source="https://cambridgeinternational.org.evil.example/t"),
            "source",
        ),
        (
            exam_date(),
            exam_date(source="https://user:pw@www.cambridgeinternational.org/t.pdf"),
            "source",
        ),
        (
            exam_date(),
            exam_date(source="https://www.cambridgeinternational.org:8443/t.pdf"),
            "source",
        ),
        (exam_date(), exam_date(source="http://www.cambridgeinternational.org/t.pdf"), "source"),
        (exam_date(), exam_date(source="https://evilcambridgeinternational.org/t.pdf"), "source"),
        (exam_date(durationMinutes=None), exam_date(durationMinutes=0), "durationMinutes"),
    ],
)
def test_exam_date_rules(
    sm: sessionmaker[Session], good: dict[str, Any], bad: dict[str, Any], field: str
) -> None:
    ds = _ds("exam_dates")
    with sm.begin() as s:
        assert _errors(s, ds, [_upsert("exam_dates", good)]) == []
        assert field in _errors(s, ds, [_upsert("exam_dates", bad)])


def test_only_new_or_edited_exam_dates_are_checked(sm: sessionmaker[Session]) -> None:
    """Ingested rows name their source in words; re-sending one unchanged is fine."""
    ds = _ds("exam_dates")
    legacy = exam_date(source="CAIE June 2025 final timetable (Zone 3)")
    with sm.begin() as s:
        ds.apply(s, [_upsert("exam_dates", legacy)], owner=None)
    with sm.begin() as s:
        assert _errors(s, ds, [_upsert("exam_dates", legacy)]) == []
        edited = legacy | {"examDate": "2025-05-03"}
        assert "source" in _errors(s, ds, [_upsert("exam_dates", edited)])


def test_null_zone_date_is_locked(sm: sessionmaker[Session]) -> None:
    ds = _ds("exam_dates")
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO exam_dates (subject_code, session_month, session_year, "
                "paper_number, paper_variant, zone, exam_date, source) VALUES "
                "('0606', 'may_june', 2025, 1, '11', NULL, '2025-05-02', 'old')"
            )
        )
    with sm.begin() as s:
        [listed] = ds.list(s, RowQuery()).rows
        assert listed.locked_reason == "no_unique_key"
        assert listed.row["zone"] is None
        assert ds.protected(RowState(row=listed.row, owner=None)) == "no_unique_key"
        assert [r.key_id for r in ds.list(s, RowQuery(status="locked")).rows] == [listed.key_id]
        assert ds.list(s, RowQuery(status="live")).rows == []
        null_key = ds.key(listed.row)
        upsert = Change(dataset=ds.id, key=null_key, op="upsert", payload=listed.row)
        delete = Change(dataset=ds.id, key=null_key, op="delete", payload=None)
        assert "zone" in _errors(s, ds, [upsert])
        assert "zone" in _errors(s, ds, [delete])
        with pytest.raises(ValueError, match="zone"):
            ds.apply(s, [delete], owner=None)
    with sm.begin() as s:
        assert s.execute(sa.text("SELECT count(*) FROM exam_dates")).scalar_one() == 1


# ---------------------------------------------------------------------------
# Catalogue rules.
# ---------------------------------------------------------------------------


def test_parent_must_exist_live_or_in_the_same_change(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    orphan_paper = _upsert("catalogue", paper(subjectCode="9709"))
    orphan_topic = _upsert("catalogue", topic(code="3.1", parentCode="3"))
    with sm.begin() as s:
        assert "subjectCode" in _errors(s, ds, [orphan_paper])
        assert "parentCode" in _errors(s, ds, [orphan_topic])
        assert _errors(s, ds, [orphan_paper, _upsert("catalogue", subject())]) == []
        assert _errors(s, ds, [orphan_topic, _upsert("catalogue", topic(code="3"))]) == []
        assert _errors(s, ds, [_upsert("catalogue", paper())]) == []  # 0606 is live


def test_parent_deleted_in_the_same_change_is_refused(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    with sm.begin() as s:
        ds.apply(s, [_upsert("catalogue", topic(code="3"))], owner=None)
    with sm.begin() as s:
        changes = [
            _delete("catalogue", topic(code="3")),
            _upsert("catalogue", topic(code="3.1", parentCode="3")),
        ]
        assert "parentCode" in _errors(s, ds, changes)


def test_topic_cycle_is_refused(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    with sm.begin() as s:
        ds.apply(
            s,
            [
                _upsert("catalogue", topic(code="A")),
                _upsert("catalogue", topic(code="B", parentCode="A")),
            ],
            owner=None,
        )
    with sm.begin() as s:
        assert "parentCode" in _errors(
            s, ds, [_upsert("catalogue", topic(code="A", parentCode="B"))]
        )
        assert "parentCode" in _errors(
            s, ds, [_upsert("catalogue", topic(code="A", parentCode="A"))]
        )
        moved = [
            _upsert("catalogue", topic(code="B")),
            _upsert("catalogue", topic(code="A", parentCode="B")),
        ]
        assert _errors(s, ds, moved) == []


def test_deactivation_warns_with_the_enrolment_count(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    with sm.begin() as s:
        for n in range(2):
            uid = s.execute(
                sa.text(
                    "INSERT INTO users (id, email, role) VALUES "
                    "(gen_random_uuid(), :e, 'student') RETURNING id"
                ),
                {"e": f"s{n}@example.com"},
            ).scalar_one()
            s.execute(
                sa.text(
                    "INSERT INTO student_subject_enrolments (user_id, subject_code) "
                    "VALUES (:u, '0606')"
                ),
                {"u": uid},
            )
    live = subject(code="0606", name="Add Maths", qualificationLevel=None, active=True)
    with sm.begin() as s:
        assert _warnings(s, ds, [_upsert("catalogue", live)]) == []
        warnings = _warnings(s, ds, [_upsert("catalogue", live | {"active": False})])
    assert len(warnings) == 1
    assert "2" in warnings[0]


def test_subject_delete_is_refused(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    change = _delete("catalogue", subject(code="0606"))
    with sm() as s, s.begin():
        assert "op" in _errors(s, ds, [change])
        with pytest.raises(ValueError, match="deactivate"):
            ds.apply(s, [change], owner=None)
    with sm.begin() as s:
        assert s.execute(sa.text("SELECT count(*) FROM subjects")).scalar_one() == 1


def test_topic_delete_with_outside_child_is_refused(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    parent, child = topic(code="4"), topic(code="4.1", parentCode="4")
    with sm.begin() as s:
        ds.apply(s, [_upsert("catalogue", parent), _upsert("catalogue", child)], owner=None)
    delete = _delete("catalogue", parent)
    with sm() as s, s.begin():
        assert "op" in _errors(s, ds, [delete])
        with pytest.raises(ReferenceConflict) as caught:
            ds.apply(s, [delete], owner=None)
    assert caught.value.code == "has_dependents"
    assert caught.value.rows == [ds.key(child)]
    with sm.begin() as s:
        assert _state(s, ds, child) == RowState(row=child, owner=None)
        # Deleting both, or moving the child away first, is allowed.
        assert _errors(s, ds, [delete, _delete("catalogue", child)]) == []
        assert _errors(s, ds, [delete, _upsert("catalogue", child | {"parentCode": None})]) == []
        rows = ds.apply(s, [_delete("catalogue", child), delete], owner=None)
    assert [r.key for r in rows] == [ds.key(child), ds.key(parent)]


def test_restoring_a_topic_whose_new_child_exists_is_refused(sm: sessionmaker[Session]) -> None:
    ds = _ds("catalogue")
    with sm.begin() as s:
        cs = _changeset(s)
        applied = ds.apply(s, [_upsert("catalogue", topic(code="5"))], owner=cs)
        ds.apply(s, [_upsert("catalogue", topic(code="5.1", parentCode="5"))], owner=cs)
    with sm() as s, s.begin(), pytest.raises(ReferenceConflict) as caught:
        ds.restore(s, applied)
    assert caught.value.code == "has_dependents"


# ---------------------------------------------------------------------------
# Listing.
# ---------------------------------------------------------------------------


def test_list_filters_sorts_and_pages(sm: sessionmaker[Session]) -> None:
    ds = _ds("grade_boundaries")
    with sm.begin() as s:
        cs = _changeset(s)
        ds.apply(
            s,
            [_upsert("grade_boundaries", component(paperNumber=n)) for n in (1, 2, 3)],
            owner=None,
        )
        ds.apply(s, [_upsert("grade_boundaries", option())], owner=cs)
    with sm.begin() as s:
        assert ds.list(s, RowQuery()).total == 4
        assert ds.list(s, RowQuery(source="admin")).total == 1
        assert ds.list(s, RowQuery(source="import")).total == 3
        assert ds.list(s, RowQuery(subject_code="0580")).total == 0
        assert ds.list(s, RowQuery(session_year=2023)).total == 0
        assert ds.list(s, RowQuery(q="AX")).total == 1
        page = ds.list(s, RowQuery(sort="paperNumber", descending=True, page=1, page_size=2))
        assert page.total == 4
        assert [r.row.get("paperNumber") for r in page.rows] == [3, 2]
        assert all(r.updated_at for r in page.rows)
        exported = list(ds.export(s))
        assert len(exported) == 4
        assert all("owner" not in r for r in exported)


# ---------------------------------------------------------------------------
# Writers: D5 skips, evaluated under the row lock.
# ---------------------------------------------------------------------------


def _wait_for_lock_waiter(
    engine: sa.Engine, timeout: float = 60.0, errors: list[BaseException] | None = None
) -> None:
    deadline = time.monotonic() + timeout
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            waiting = conn.execute(
                sa.text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
            conn.rollback()  # pg_stat_activity is a per-transaction snapshot
            if waiting:
                return
            if errors:
                raise AssertionError(errors)
            time.sleep(0.05)
    raise AssertionError("the second writer never waited for the row lock")


def _publish_component(s: Session, row: dict[str, Any]) -> str:
    ds = _ds("grade_boundaries")
    cs = _changeset(s)
    ds.state(s, [ds.key(row)], lock=True)
    ds.apply(s, [_upsert("grade_boundaries", row)], owner=cs)
    return cs


def _ingest_thresholds(sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> Any:
    from scripts import ingest_thresholds

    monkeypatch.setattr(ingest_thresholds.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        ingest_thresholds,
        "fetch_rows",
        lambda _code, *, qualification=None: [
            ComponentRow(
                subject_code="0606",
                session_month=SessionMonth.may_june,
                session_year=2024,
                paper_number=1,
                paper_variant=1,
                max_mark=80,
                thresholds={"A": 50, "B": 30},
                source_url=GT,
            )
        ],
    )
    monkeypatch.setattr(
        ingest_thresholds,
        "parse_threshold_pdf",
        lambda _pdf: (
            [
                ParsedComponent(
                    paper_number=1, paper_variant=1, max_mark=80, thresholds={"A": 50, "B": 30}
                )
            ],
            [
                ParsedOption(
                    option_code="AX",
                    component_numbers=[11],
                    max_mark_after_weighting=80,
                    thresholds={"A": 60},
                )
            ],
        ),
    )
    return lambda: ingest_thresholds.ingest(["0606"], session_factory=sm, fetch_pdf=lambda _u: b"x")


def test_threshold_ingest_waiting_on_a_publish_skips_the_admin_row(
    sm: sessionmaker[Session], engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish holds the row first; the ingest's ON CONFLICT predicate is
    re-evaluated on the committed admin row, so the admin edit survives."""
    ds = _ds("grade_boundaries")
    run = _ingest_thresholds(sm, monkeypatch)
    with sm.begin() as s:
        ds.apply(s, [_upsert("grade_boundaries", component(thresholds={"A": 40}))], owner=None)
    admin_row = component(thresholds={"A": 70, "B": 60})
    result: dict[str, Any] = {}
    with sm() as s, s.begin():
        cs = _publish_component(s, admin_row)
        worker = threading.Thread(target=lambda: result.update(report=run()))
        worker.start()
        _wait_for_lock_waiter(engine)
    worker.join(30)
    assert result["report"].components_protected == 1
    assert result["report"].components_written == 0
    with sm.begin() as s:
        assert _state(s, ds, admin_row) == RowState(row=admin_row, owner=cs)


def test_publish_waiting_on_a_threshold_ingest_wins(
    sm: sessionmaker[Session], engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ds = _ds("grade_boundaries")
    run = _ingest_thresholds(sm, monkeypatch)
    with sm.begin() as s:
        ds.apply(s, [_upsert("grade_boundaries", component(thresholds={"A": 40}))], owner=None)
    locked, release = threading.Event(), threading.Event()
    ingest_thread: list[threading.Thread] = []

    def pause(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if threading.current_thread() in ingest_thread and "component_thresholds" in statement:
            locked.set()
            release.wait(30)

    sa.event.listen(engine, "after_cursor_execute", pause)
    try:
        worker = threading.Thread(target=run)
        ingest_thread.append(worker)
        worker.start()
        assert locked.wait(30)
        admin_row = component(thresholds={"A": 70, "B": 60})
        result: dict[str, str] = {}

        def publish() -> None:
            with sm() as s, s.begin():
                result["cs"] = _publish_component(s, admin_row)

        publisher = threading.Thread(target=publish)
        publisher.start()
        _wait_for_lock_waiter(engine)
        release.set()
        worker.join(30)
        publisher.join(30)
    finally:
        sa.event.remove(engine, "after_cursor_execute", pause)
    with sm.begin() as s:
        assert _state(s, ds, admin_row) == RowState(row=admin_row, owner=result["cs"])


def _timetable(day: int, variant: str = "11") -> TimetableEntry:
    return TimetableEntry(
        subject_code="0606",
        session_month=SessionMonth.may_june,
        session_year=2025,
        paper_number=1,
        paper_variant=variant,
        exam_date=date(2025, 5, day),
    )


def test_exam_date_ingest_waiting_on_a_publish_skips_the_admin_row(
    sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    ds = _ds("exam_dates")
    service = ExamCalendarService(sm)
    service.ingest([_timetable(2)], source="timetable", zone="3")
    admin_row = exam_date(examDate="2025-05-20", startsAtLocal=None, durationMinutes=None)
    result: dict[str, Any] = {}
    with sm() as s, s.begin():
        cs = _changeset(s)
        ds.state(s, [ds.key(admin_row)], lock=True)
        ds.apply(s, [_upsert("exam_dates", admin_row)], owner=cs)
        worker = threading.Thread(
            target=lambda: result.update(
                r=service.ingest([_timetable(9)], source="timetable", zone="3")
            )
        )
        worker.start()
        _wait_for_lock_waiter(engine)
    worker.join(30)
    assert result["r"].protected == 1
    assert result["r"].updated == 0
    with sm.begin() as s:
        assert _state(s, ds, admin_row) == RowState(row=admin_row, owner=cs)


def test_publish_waiting_on_an_exam_date_ingest_wins(
    sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    ds = _ds("exam_dates")
    service = ExamCalendarService(sm)
    service.ingest([_timetable(2)], source="timetable", zone="3")
    locked, release = threading.Event(), threading.Event()
    ingest_thread: list[threading.Thread] = []

    def pause(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if threading.current_thread() in ingest_thread and "FOR UPDATE" in statement:
            locked.set()
            release.wait(30)

    sa.event.listen(engine, "after_cursor_execute", pause)
    admin_row = exam_date(examDate="2025-05-20", startsAtLocal=None, durationMinutes=None)
    result: dict[str, str] = {}
    try:
        worker = threading.Thread(
            target=lambda: service.ingest([_timetable(9)], source="timetable", zone="3")
        )
        ingest_thread.append(worker)
        worker.start()
        assert locked.wait(30)

        def publish() -> None:
            with sm() as s, s.begin():
                result["cs"] = _changeset(s)
                ds.state(s, [ds.key(admin_row)], lock=True)
                ds.apply(s, [_upsert("exam_dates", admin_row)], owner=result["cs"])

        publisher = threading.Thread(target=publish)
        publisher.start()
        _wait_for_lock_waiter(engine)
        release.set()
        worker.join(30)
        publisher.join(30)
    finally:
        sa.event.remove(engine, "after_cursor_execute", pause)
    with sm.begin() as s:
        assert _state(s, ds, admin_row) == RowState(row=admin_row, owner=result["cs"])


def test_exam_date_ingest_skips_admin_row_and_updates_the_rest(sm: sessionmaker[Session]) -> None:
    ds = _ds("exam_dates")
    service = ExamCalendarService(sm)
    service.ingest([_timetable(2), _timetable(3, "12")], source="timetable", zone="3")
    admin_row = exam_date(
        examDate="2025-05-20", startsAtLocal=None, durationMinutes=None, source="timetable"
    )
    with sm.begin() as s:
        cs = _changeset(s)
        ds.apply(s, [_upsert("exam_dates", admin_row)], owner=cs)
    result = service.ingest([_timetable(9), _timetable(10, "12")], source="timetable", zone="3")
    assert (result.inserted, result.updated, result.unchanged, result.protected) == (0, 1, 0, 1)
    with sm.begin() as s:
        assert _state(s, ds, admin_row) == RowState(row=admin_row, owner=cs)
        other = _state(s, ds, exam_date(paperVariant="12"))
    assert other is not None
    assert other.row["examDate"] == "2025-05-10"
    assert other.owner is None


def test_seed_waiting_on_a_publish_keeps_the_admin_deactivation(
    sm: sessionmaker[Session], engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.db.seed import seed_reference_data
    from lemely.db.session import dispose_engine

    ds = _ds("catalogue")
    monkeypatch.setenv("LEMELY_DATABASE__URL", engine.url.render_as_string(hide_password=False))
    with sm.begin() as s:
        s.execute(
            sa.text("UPDATE subjects SET name = 'Additional Mathematics' WHERE code = '0606'")
        )
        live = _state(s, ds, subject(code="0606"))
    assert live is not None
    deactivated = live.row | {"active": False}
    errors: list[BaseException] = []

    def seed() -> None:
        try:
            seed_reference_data()
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    try:
        with sm() as s, s.begin():
            cs = _changeset(s)
            ds.state(s, [ds.key(deactivated)], lock=True)
            ds.apply(s, [_upsert("catalogue", deactivated)], owner=cs)
            worker = threading.Thread(target=seed)
            worker.start()
            _wait_for_lock_waiter(engine, errors=errors)
        worker.join(60)
    finally:
        dispose_engine()
    assert errors == []
    with sm.begin() as s:
        assert _state(s, ds, deactivated) == RowState(row=deactivated, owner=cs)
        # The seeder still ran: it added the catalogue subjects it lacked.
        assert s.execute(sa.text("SELECT count(*) FROM subjects")).scalar_one() >= 3


def test_change_rows_are_typed(sm: sessionmaker[Session]) -> None:
    ds = _ds("grade_boundaries")
    with sm.begin() as s:
        cs = _changeset(s)
        [row] = ds.apply(s, [_upsert("grade_boundaries", component())], owner=cs)
    assert isinstance(row, ChangeRow)
    assert row.dataset == "grade_boundaries"
    assert row.key == ds.key(component())
    assert row.before is None


# ---------------------------------------------------------------------------
# Review fixes: database checks are validation rules, never a raw 500.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad", "field"),
    [
        (exam_date(paperNumber=0), "paperNumber"),
        (exam_date(paperVariant=""), "paperVariant"),
        (exam_date(paperVariant="  "), "paperVariant"),
        (exam_date(subjectCode="9999"), "subjectCode"),
    ],
)
def test_exam_date_database_checks_are_rules(
    sm: sessionmaker[Session], bad: dict[str, Any], field: str
) -> None:
    ds = _ds("exam_dates")
    with sm.begin() as s:
        assert field in _errors(s, ds, [_upsert("exam_dates", bad)])


def test_subject_may_be_added_in_the_same_request(sm: sessionmaker[Session]) -> None:
    ds = _ds("exam_dates")
    change = _upsert("exam_dates", exam_date(subjectCode="0625"))
    physics = _upsert("catalogue", subject(code="0625", name="Physics"))
    with sm.begin() as s:
        assert _errors(s, ds, [change]) == ["subjectCode"]
        issues = ds.validate(s, [change], context=[physics])
    assert [i.field for i in issues if i.level == "error"] == []


@pytest.mark.parametrize(
    ("dataset", "bad", "field"),
    [
        ("grade_boundaries", component(maxMark=2**31), "maxMark"),
        ("grade_boundaries", component(sourceUrl=GT + "\x00"), "sourceUrl"),
        ("grade_boundaries", component(thresholds={"A\x00": 5}), "thresholds"),
        ("exam_dates", exam_date(durationMinutes=2**31), "durationMinutes"),
        ("catalogue", topic(keywords=["a\x00"]), "keywords"),
    ],
)
def test_values_the_database_cannot_store_are_rules(
    sm: sessionmaker[Session], dataset: str, bad: dict[str, Any], field: str
) -> None:
    ds = _ds(dataset)
    with sm.begin() as s:
        assert field in _errors(s, ds, [_upsert(dataset, bad)])


def test_key_with_a_nul_is_refused_before_any_query(sm: sessionmaker[Session]) -> None:
    ds = _ds("grade_boundaries")
    bad = component(subjectCode="06\x0006")
    change = Change("grade_boundaries", ds.key(bad), "delete")
    with sm.begin() as s:
        assert "subjectCode" in _errors(s, ds, [change])


@pytest.mark.parametrize(
    ("dataset", "row"),
    [
        ("exam_dates", exam_date(paperNumber=0)),  # 23514 check
        ("exam_dates", exam_date(subjectCode="9999")),  # 23503 on insert
        ("grade_boundaries", component(maxMark=2**31)),  # 22003 out of range
    ],
)
def test_database_refusal_on_apply_is_invalid(
    sm: sessionmaker[Session], dataset: str, row: dict[str, Any]
) -> None:
    ds = _ds(dataset)
    with sm() as s, s.begin(), pytest.raises(ReferenceInvalid):
        ds.apply(s, [_upsert(dataset, row)], owner=None)


@pytest.mark.parametrize("sqlstate", ["23514", "23502"])
def test_check_and_not_null_violations_map_to_invalid(sqlstate: str) -> None:
    from sqlalchemy.exc import IntegrityError

    from lemely.reference_admin.datasets._table import conflict_from

    class Orig(Exception):
        pass

    orig = Orig("violated")
    orig.sqlstate = sqlstate  # type: ignore[attr-defined]
    mapped = conflict_from(IntegrityError("INSERT", {}, orig), {"code": "x"}, write="insert")
    assert isinstance(mapped, ReferenceInvalid)


# ---------------------------------------------------------------------------
# Review fixes: host checks.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "https://evil.com\\.cambridgeinternational.org/x",
        "https://evil.com%2ecambridgeinternational.org/x",
        "https://evil .cambridgeinternational.org/x",
        "https://www.cambridgeinternational.org\t/x",
        " https://www.cambridgeinternational.org/x",
        "https://xn--cambridgeinternatonal-9xb.org/x",  # punycode lookalike
        "https://www.cambridgeinternational.org.xn--80ak6aa92e.com/x",
        "https://cambr\u0456dgeinternational.org/x",  # Cyrillic i
        "https://\u0456.cambridgeinternational.org/x",
        "https://user@www.cambridgeinternational.org/x",
        "https://www.cambridgeinternational.org@evil.com/x",
        "https://.cambridgeinternational.org/x",
        "https://a..cambridgeinternational.org/x",
        "https://www.cambridgeinternational.org../x",
        "https://www.cambridgeinternational.org:/x",
        "https://[::1]/x",
    ],
)
def test_exam_date_source_bypasses_are_refused(source: str) -> None:
    from lemely.reference_admin.datasets.exam_dates import source_is_cambridge

    assert not source_is_cambridge(source)


@pytest.mark.parametrize(
    "source",
    [
        "https://www.cambridgeinternational.org./t.pdf",
        "https://WWW.CambridgeInternational.org/t.pdf",
        "https://cambridgeinternational.org/Images/a%20b.pdf",
    ],
)
def test_exam_date_source_normal_forms_are_accepted(source: str) -> None:
    from lemely.reference_admin.datasets.exam_dates import source_is_cambridge

    assert source_is_cambridge(source)


@pytest.mark.parametrize(
    "url",
    [
        "https://ciegt.pooruli.com./0606",
        "https://www.ciegt.pooruli.com/0606",
        "https://CIEGT.pooruli.com/0606",
    ],
)
def test_verified_is_refused_for_every_form_of_the_mirror(
    sm: sessionmaker[Session], url: str
) -> None:
    ds = _ds("grade_boundaries")
    with sm.begin() as s:
        assert _errors(s, ds, [_upsert(ds.id, component(verified=False, sourceUrl=url))]) == []
        assert "verified" in _errors(
            s, ds, [_upsert(ds.id, component(verified=True, sourceUrl=url))]
        )


def test_boundary_source_host_bypass_is_refused(sm: sessionmaker[Session]) -> None:
    ds = _ds("grade_boundaries")
    bad = component(verified=False, sourceUrl="https://ciegt.pooruli.com\\.example.org/0606")
    with sm.begin() as s:
        assert "sourceUrl" in _errors(s, ds, [_upsert(ds.id, bad)])


# ---------------------------------------------------------------------------
# Review fixes: numbers hash the same after a JSONB round trip.
# ---------------------------------------------------------------------------


def test_canonical_json_normalises_numbers() -> None:
    value = {"a": 1e16, "b": -0.0, "c": 1.5, "d": [2.0, -3.0], "e": True}
    assert canonical_json(value) == b'{"a":10000000000000000,"b":0,"c":1.5,"d":[2,-3],"e":true}'


def test_float_hash_survives_a_jsonb_round_trip(sm: sessionmaker[Session]) -> None:
    import json

    value = {"a": 1e16, "b": -0.0, "c": 1.5, "d": 2.0}
    with sm.begin() as s:
        back = s.execute(sa.text("SELECT CAST(:j AS jsonb)"), {"j": json.dumps(value)}).scalar_one()
    assert key_id(back) == key_id(value)


# ---------------------------------------------------------------------------
# Review fixes: a writer that loses an insert race to a publish skips the row.
# ---------------------------------------------------------------------------


def test_exam_date_ingest_waiting_on_a_publish_that_adds_the_key_skips_it(
    sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    ds = _ds("exam_dates")
    service = ExamCalendarService(sm)
    admin_row = exam_date(examDate="2025-05-20", startsAtLocal=None, durationMinutes=None)
    result: dict[str, Any] = {}
    errors: list[BaseException] = []

    def ingest() -> None:
        try:
            result["r"] = service.ingest([_timetable(9)], source="timetable", zone="3")
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    with sm() as s, s.begin():
        cs = _changeset(s)
        assert ds.state(s, [ds.key(admin_row)], lock=True) == {}
        ds.apply(s, [_upsert("exam_dates", admin_row)], owner=cs)
        worker = threading.Thread(target=ingest)
        worker.start()
        _wait_for_lock_waiter(engine, errors=errors)
    worker.join(30)
    assert errors == []
    assert (result["r"].inserted, result["r"].protected) == (0, 1)
    with sm.begin() as s:
        assert _state(s, ds, admin_row) == RowState(row=admin_row, owner=cs)


def test_publish_adding_a_key_an_exam_date_ingest_is_inserting_is_refused(
    sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    ds = _ds("exam_dates")
    service = ExamCalendarService(sm)
    locked, release = threading.Event(), threading.Event()
    ingest_thread: list[threading.Thread] = []

    def pause(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if threading.current_thread() in ingest_thread and "INSERT INTO exam_dates" in statement:
            locked.set()
            release.wait(30)

    sa.event.listen(engine, "after_cursor_execute", pause)
    admin_row = exam_date(examDate="2025-05-20", startsAtLocal=None, durationMinutes=None)
    outcome: dict[str, BaseException] = {}
    try:
        worker = threading.Thread(
            target=lambda: service.ingest([_timetable(9)], source="timetable", zone="3")
        )
        ingest_thread.append(worker)
        worker.start()
        assert locked.wait(30)

        def publish() -> None:
            try:
                with sm() as s, s.begin():
                    cs = _changeset(s)
                    ds.state(s, [ds.key(admin_row)], lock=True)
                    ds.apply(s, [_upsert("exam_dates", admin_row)], owner=cs)
            except BaseException as exc:  # surfaced below
                outcome["error"] = exc

        publisher = threading.Thread(target=publish)
        publisher.start()
        _wait_for_lock_waiter(engine)
        release.set()
        worker.join(30)
        publisher.join(30)
    finally:
        sa.event.remove(engine, "after_cursor_execute", pause)
    error = outcome.get("error")
    assert isinstance(error, ReferenceConflict)
    assert error.code == "rows_changed"
    with sm.begin() as s:
        live = _state(s, ds, admin_row)
    assert live is not None
    assert (live.row["examDate"], live.owner) == ("2025-05-09", None)


def _seed_in_thread(errors: list[BaseException]) -> threading.Thread:
    from lemely.db.seed import seed_reference_data

    def seed() -> None:
        try:
            seed_reference_data()
        except BaseException as exc:  # surfaced by the test
            errors.append(exc)

    worker = threading.Thread(target=seed)
    worker.start()
    return worker


def test_seed_waiting_on_a_publish_that_adds_a_subject_skips_it(
    sm: sessionmaker[Session], engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.db.session import dispose_engine

    ds = _ds("catalogue")
    monkeypatch.setenv("LEMELY_DATABASE__URL", engine.url.render_as_string(hide_password=False))
    admin_row = subject(code="0580", name="Admin Maths", qualificationLevel="igcse")
    errors: list[BaseException] = []
    try:
        with sm() as s, s.begin():
            cs = _changeset(s)
            assert ds.state(s, [ds.key(admin_row)], lock=True) == {}
            ds.apply(s, [_upsert("catalogue", admin_row)], owner=cs)
            worker = _seed_in_thread(errors)
            _wait_for_lock_waiter(engine, errors=errors)
        worker.join(60)
    finally:
        dispose_engine()
    assert errors == []
    with sm.begin() as s:
        assert _state(s, ds, admin_row) == RowState(row=admin_row, owner=cs)


def test_publish_adding_a_subject_the_seed_is_inserting_is_refused(
    sm: sessionmaker[Session], engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.db.session import dispose_engine

    ds = _ds("catalogue")
    monkeypatch.setenv("LEMELY_DATABASE__URL", engine.url.render_as_string(hide_password=False))
    admin_row = subject(code="0580", name="Admin Maths", qualificationLevel="igcse")
    locked, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    seed_thread: list[threading.Thread] = []

    def pause(conn: Any, cursor: Any, statement: str, parameters: Any, *args: Any) -> None:
        if (
            threading.current_thread() in seed_thread
            and "INSERT INTO subjects" in statement
            and "0580" in str(parameters)
        ):
            locked.set()
            release.wait(30)

    sa.event.listen(sa.Engine, "after_cursor_execute", pause)
    outcome: dict[str, BaseException] = {}
    try:
        seed_thread.append(_seed_in_thread(errors))
        assert locked.wait(30), errors

        def publish() -> None:
            try:
                with sm() as s, s.begin():
                    cs = _changeset(s)
                    ds.state(s, [ds.key(admin_row)], lock=True)
                    ds.apply(s, [_upsert("catalogue", admin_row)], owner=cs)
            except BaseException as exc:  # surfaced below
                outcome["error"] = exc

        publisher = threading.Thread(target=publish)
        publisher.start()
        _wait_for_lock_waiter(engine)
        release.set()
        seed_thread[0].join(60)
        publisher.join(30)
    finally:
        sa.event.remove(sa.Engine, "after_cursor_execute", pause)
        dispose_engine()
    assert errors == []
    error = outcome.get("error")
    assert isinstance(error, ReferenceConflict)
    assert error.code == "rows_changed"
    with sm.begin() as s:
        live = _state(s, ds, admin_row)
    assert live is not None
    assert live.owner is None  # the seed's row stands
