"""Mark-scheme dataset of the reference admin console (D6).

A teacher's uploaded scheme always wins: the console may only write rows the
corpus pipeline or an earlier publish wrote, and the guard is the ``WHERE`` of
the write itself, so a teacher upload racing a publish keeps the teacher's row.
"""

from __future__ import annotations

import inspect
import json
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.loose_schemas import (
    AnswerPoint,
    MarkScheme,
    MarkSchemeMetadata,
    PaperType,
    Question,
    QuestionType,
    SchemeFormat,
)
from lemely.core.loose_schemas import SessionMonth as SchemeSessionMonth
from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import (
    Change,
    ChangeRow,
    ReferenceConflict,
    ReferenceInvalid,
    Row,
    RowQuery,
    RowState,
)
from lemely.runtime.config import DatabaseSettings

import_all_models()

DS = REGISTRY["mark_schemes"]
TEACHER = "teacher"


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
    dbname = f"lemely_refms_{uuid.uuid4().hex[:12]}"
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
                "TRUNCATE subjects, papers, mark_schemes, syllabus_papers, "
                "reference_changesets, users CASCADE"
            )
        )
        conn.execute(
            sa.text("INSERT INTO subjects (code, name, board) VALUES ('0625', 'Physics', 'caie')")
        )
        conn.execute(
            sa.text(
                "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, "
                "duration_minutes, total_marks, practical, source_document, source_url, "
                "syllabus_version) VALUES ('caie', '0625', 1, 'Multiple Choice (Core)', 45, 4, "
                "false, 'syllabus.pdf', 'https://www.cambridgeinternational.org/s.pdf', '2023')"
            )
        )
    return sessionmaker(bind=engine, expire_on_commit=False)


def _changeset(session: Session) -> str:
    return str(
        session.execute(
            sa.text(
                "INSERT INTO reference_changesets "
                "(kind, datasets, summary, reason, request_id, request_sha256) "
                "VALUES ('publish', ARRAY['mark_schemes'], '{}'::jsonb, 'test', "
                "gen_random_uuid(), repeat('a', 64)) RETURNING id"
            )
        ).scalar_one()
    )


def _scheme(
    *,
    paper: int = 1,
    variant: int = 1,
    year: int | None = 2023,
    marks: int = 2,
    point: str = "correct",
) -> MarkScheme:
    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Physics",
            subject_code="0625",
            paper_number=paper,
            paper_variant=variant,
            session_month=SchemeSessionMonth("May/June"),
            session_year=year,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=2 * marks,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            Question(
                id=str(n),
                marks=marks,
                type=QuestionType.RECALL,
                answer_points=[AnswerPoint(id="p1", point=point, marks=marks)],
            )
            for n in (1, 2)
        ],
    )


def row(
    *,
    paper: int = 1,
    variant: int = 1,
    year: int | None = 2023,
    marks: int = 2,
    point: str = "correct",
    **over: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "board": "caie",
        "subjectCode": "0625",
        "sessionMonth": "may_june",
        "sessionYear": year,
        "paperNumber": paper,
        "paperVariant": variant,
        "maximumMark": 2 * marks,
        "scheme": _scheme(
            paper=paper, variant=variant, year=year, marks=marks, point=point
        ).model_dump(mode="json"),
        "sourceDocument": None,
    }
    value.update(over)
    return value


def _upsert(value: dict[str, Any]) -> Change:
    return Change(dataset="mark_schemes", key=DS.key(value), op="upsert", payload=value)


def _delete(value: dict[str, Any]) -> Change:
    return Change(dataset="mark_schemes", key=DS.key(value), op="delete", payload=None)


def _state(session: Session, value: dict[str, Any]) -> RowState | None:
    key = DS.key(value)
    return DS.state(session, [key], lock=False).get(key_id(key))


def _errors(session: Session, changes: list[Change]) -> list[str | None]:
    return [i.field for i in DS.validate(session, changes) if i.level == "error"]


def _warnings(session: Session, changes: list[Change]) -> list[str]:
    return [i.message for i in DS.validate(session, changes) if i.level == "warning"]


def _raw_rows(session: Session) -> list[tuple[Any, ...]]:
    """Every mark_schemes column, byte for byte (as JSON text)."""
    return [
        tuple(r)
        for r in session.execute(
            sa.text("SELECT row_to_json(m)::text FROM mark_schemes m ORDER BY id")
        ).all()
    ]


