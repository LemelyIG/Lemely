# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
"""CSV and JSON imports of the reference admin console.

An import turns a file into drafts, all or nothing. It never deletes a row the
file does not mention, and the preview hash pins both the file and every row it
targets, so a commit after anything moved is refused.
"""

from __future__ import annotations

import csv
import io
import json
import threading
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin.drafts import save_draft
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.imports import commit_import, preview_import
from lemely.reference_admin.limits import IMPORT_MAX_ROWS
from tests.reference_admin_db import (  # fixtures
    admin,
    audit_rows,
    ds,
    engine,
    live_sha,
    sm,
)
from tests.test_reference_datasets import exam_date, subject
from tests.test_reference_mark_schemes import row as scheme_row

DATES = "exam_dates"
DATE_COLUMNS = list(exam_date())
CATALOGUE_COLUMNS = [
    "kind",
    "code",
    "name",
    "board",
    "active",
    "qualificationLevel",
    "syllabusVersion",
    "sourceUrl",
    "subjectCode",
    "paperNumber",
    "tier",
    "durationMinutes",
    "totalMarks",
    "practical",
    "sourceDocument",
    "parentCode",
    "strong",
    "keywords",
]


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value)


def _csv(rows: list[dict[str, Any]], columns: list[str] | None = None) -> str:
    out = io.StringIO()
    names = columns or list(rows[0])
    writer = csv.DictWriter(out, fieldnames=names, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({name: _cell(row.get(name)) for name in names})
    return out.getvalue()


def _insert_date(sm: sessionmaker[Session], variant: str = "11") -> None:
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO exam_dates (subject_code, session_month, session_year, paper_number, "
                "paper_variant, zone, exam_date, starts_at_local, duration_minutes, source) "
                "VALUES ('0606', 'may_june', 2025, 1, :v, '3', '2025-05-02', '09:00', 120, :src)"
            ),
            {"v": variant, "src": exam_date()["source"]},
        )