def _insert_scheme(
    session: Session,
    *,
    provenance: str | None,
    source_document: str | None = None,
    year: int | None = 2023,
    paper: int = 1,
) -> None:
    paper_id = session.execute(
        sa.text(
            "INSERT INTO papers (board, subject_code, session_month, session_year, "
            "paper_number, paper_variant) VALUES ('caie', '0625', 'may_june', :y, :p, 1) "
            "RETURNING id"
        ),
        {"y": year, "p": paper},
    ).scalar_one()
    session.execute(
        sa.text(
            "INSERT INTO mark_schemes (paper_id, maximum_mark, parsed_payload, provenance, "
            "source_document) VALUES (:p, 4, CAST(:j AS jsonb), :v, :d)"
        ),
        {
            "p": paper_id,
            "j": _scheme(paper=paper, year=year).model_dump_json(),
            "v": provenance,
            "d": source_document,
        },
    )


# ---------------------------------------------------------------------------
# Round trip.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", ["add", "change", "delete"])
def test_apply_then_restore_returns_the_exact_state(sm: sessionmaker[Session], op: str) -> None:
    repo = SchemeCorpusRepository(sm)
    if op != "add":
        repo.store_corpus(_scheme(), provenance="corpus:abc")
    with sm() as s:
        before_rows = _raw_rows(s)
        before = _state(s, row())
        papers_before = s.execute(sa.text("SELECT count(*) FROM papers")).scalar_one()
    change = (
        _delete(row())
        if op == "delete"
        else _upsert(row(point="edited" if op == "change" else "correct"))
    )
    with sm.begin() as s:
        assert [i for i in DS.validate(s, [change]) if i.level == "error"] == []
        cs = _changeset(s)
        DS.state(s, [change.key], lock=True)
        done = DS.apply(s, [change], owner=cs)
    assert len(done) == 1
    assert done[0].before == before
    with sm() as s:
        live = _state(s, row())
        assert done[0].after == live
    if op == "delete":
        assert live is None
    else:
        assert live is not None
        assert live.owner == f"admin:{cs}"
        assert live.row == change.payload
    with sm.begin() as s:
        restored = DS.restore(s, done)
    assert restored[0].after == before
    with sm() as s:
        if op == "add":
            assert _raw_rows(s) == []
            # D17: a paper a publish created stays after the rollback.
            assert (
                s.execute(sa.text("SELECT count(*) FROM papers")).scalar_one() == papers_before + 1
            )
        else:
            restored_state = _state(s, row())
            assert restored_state == before
            assert restored_state is not None
            assert restored_state.owner == "corpus:abc"
            assert len(_raw_rows(s)) == len(before_rows)


def test_source_document_is_never_written(sm: sessionmaker[Session]) -> None:
    SchemeCorpusRepository(sm).store_corpus(_scheme(), provenance="corpus:abc")
    with sm.begin() as s:
        cs = _changeset(s)
        DS.apply(s, [_upsert(row(point="edited"))], owner=cs)
    with sm() as s:
        assert s.execute(sa.text("SELECT source_document FROM mark_schemes")).scalar_one() is None
        assert _errors(s, [_upsert(row(sourceDocument="schemes/x.pdf"))]) == ["sourceDocument"]


# ---------------------------------------------------------------------------
# D6: teacher schemes are protected.
# ---------------------------------------------------------------------------


PROTECTED = [
    pytest.param(None, None, id="provenance-null"),
    pytest.param("teacher_upload:deterministic", None, id="teacher-upload"),
    pytest.param("question_bank", None, id="question-bank"),
    pytest.param("corpus:x", "schemes/teacher.pdf", id="corpus-with-source-document"),
]