def _drafts(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    with sm() as s:
        return [
            dict(r)
            for r in s.execute(
                sa.text(
                    "SELECT key_id, op, payload, base_sha256, origin, import_id, status "
                    "FROM reference_drafts ORDER BY key_id"
                )
            ).mappings()
        ]


def _commit(
    sm: sessionmaker[Session], admin_id: uuid.UUID, dataset: str, fmt: str, content: str
) -> Any:
    with sm() as s:
        preview = preview_import(s, dataset=dataset, format=fmt, content=content)  # type: ignore[arg-type]
    with sm.begin() as s:
        return commit_import(
            s,
            dataset=dataset,  # type: ignore[arg-type]
            format=fmt,  # type: ignore[arg-type]
            content=content,
            preview_sha256=preview.preview_sha256,
            admin_id=admin_id,
        )


def test_csv_import_drafts_added_and_changed_rows_only(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _insert_date(sm, "11")
    _insert_date(sm, "12")
    _insert_date(sm, "13")  # not in the file: never deleted
    added = exam_date(paperVariant="21", examDate="2025-05-09")
    changed = exam_date(paperVariant="12", examDate="2025-05-03")
    unchanged = exam_date(paperVariant="11")
    content = _csv([added, changed, unchanged])
    with sm() as s:
        preview = preview_import(s, dataset=DATES, format="csv", content=content)
    assert preview.issues == []
    assert preview.counts == {"added": 1, "changed": 1, "unchanged": 1}
    assert [r.status for r in preview.rows] == ["added", "changed", "unchanged"]
    base_changed = live_sha(sm, DATES, changed)
    with sm.begin() as s:
        result = commit_import(
            s,
            dataset=DATES,
            format="csv",
            content=content,
            preview_sha256=preview.preview_sha256,
            admin_id=admin,
        )
    assert result.created == 2
    drafts = _drafts(sm)
    assert {d["op"] for d in drafts} == {"upsert"}
    assert {d["origin"] for d in drafts} == {"import"}
    assert {d["import_id"] for d in drafts} == {result.import_id}
    by_payload = {d["payload"]["paperVariant"]: d for d in drafts}
    assert by_payload["21"]["base_sha256"] is None
    assert by_payload["12"]["base_sha256"] == base_changed
    assert by_payload["12"]["payload"] == changed
    with sm() as s:
        [audit] = audit_rows(s)
        assert s.execute(sa.text("SELECT count(*) FROM exam_dates")).scalar_one() == 3
    assert (audit["action"], audit["target_kind"], audit["target_id"]) == (
        "reference.import",
        "reference_import",
        result.import_id,
    )
    assert "2025-05-09" not in json.dumps(audit["after"])


def test_utf8_bom_is_accepted(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    result = _commit(sm, admin, DATES, "csv", "\ufeff" + _csv([exam_date()]))
    assert result.created == 1


def test_json_import(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    result = _commit(sm, admin, DATES, "json", json.dumps([exam_date(), exam_date(zone="4")]))
    assert result.created == 2


def test_empty_csv_cell_is_null_never_keep(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_date(sm)
    _commit(sm, admin, DATES, "csv", _csv([exam_date(startsAtLocal=None)]))
    [draft] = _drafts(sm)
    assert draft["payload"]["startsAtLocal"] is None


@pytest.mark.parametrize(
    "content",
    [
        _csv([exam_date() | {"colour": "red"}]),  # unknown column
        _csv([exam_date()], columns=DATE_COLUMNS[:-1]),  # missing column: never "keep"
        "",  # no header
        "not json",
    ],
)
def test_malformed_files_are_refused(sm: sessionmaker[Session], content: str) -> None:
    fmt = "json" if content == "not json" else "csv"
    with sm() as s, pytest.raises(AdminError) as caught:
        preview_import(s, dataset=DATES, format=fmt, content=content)  # type: ignore[arg-type]
    assert (caught.value.code, caught.value.status) == ("invalid", 422)


@pytest.mark.parametrize("content", [json.dumps({"rows": []}), json.dumps(["x"])])
def test_json_must_be_a_list_of_rows(sm: sessionmaker[Session], content: str) -> None:
    with sm() as s, pytest.raises(AdminError) as caught:
        preview_import(s, dataset=DATES, format="json", content=content)
    assert caught.value.status == 422


def test_too_many_rows_are_refused(sm: sessionmaker[Session]) -> None:
    rows = [exam_date(paperVariant=str(n)) for n in range(IMPORT_MAX_ROWS + 1)]
    with sm() as s, pytest.raises(AdminError) as caught:
        preview_import(s, dataset=DATES, format="json", content=json.dumps(rows))
    assert (caught.value.code, caught.value.status) == ("invalid", 422)


def test_mark_schemes_import_json_only(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    with sm() as s, pytest.raises(AdminError) as caught:
        preview_import(s, dataset="mark_schemes", format="csv", content="board\ncaie\n")
    assert caught.value.status == 422
    result = _commit(sm, admin, "mark_schemes", "json", json.dumps([scheme_row()]))
    assert result.created == 1


def test_duplicate_key_in_the_file_is_a_row_issue(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    content = _csv([exam_date(), exam_date(examDate="2025-05-03")])
    with sm() as s:
        preview = preview_import(s, dataset=DATES, format="csv", content=content)
    assert [(i.row, i.field) for i in preview.issues] == [(1, "key")]
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        commit_import(
            s,
            dataset=DATES,
            format="csv",
            content=content,
            preview_sha256=preview.preview_sha256,
            admin_id=admin,
        )
    assert (caught.value.code, caught.value.status) == ("invalid", 422)
    assert _drafts(sm) == []
    with sm() as s:
        assert audit_rows(s) == []


def test_a_duplicate_key_stays_an_error_when_one_copy_matches_live(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The live row's copy must not downgrade the duplicate: the other copy would be staged."""
    _insert_date(sm, "11")
    content = _csv([exam_date(examDate="2025-05-03"), exam_date()])
    with sm() as s:
        preview = preview_import(s, dataset=DATES, format="csv", content=content)
    assert (1, "key", "error") in [(i.row, i.field, i.level) for i in preview.issues]
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        commit_import(
            s,
            dataset=DATES,
            format="csv",
            content=content,
            preview_sha256=preview.preview_sha256,
            admin_id=admin,
        )
    assert (caught.value.code, caught.value.status) == ("invalid", 422)
    assert _drafts(sm) == []


def test_pending_draft_on_a_key_is_a_row_issue(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    with sm.begin() as s:
        save_draft(
            s,
            dataset=DATES,
            op="upsert",
            key=ds(DATES).key(exam_date()),
            payload=exam_date(),
            base_sha256=None,
            draft_revision=None,
            origin="admin",
            admin_id=admin,
        )
    with sm() as s:
        preview = preview_import(
            s, dataset=DATES, format="csv", content=_csv([exam_date(zone="4"), exam_date()])
        )
    assert [(i.row, i.field) for i in preview.issues] == [(1, "key")]


def test_invalid_row_is_reported_and_blocks_everything(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    content = _csv([exam_date(zone="4"), exam_date(source="http://example.com/x.pdf")])
    with sm() as s:
        preview = preview_import(s, dataset=DATES, format="csv", content=content)
    assert [(i.row, i.field) for i in preview.issues] == [(1, "source")]
    with sm() as s, s.begin(), pytest.raises(AdminError):
        commit_import(
            s,
            dataset=DATES,
            format="csv",
            content=content,
            preview_sha256=preview.preview_sha256,
            admin_id=admin,
        )
    assert _drafts(sm) == []


def test_preview_is_stale_after_the_live_row_moves(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _insert_date(sm)
    content = _csv([exam_date(examDate="2025-05-03")])
    with sm() as s:
        preview = preview_import(s, dataset=DATES, format="csv", content=content)
    with sm.begin() as s:
        s.execute(sa.text("UPDATE exam_dates SET starts_at_local = '13:00'"))
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        commit_import(
            s,
            dataset=DATES,
            format="csv",
            content=content,
            preview_sha256=preview.preview_sha256,
            admin_id=admin,
        )
    assert (caught.value.code, caught.value.status) == ("preview_stale", 409)
    # A different file under the same preview hash is stale too.
    with sm() as s:
        fresh = preview_import(s, dataset=DATES, format="csv", content=content)
    with sm() as s, s.begin(), pytest.raises(AdminError) as caught:
        commit_import(
            s,
            dataset=DATES,
            format="csv",
            content=_csv([exam_date(examDate="2025-05-04")]),
            preview_sha256=fresh.preview_sha256,
            admin_id=admin,
        )
    assert caught.value.code == "preview_stale"
    assert _drafts(sm) == []


@pytest.mark.parametrize(
    "cell", ['=HYPERLINK("https://evil.example","x")', '\'=HYPERLINK("https://evil.example","x")']
)
def test_formula_text_is_stored_as_text(
    sm: sessionmaker[Session], admin: uuid.UUID, cell: str
) -> None:
    row = subject(name=cell)
    _commit(sm, admin, "catalogue", "csv", _csv([row], columns=CATALOGUE_COLUMNS))
    [draft] = _drafts(sm)
    # The export's leading quote is removed; the formula is plain text either way.
    assert draft["payload"]["name"] == '=HYPERLINK("https://evil.example","x")'


def test_cells_of_another_kind_must_be_empty(sm: sessionmaker[Session]) -> None:
    row = subject() | {"totalMarks": 80}
    with sm() as s:
        preview = preview_import(
            s, dataset="catalogue", format="csv", content=_csv([row], columns=CATALOGUE_COLUMNS)
        )
    assert [(i.row, i.field) for i in preview.issues] == [(0, "totalMarks")]


def test_nothing_to_import_creates_nothing(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_date(sm)
    result = _commit(sm, admin, DATES, "csv", _csv([exam_date()]))
    assert result.created == 0
    with sm() as s:
        assert audit_rows(s) == []


def test_teacher_row_is_a_row_issue(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme

    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    SchemeCorpusRepository(sm).store(_scheme(), provenance="teacher_upload:deterministic")
    content = json.dumps([scheme_row(point="admin")])
    with sm() as s:
        preview = preview_import(s, dataset="mark_schemes", format="json", content=content)
    assert [(i.row, i.field) for i in preview.issues if i.level == "error"] == [(0, "key")]
    with pytest.raises(AdminError) as caught:
        _commit(sm, admin, "mark_schemes", "json", content)
    assert caught.value.code == "invalid"
    assert _drafts(sm) == []


def test_json_with_a_repeated_field_is_refused(sm: sessionmaker[Session]) -> None:
    content = json.dumps([exam_date()])[:-2] + ', "source": "https://example.com/"}]'
    with sm() as s, pytest.raises(AdminError) as caught:
        preview_import(s, dataset=DATES, format="json", content=content)
    assert (caught.value.code, caught.value.status) == ("invalid", 422)


def test_oversized_file_is_refused(
    sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.reference_admin import imports

    monkeypatch.setattr(imports, "IMPORT_MAX_BYTES", 10)
    with sm() as s, pytest.raises(AdminError) as caught:
        preview_import(s, dataset=DATES, format="csv", content=_csv([exam_date()]))
    assert (caught.value.code, caught.value.status) == ("too_large", 413)


def test_draft_saved_while_the_import_commits_cancels_all_of_it(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    """The preview cannot see an uncommitted draft; the unique index still refuses the import."""
    from tests.test_reference_datasets import _wait_for_lock_waiter

    content = _csv([exam_date(), exam_date(zone="4")])
    errors: list[BaseException] = []

    def run() -> None:
        try:
            _commit(sm, admin, DATES, "csv", content)
        except BaseException as exc:  # surfaced below
            errors.append(exc)

    worker = threading.Thread(target=run)
    with sm() as s, s.begin():
        save_draft(
            s,
            dataset=DATES,
            op="upsert",
            key=ds(DATES).key(exam_date()),
            payload=exam_date(),
            base_sha256=None,
            draft_revision=None,
            origin="admin",
            admin_id=admin,
        )
        worker.start()
        _wait_for_lock_waiter(engine)
    worker.join(60)
    [error] = errors
    assert isinstance(error, AdminError)
    assert error.code == "invalid"
    assert [d["origin"] for d in _drafts(sm)] == ["admin"]
    with sm() as s:
        assert [a["action"] for a in audit_rows(s)] == ["reference.draft"]


def test_csv_json_cell_with_a_repeated_field_is_a_row_issue(sm: sessionmaker[Session]) -> None:
    """``{"A": 50, "A": 60}`` in a cell is not silently read as ``{"A": 60}``."""
    from tests.test_reference_datasets import component

    good = component(paperNumber=2)
    content = _csv([component(), good]).replace(
        json.dumps(component()["thresholds"]).replace('"', '""'), '{""A"": 50, ""A"": 60}', 1
    )
    with sm() as s:
        preview = preview_import(s, dataset="grade_boundaries", format="csv", content=content)
    errors = [i for i in preview.issues if i.level == "error"]
    assert {(i.row, i.field) for i in errors} == {(0, "thresholds")}
    assert "twice" in errors[0].message


def test_unchanged_legacy_row_does_not_block_the_import(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """An exported file goes back in: a live row today's rules refuse, left as it is, warns."""
    from tests.test_reference_changesets import _insert_component
    from tests.test_reference_datasets import component

    _insert_component(sm, thresholds={"A": 53.5})
    legacy = component(thresholds={"A": 53.5})
    content = _csv([legacy, component(paperNumber=2)])
    with sm() as s:
        preview = preview_import(s, dataset="grade_boundaries", format="csv", content=content)
    assert [r.status for r in preview.rows] == ["unchanged", "added"]
    assert [i.level for i in preview.issues if i.row == 0] != []
    assert [i for i in preview.issues if i.level == "error"] == []
    assert _commit(sm, admin, "grade_boundaries", "csv", content).created == 1
    # A changed row is still checked strictly.
    content = _csv([component(paperNumber=3, thresholds={"A": 53.5})])
    with sm() as s:
        preview = preview_import(s, dataset="grade_boundaries", format="csv", content=content)
    assert [(i.row, i.level) for i in preview.issues] == [(0, "error")]


def test_a_refused_row_cancels_drafts_the_import_already_staged(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The caller may keep its transaction after the refusal; nothing staged survives it."""
    from lemely.reference_admin import imports

    content = _csv([exam_date(), exam_date(zone="4")])
    with sm() as s:
        preview = preview_import(s, dataset=DATES, format="csv", content=content)
    real = imports.insert_draft
    calls: list[int] = []

    def second_is_taken(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real(*args, **kwargs) if len(calls) == 1 else None

    monkeypatch.setattr(imports, "insert_draft", second_is_taken)
    with sm() as s, s.begin():
        with pytest.raises(AdminError) as caught:
            commit_import(
                s,
                dataset=DATES,
                format="csv",
                content=content,
                preview_sha256=preview.preview_sha256,
                admin_id=admin,
            )
        assert caught.value.code == "invalid"
    assert len(calls) == 2
    assert _drafts(sm) == []


def _exported(sm: sessionmaker[Session], dataset: str) -> str:
    from lemely.reference_admin.export import stream

    with sm() as s:
        return b"".join(stream(s, ds(dataset), "csv")).decode()  # type: ignore[arg-type]


def _round_trip(sm: sessionmaker[Session], admin: uuid.UUID, dataset: str) -> None:
    """An exported file previews as unchanged, error-free, and imports nothing."""
    content = _exported(sm, dataset)
    with sm() as s:
        preview = preview_import(s, dataset=dataset, format="csv", content=content)  # type: ignore[arg-type]
    assert {r.status for r in preview.rows} == {"unchanged"}, preview.rows
    assert [i for i in preview.issues if i.level == "error"] == []
    assert _commit(sm, admin, dataset, "csv", content).created == 0
    assert _drafts(sm) == []


TEXTS = ["'=x", "'", "''", "'abc", "", "=1+1", "-5", "@a", "plain", "it's"]


def test_any_text_round_trips_through_a_csv_export(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """A leading quote is the export's escape, so text that starts with one, and
    the empty string (which an empty cell, meaning null, cannot carry), round-trip."""
    with sm.begin() as s:
        for n, text in enumerate(TEXTS):
            s.execute(
                sa.text("INSERT INTO subjects (code, name) VALUES (:c, :n)"),
                {"c": f"9{n:03d}", "n": text},
            )
    content = _exported(sm, "catalogue")
    with sm() as s:
        preview = preview_import(s, dataset="catalogue", format="csv", content=content)
    names = {r.payload["code"]: r.payload["name"] for r in preview.rows}
    assert {f"9{n:03d}": text for n, text in enumerate(TEXTS)}.items() <= names.items()
    _round_trip(sm, admin, "catalogue")


def test_export_of_locked_and_legacy_rows_imports_back_as_nothing(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    from tests.test_reference_changesets import _insert_component

    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO exam_dates (subject_code, session_month, session_year, "
                "paper_number, paper_variant, zone, exam_date, source) VALUES "
                "('0606', 'may_june', 2025, 1, '11', NULL, '2025-05-02', 'old')"
            )
        )
    _insert_date(sm, variant="12")
    _round_trip(sm, admin, DATES)
    _insert_component(sm, thresholds={"A": 53.5})
    _round_trip(sm, admin, "grade_boundaries")