@pytest.mark.parametrize(("provenance", "source_document"), PROTECTED)
def test_protected(
    sm: sessionmaker[Session], provenance: str | None, source_document: str | None
) -> None:
    with sm.begin() as s:
        _insert_scheme(s, provenance=provenance, source_document=source_document)
    with sm() as s:
        original = _raw_rows(s)
        state = _state(s, row())
        assert state is not None
        assert DS.protected(state) == TEACHER
        listed = DS.list(s, RowQuery(status="locked")).rows
        assert [r.locked_reason for r in listed] == [TEACHER]
        assert DS.list(s, RowQuery(status="live")).total == 0

    for change in (_upsert(row(marks=1)), _delete(row())):
        with sm.begin() as s:
            cs = _changeset(s)
            with pytest.raises(ReferenceConflict) as exc:
                DS.apply(s, [change], owner=cs)
            assert exc.value.code == "protected_row"

    corpus_before = RowState(row=row(marks=1), owner="corpus:old")
    with sm.begin() as s, pytest.raises(ReferenceConflict) as exc:
        DS.restore(
            s,
            [
                ChangeRow(
                    dataset="mark_schemes", key=DS.key(row()), before=corpus_before, after=state
                )
            ],
        )
    assert exc.value.code == "protected_row"
    with sm.begin() as s, pytest.raises(ReferenceConflict) as exc:
        DS.restore(
            s, [ChangeRow(dataset="mark_schemes", key=DS.key(row()), before=None, after=state)]
        )
    assert exc.value.code == "protected_row"

    with sm() as s:
        assert _raw_rows(s) == original


@pytest.mark.parametrize("provenance", ["corpus:abc", "admin:00000000-0000-0000-0000-000000000000"])
def test_corpus_and_admin_rows_are_writable(sm: sessionmaker[Session], provenance: str) -> None:
    with sm.begin() as s:
        _insert_scheme(s, provenance=provenance)
    with sm() as s:
        state = _state(s, row())
        assert state is not None
        assert DS.protected(state) is None


def test_store_corpus_never_overwrites_admin(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        cs = _changeset(s)
        DS.apply(s, [_upsert(row())], owner=cs)
        expected = _raw_rows(s)
    assert (
        SchemeCorpusRepository(sm).store_corpus(_scheme(marks=1), provenance="corpus:new") is None
    )
    with sm() as s:
        assert _raw_rows(s) == expected


def test_null_year_paper_is_locked(sm: sessionmaker[Session]) -> None:
    """D8: a paper with no session year has no unique key; listed, never written."""
    with sm.begin() as s:
        _insert_scheme(s, provenance="corpus:abc", year=None)
    with sm() as s:
        listed = DS.list(s, RowQuery()).rows
        assert [r.locked_reason for r in listed] == ["no_unique_key"]
        assert _errors(s, [_upsert(row(year=None))]) == ["sessionYear"]
        assert _errors(s, [_delete(row(year=None))]) == ["sessionYear"]
    with sm.begin() as s, pytest.raises(ValueError, match="year"):
        DS.apply(s, [_delete(row(year=None))], owner=_changeset(s))


# ---------------------------------------------------------------------------
# Validation.
# ---------------------------------------------------------------------------


def test_valid_scheme_is_accepted(sm: sessionmaker[Session]) -> None:
    with sm() as s:
        assert _errors(s, [_upsert(row())]) == []
        assert _warnings(s, [_upsert(row())]) == []


def test_scheme_must_parse(sm: sessionmaker[Session]) -> None:
    broken = row()
    broken["scheme"] = {**broken["scheme"], "questions": []}
    with sm() as s:
        assert _errors(s, [_upsert(broken)]) == ["scheme"]


def test_metadata_identity_must_equal_the_key(sm: sessionmaker[Session]) -> None:
    other = row()
    other["scheme"] = _scheme(variant=2).model_dump(mode="json")
    with sm() as s:
        assert _errors(s, [_upsert(other)]) == ["scheme"]


def test_the_pydantic_floor_has_model_validate_extra() -> None:
    """``rules`` passes ``extra="forbid"`` to ``model_validate``, which pydantic added in 2.12:
    on 2.11 every scheme would raise ``TypeError``. Installed and declared floors both hold it."""
    import tomllib

    import pydantic

    deps = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text("utf-8"))
    (spec,) = [d for d in deps["project"]["dependencies"] if d.startswith("pydantic>")]
    floor = tuple(int(n) for n in spec.split(">=")[1].split(",")[0].split(".")[:2])
    assert floor >= (2, 12), spec
    assert "extra" in inspect.signature(pydantic.BaseModel.model_validate).parameters


def test_maximum_mark_must_equal_metadata(sm: sessionmaker[Session]) -> None:
    with sm() as s:
        assert _errors(s, [_upsert(row(maximumMark=5))]) == ["maximumMark"]


def test_maximum_mark_must_equal_syllabus_total(sm: sessionmaker[Session]) -> None:
    with sm() as s:
        # Paper 1 totals 4 marks in the syllabus; a consistent 2-mark scheme is still refused.
        assert _errors(s, [_upsert(row(marks=1))]) == ["maximumMark"]


def test_a_maximum_mark_written_as_text_meets_the_syllabus_check_too(
    sm: sessionmaker[Session],
) -> None:
    """``"2.0"`` passes the scheme's own (lax) check as 2; the total check must read it so."""
    textual = row(marks=1)
    textual["scheme"]["metadata"]["maximum_mark"] = "2.0"
    with sm() as s:
        assert _errors(s, [_upsert(textual)]) == ["maximumMark"]


def test_unknown_syllabus_paper_warns(sm: sessionmaker[Session]) -> None:
    with sm() as s:
        assert _errors(s, [_upsert(row(paper=2))]) == []
        warnings = _warnings(s, [_upsert(row(paper=2))])
    assert len(warnings) == 1
    assert "total" in warnings[0]


# The catalogue holds the 2025-2027 syllabus totals; the 2019-2024 0580 schemes
# carry the earlier syllabus's totals (paper 1 to 4: 56, 70, 104, 130).
_SYLLABUS_2025 = {1: 80, 2: 100, 3: 80, 4: 100}
_SYLLABUS_EARLIER = {1: 56, 2: 70, 3: 104, 4: 130}


@pytest.fixture
def maths(sm: sessionmaker[Session]) -> sessionmaker[Session]:
    """``sm`` plus 0580 (2025-2027 totals) and 0610 (paper 1 totals 40)."""
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name, board) VALUES "
                "('0580', 'Mathematics', 'caie'), ('0610', 'Biology', 'caie')"
            )
        )
        rows = [("0580", n, total) for n, total in _SYLLABUS_2025.items()] + [("0610", 1, 40)]
        for code, number, total in rows:
            s.execute(
                sa.text(
                    "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, "
                    "duration_minutes, total_marks, practical, source_document, source_url, "
                    "syllabus_version) VALUES ('caie', :c, :n, 'Paper', 45, :t, false, "
                    "'syllabus.pdf', 'https://www.cambridgeinternational.org/s.pdf', '2025-2027')"
                ),
                {"c": code, "n": number, "t": total},
            )
    return sm


def _subject_row(code: str, paper: int, year: int | None, maximum: int) -> dict[str, Any]:
    """A consistent scheme of ``code`` (its own and its metadata's maximum is ``maximum``)."""
    assert maximum % 2 == 0  # ``row`` builds two questions of ``maximum / 2`` marks
    value = row(paper=paper, year=year, marks=maximum // 2, subjectCode=code)
    value["scheme"]["metadata"]["subject_code"] = code
    return value


def _total_errors(sm: sessionmaker[Session], *args: Any, **kwargs: Any) -> list[str | None]:
    with sm() as s:
        return _errors(s, [_upsert(_subject_row(*args, **kwargs))])


@pytest.mark.parametrize(
    ("paper", "year", "maximum", "ok"),
    [
        (1, 2024, 56, True),  # the earlier syllabus's total, before the catalogue's syllabus
        (1, 2025, 56, False),  # the earlier total, from the first session of the new syllabus
        (1, 2024, 80, False),  # the new total before the new syllabus
        (1, 2025, 80, True),
        (1, 2019, 56, True),
        (3, 2024, 104, True),
        (3, 2024, 130, False),  # paper 4's earlier total on paper 3
        (3, 2025, 104, False),
        (3, 2025, 80, True),
        (2, 2023, 70, True),
        (2, 2026, 70, False),
        (2, 2026, 100, True),
        (4, 2024, 130, True),
        (4, 2025, 130, False),
        (4, 2025, 100, True),
    ],
)
def test_0580_totals_follow_the_syllabus_of_the_session(
    maths: sessionmaker[Session], paper: int, year: int, maximum: int, ok: bool
) -> None:
    assert _total_errors(maths, "0580", paper, year, maximum) == ([] if ok else ["maximumMark"])


def test_0580_without_a_session_year_keeps_the_strict_total(maths: sessionmaker[Session]) -> None:
    with maths() as s:
        value = _subject_row("0580", 1, None, 56)
        issues = DS.validate(s, [_upsert(value)])
    assert [i.field for i in issues if i.level == "error" and i.field == "maximumMark"] == [
        "maximumMark"
    ]


@pytest.mark.parametrize("year", [2019, 2024, 2025, 2026])
def test_other_subjects_keep_the_catalogue_total(maths: sessionmaker[Session], year: int) -> None:
    assert _total_errors(maths, "0610", 1, year, 56) == ["maximumMark"]  # 0610 paper 1 totals 40
    assert _total_errors(maths, "0610", 1, year, 40) == []


def test_the_0580_era_rule_holds_when_a_publish_changes_the_paper_total(
    maths: sessionmaker[Session],
) -> None:
    """The publish re-checks with the paper's changed total as context: same rule."""
    from tests.test_reference_datasets import paper

    def errors(year: int, maximum: int) -> list[str | None]:
        value = paper(subjectCode="0580", paperNumber=1, totalMarks=90)
        change = Change(
            dataset="catalogue",
            key=REGISTRY["catalogue"].key(value),
            op="upsert",
            payload=value,
        )
        scheme = _upsert(_subject_row("0580", 1, year, maximum))
        with maths() as s:
            issues = DS.validate(s, [scheme], context=[change])
        return [i.field for i in issues if i.level == "error"]

    assert errors(2024, 56) == []  # the paper's new total does not reach back to 2024
    assert errors(2024, 90) == ["maximumMark"]
    assert errors(2025, 90) == []
    assert errors(2025, 56) == ["maximumMark"]
    assert errors(2025, 80) == ["maximumMark"]  # the paper's old total, replaced in this publish


def test_the_0580_era_rule_still_warns_when_no_syllabus_paper_exists(
    maths: sessionmaker[Session],
) -> None:
    """With no catalogue paper there is nothing to check against, in any session."""
    with maths.begin() as s:
        s.execute(sa.text("DELETE FROM syllabus_papers WHERE subject_code = '0580'"))
    with maths() as s:
        old = DS.validate(s, [_upsert(_subject_row("0580", 1, 2024, 56))])
        new = DS.validate(s, [_upsert(_subject_row("0580", 1, 2025, 80))])
    assert [i.level for i in old] == ["warning"]
    assert [i.level for i in new] == ["warning"]


def test_subject_must_exist(sm: sessionmaker[Session]) -> None:
    other = row(subjectCode="0580")
    other["scheme"]["metadata"]["subject_code"] = "0580"
    with sm() as s:
        assert _errors(s, [_upsert(other)]) == ["subjectCode"]
        count = s.execute(sa.text("SELECT count(*) FROM subjects")).scalar_one()
    with sm.begin() as s, pytest.raises(ReferenceInvalid) as raised:
        DS.apply(s, [_upsert(other)], owner=_changeset(s))
    assert raised.value.field == "subjectCode"
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM subjects")).scalar_one() == count


def test_board_must_be_caie(sm: sessionmaker[Session]) -> None:
    with sm() as s:
        assert "board" in _errors(s, [_upsert(row(board="edexcel"))])


def test_insert_over_a_row_that_appeared_is_refused(sm: sessionmaker[Session]) -> None:
    """A key the publish locked as absent must not overwrite a row that appeared."""
    with sm.begin() as s:
        DS.state(s, [DS.key(row())], lock=True)
        with sm.begin() as other:
            _insert_scheme(other, provenance="corpus:late")
        with pytest.raises(ReferenceConflict) as exc:
            DS.apply(s, [_upsert(row())], owner=_changeset(s))
    assert exc.value.code == "rows_changed"


# ---------------------------------------------------------------------------
# A teacher upload racing a publish wins (real connections, both orders).
# ---------------------------------------------------------------------------


def _wait_for_lock_waiter(
    engine: sa.Engine, errors: list[BaseException], timeout: float = 60.0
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
                raise errors[0]
            time.sleep(0.05)
    raise AssertionError("the second writer never waited for the row lock")


def _teacher_scheme_on_disk(sm: sessionmaker[Session]) -> tuple[str | None, int]:
    with sm() as s:
        provenance, mark = s.execute(
            sa.text("SELECT provenance, maximum_mark FROM mark_schemes")
        ).one()
    return provenance, mark


def test_teacher_upload_racing_a_publish_wins_when_the_publish_locks_first(
    sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    repo = SchemeCorpusRepository(sm)
    repo.store_corpus(_scheme(), provenance="corpus:abc")
    errors: list[BaseException] = []
    with ThreadPoolExecutor(max_workers=1) as pool, sm() as s:
        s.begin()
        cs = _changeset(s)
        DS.state(s, [DS.key(row())], lock=True)
        done = DS.apply(s, [_upsert(row(marks=2))], owner=cs)

        def teacher() -> None:
            try:
                repo.store(_scheme(marks=2), provenance="teacher_upload:deterministic")
            except BaseException as exc:
                errors.append(exc)
                raise

        future = pool.submit(teacher)
        _wait_for_lock_waiter(engine, errors)
        s.commit()
        future.result(timeout=60)
    assert _teacher_scheme_on_disk(sm)[0] == "teacher_upload:deterministic"
    # The publish finished first and can no longer be rolled back.
    with sm.begin() as s, pytest.raises(ReferenceConflict) as exc:
        DS.restore(s, done)
    assert exc.value.code == "protected_row"
    assert _teacher_scheme_on_disk(sm)[0] == "teacher_upload:deterministic"


def test_teacher_upload_racing_a_publish_wins_when_the_teacher_locks_first(
    sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    SchemeCorpusRepository(sm).store_corpus(_scheme(), provenance="corpus:abc")
    with sm() as s:
        live = _state(s, row())
    teacher_engine = create_engine(engine.url, pool_size=1)
    paused = threading.Event()
    release = threading.Event()

    @sa.event.listens_for(teacher_engine, "after_cursor_execute")
    def _pause(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO MARK_SCHEMES"):
            paused.set()
            release.wait(60)

    teacher_repo = SchemeCorpusRepository(sessionmaker(bind=teacher_engine))
    errors: list[BaseException] = []

    def publish() -> None:
        try:
            with sm.begin() as s:
                cs = _changeset(s)
                assert DS.state(s, [DS.key(row())], lock=False) == {key_id(DS.key(row())): live}
                DS.state(s, [DS.key(row())], lock=True)
                DS.apply(s, [_upsert(row(marks=2))], owner=cs)
        except BaseException as exc:
            errors.append(exc)
            raise

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            teacher = pool.submit(
                teacher_repo.store, _scheme(marks=2), provenance="teacher_upload:x"
            )
            assert paused.wait(60)
            publisher = pool.submit(publish)
            _wait_for_lock_waiter(engine, errors)
            release.set()
            teacher.result(timeout=60)
            with pytest.raises(ReferenceConflict) as exc:
                publisher.result(timeout=60)
    finally:
        release.set()
        teacher_engine.dispose()
    assert exc.value.code == "protected_row"
    assert _teacher_scheme_on_disk(sm)[0] == "teacher_upload:x"


def test_export_carries_no_owner(sm: sessionmaker[Session]) -> None:
    SchemeCorpusRepository(sm).store_corpus(_scheme(), provenance="corpus:abc")
    with sm() as s:
        exported = list(DS.export(s))
    assert len(exported) == 1
    assert "provenance" not in exported[0]
    assert "owner" not in exported[0]
    assert exported[0]["maximumMark"] == 4


# ---------------------------------------------------------------------------
# Review fixes.
# ---------------------------------------------------------------------------


def test_list_rows_carry_no_scheme_payload(sm: sessionmaker[Session]) -> None:
    """The scheme travels only on the single-row endpoint; ``q`` matches key
    fields and metadata, never answer text."""
    value = row()
    with sm.begin() as s:
        _insert_scheme(s, provenance="corpus:abc")
        key = DS.key(value)
        s.execute(
            sa.text(
                "INSERT INTO reference_drafts (dataset, key_id, natural_key, op, payload, origin) "
                "VALUES ('mark_schemes', :kid, CAST(:key AS jsonb), 'upsert', "
                "CAST(:payload AS jsonb), 'admin')"
            ),
            {"kid": key_id(key), "key": json.dumps(key), "payload": json.dumps(value)},
        )
    with sm() as s:
        [listed] = DS.list(s, RowQuery()).rows
        assert "scheme" not in listed.row
        assert listed.draft is not None
        assert "scheme" not in (listed.draft.get("payload") or {})
        assert listed.row["paperNumber"] == 1
        assert DS.list(s, RowQuery(q="correct")).total == 0  # answer-point text
        assert DS.list(s, RowQuery(q="0625")).total == 1
        assert DS.list(s, RowQuery(q="Physics")).total == 1  # metadata.subject


def test_subject_may_be_added_in_the_same_request(sm: sessionmaker[Session]) -> None:
    value = row() | {"subjectCode": "0580"}
    value["scheme"] = dict(value["scheme"])
    value["scheme"]["metadata"] = dict(value["scheme"]["metadata"]) | {"subject_code": "0580"}
    maths = Change(
        dataset="catalogue",
        key={"kind": "subject", "code": "0580"},
        op="upsert",
        payload={
            "kind": "subject",
            "code": "0580",
            "name": "Mathematics",
            "board": "caie",
            "active": True,
            "qualificationLevel": "igcse",
            "syllabusVersion": None,
            "sourceUrl": None,
        },
    )
    with sm() as s:
        assert "subjectCode" in _errors(s, [_upsert(value)])
        issues = DS.validate(s, [_upsert(value)], context=[maths])
    assert "subjectCode" not in [i.field for i in issues if i.level == "error"]


# ---------------------------------------------------------------------------
# The stored payload is the validated scheme; the paper total may change in the same publish.
# ---------------------------------------------------------------------------


def test_scheme_with_an_unknown_field_is_refused(sm: sessionmaker[Session]) -> None:
    typo = row()
    point = typo["scheme"]["questions"][0]["answer_points"][0]
    point["acceptable_altternatives"] = point.pop("acceptable_alternatives", [])
    extra = row()
    extra["scheme"]["notes"] = "not part of a scheme"
    with sm() as s:
        assert _errors(s, [_upsert(typo)]) == ["scheme"]
        assert _errors(s, [_upsert(extra)]) == ["scheme"]


def test_stored_scheme_is_the_validated_model(sm: sessionmaker[Session]) -> None:
    """``marks: "2"`` is stored as 2, and the grading loader reads what was stored."""
    value = row()
    value["scheme"]["questions"][0]["marks"] = "2"
    with sm.begin() as s:
        assert _errors(s, [_upsert(value)]) == []
        DS.apply(s, [_upsert(value)], owner=_changeset(s))
    with sm() as s:
        stored = s.execute(sa.text("SELECT parsed_payload FROM mark_schemes")).scalar_one()
    assert stored == _scheme().model_dump(mode="json")
    assert MarkScheme.model_validate(stored) == _scheme()


def _paper_total(total: int | None) -> Change:
    from tests.test_reference_datasets import paper

    value = paper(subjectCode="0625", totalMarks=total)
    key = REGISTRY["catalogue"].key(value)
    if total is None:
        return Change(dataset="catalogue", key=key, op="delete", payload=None)
    return Change(dataset="catalogue", key=key, op="upsert", payload=value)


def test_maximum_mark_uses_a_paper_total_changed_in_the_same_publish(
    sm: sessionmaker[Session],
) -> None:
    def issues(scheme: dict[str, Any], paper_change: Change) -> list[Any]:
        with sm() as s:
            return DS.validate(s, [_upsert(scheme)], context=[paper_change])

    # The live syllabus paper totals 4; this publish makes it 2.
    assert [i.field for i in issues(row(marks=1), _paper_total(2)) if i.level == "error"] == []
    assert [i.field for i in issues(row(), _paper_total(2)) if i.level == "error"] == [
        "maximumMark"
    ]
    removed = issues(row(), _paper_total(None))
    assert [i.level for i in removed] == ["warning"]


def _old_page(session: Session, query: RowQuery) -> list[Row]:
    """The page the list endpoint served before it stopped reading every scheme."""
    from lemely.reference_admin.canonical import canonical_json, state_sha256
    from lemely.reference_admin.datasets._table import _sort_key

    rows: list[Row] = []
    for kind in DS.kinds:  # type: ignore[attr-defined]
        for raw in session.execute(kind.select()).mappings():
            live = kind.live_from(raw)
            value = live.state.row
            if query.subject_code is not None and value.get("subjectCode") != query.subject_code:
                continue
            key = kind.key_of(value)
            rows.append(
                Row(
                    key_id=key_id(key),
                    key=key,
                    row=kind.list_row(value),
                    row_sha256=state_sha256(live.state),
                    owner=live.state.owner,
                    locked_reason=kind.protected(live.state),
                    draft=None,
                    updated_at=live.updated_at,
                )
            )
    rows.sort(key=lambda r: canonical_json(r.key))
    if query.sort is not None:
        field = query.sort
        present = [r for r in rows if (r.row or {}).get(field) is not None]
        absent = [r for r in rows if (r.row or {}).get(field) is None]
        present.sort(key=lambda r: _sort_key((r.row or {})[field]), reverse=query.descending)
        rows = present + absent
    return rows[(query.page - 1) * query.page_size : query.page * query.page_size]


def _five_schemes(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        for paper in (1, 2, 3, 4):
            _insert_scheme(s, provenance="corpus:abc", paper=paper)
        _insert_scheme(s, provenance="corpus:abc", paper=5, year=None)  # locked, null key


def test_list_reads_whole_schemes_only_for_the_page_it_returns(
    sm: sessionmaker[Session],
) -> None:
    _five_schemes(sm)
    seen: list[str] = []

    def record(*args: Any) -> None:
        seen.append(args[2])

    with sm() as s:
        bind = s.get_bind()
        sa.event.listen(bind, "before_cursor_execute", record)
        try:
            page = DS.list(s, RowQuery(sort="maximumMark", page=2, page_size=2))
        finally:
            sa.event.remove(bind, "before_cursor_execute", record)
        assert len(page.rows) == 2
        whole = [stmt for stmt in seen if "mark_schemes.parsed_payload AS scheme" in stmt]
        assert whole, seen
        assert all(" IN " in stmt for stmt in whole), whole
        live = DS.state(s, [r.key for r in page.rows], lock=False)
        from lemely.reference_admin.canonical import state_sha256

        assert [r.row_sha256 for r in page.rows] == [
            state_sha256(live[r.key_id]) for r in page.rows
        ]


@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("sort", [None, "maximumMark", "paperNumber", "sessionYear"])
def test_list_page_is_the_page_it_served_before(
    sm: sessionmaker[Session], sort: str | None, descending: bool
) -> None:
    _five_schemes(sm)
    with sm() as s:
        for page in (1, 2, 3):
            query = RowQuery(sort=sort, descending=descending, page=page, page_size=2)
            assert DS.list(s, query).rows == _old_page(s, query)
        query = RowQuery(subject_code="0625", page_size=200)
        assert DS.list(s, query).rows == _old_page(s, query)
        assert DS.list(s, RowQuery(subject_code="0606")).total == 0
        assert DS.list(s, RowQuery(session_month="no_such_month")).total == 0


def _levels(session: Session, changes: list[Change]) -> list[tuple[str | None, str]]:
    return [(i.field, i.level) for i in DS.validate(session, changes, staging=True)]


def test_draft_save_refuses_a_maximum_mark_the_syllabus_contradicts(
    sm: sessionmaker[Session],
) -> None:
    """The mismatch shows when the draft is saved, not first at publish."""
    with sm() as s:
        assert _levels(s, [_upsert(row(marks=1))]) == [("maximumMark", "error")]
        assert _levels(s, [_upsert(row())]) == []


def test_draft_save_only_warns_while_a_paper_total_draft_is_pending(
    sm: sessionmaker[Session],
) -> None:
    """The paper's total may change before publish; publish still refuses a mismatch."""
    paper_change = _paper_total(2)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO reference_drafts (dataset, key_id, natural_key, op, payload, origin) "
                "VALUES ('catalogue', :kid, CAST(:key AS jsonb), 'upsert', "
                "CAST(:payload AS jsonb), 'admin')"
            ),
            {
                "kid": key_id(paper_change.key),
                "key": json.dumps(paper_change.key),
                "payload": json.dumps(paper_change.payload),
            },
        )
    with sm() as s:
        assert _levels(s, [_upsert(row(marks=1))]) == [("maximumMark", "warning")]
        assert _errors(s, [_upsert(row(marks=1))]) == ["maximumMark"]
