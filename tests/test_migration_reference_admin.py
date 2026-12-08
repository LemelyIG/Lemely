"""0064_reference_admin: changesets, drafts, corpus rows and the reference version trigger."""

from __future__ import annotations

import importlib.util
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.user_purge import execute_purge, plan_purge

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0064_reference_admin"
DOWN_REVISION = "0062_quiz_marking_claim"
NEW_TABLES = {
    "reference_changesets",
    "reference_change_rows",
    "reference_drafts",
    "reference_version",
    "corpus_files",
    "corpus_uploads",
}
OWNED_TABLES = ("component_thresholds", "option_thresholds", "exam_dates", "subjects")
WATCHED_TABLES = {
    "component_thresholds",
    "option_thresholds",
    "exam_dates",
    "mark_schemes",
    "subjects",
    "syllabus_papers",
    "subject_topics",
    "corpus_files",
}

_THRESHOLD = sa.text(
    "INSERT INTO component_thresholds (subject_code, session_month, session_year, paper_number, "
    "paper_variant, max_mark, thresholds, verified, source_url) VALUES ('0625', 'may_june', "
    ":year, 1, 1, 40, '{\"C\": 20}', true, 'https://example.invalid/gt.pdf')"
)


def _version(sm: sessionmaker[Session]) -> int:
    with sm() as s:
        return int(s.execute(sa.text("SELECT version FROM reference_version")).scalar_one())


def _subject(s: Session, code: str) -> None:
    s.execute(sa.text("INSERT INTO subjects (code, name) VALUES (:c, 'S')"), {"c": code})


def _scheme(s: Session, variant: int) -> None:
    """A teacher upload's write: one paper and its mark scheme."""
    paper = s.execute(
        sa.text(
            "INSERT INTO papers (subject_code, session_month, session_year, paper_number, "
            "paper_variant) VALUES ('0625', 'may_june', 2031, 1, :v) RETURNING id"
        ),
        {"v": variant},
    ).scalar_one()
    s.execute(
        sa.text(
            "INSERT INTO mark_schemes (paper_id, maximum_mark, parsed_payload, provenance) "
            "VALUES (:p, 40, '{}', 'teacher_upload:deterministic')"
        ),
        {"p": paper},
    )


def _changeset(
    s: Session, *, created_by: uuid.UUID | None = None, reverts: uuid.UUID | None = None
) -> uuid.UUID:
    changeset: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
            "request_sha256, created_by, reverts_id) VALUES (:k, ARRAY['grade_boundaries'], "
            "'{}', 'why', gen_random_uuid(), repeat('a', 64), :u, :r) RETURNING id"
        ),
        {"k": "rollback" if reverts else "publish", "u": created_by, "r": reverts},
    ).scalar_one()
    return changeset


def _draft(s: Session, *, key_id: str = "k", status: str = "pending") -> None:
    s.execute(
        sa.text(
            "INSERT INTO reference_drafts (dataset, key_id, natural_key, op, payload, origin, "
            "status) VALUES ('grade_boundaries', :k, '{}', 'upsert', '{}', 'admin', :s)"
        ),
        {"k": key_id, "s": status},
    )


def _change_row(s: Session, changeset: uuid.UUID, *, seq: int = 1, key_id: str = "k") -> None:
    s.execute(
        sa.text(
            "INSERT INTO reference_change_rows (changeset_id, seq, dataset, key_id, natural_key, "
            "before, after) VALUES (:c, :q, 'grade_boundaries', :k, '{}', NULL, '{}')"
        ),
        {"c": changeset, "q": seq, "k": key_id},
    )


def _user(s: Session, email: str) -> uuid.UUID:
    user: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO users (id, email, role) "
            "VALUES (gen_random_uuid(), :e, 'platform_admin') RETURNING id"
        ),
        {"e": email},
    ).scalar_one()
    return user


# ── The revision ─────────────────────────────────────────────────────────────


def test_one_head() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    assert len(scripts.get_heads()) == 1
    revision = scripts.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


def test_the_migrated_schema_matches_the_models(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as s:
        context = MigrationContext.configure(
            s.connection(), opts={"compare_type": True, "compare_server_default": True}
        )
        diff = compare_metadata(context, Base.metadata)
        for table in NEW_TABLES:
            checks = {c["name"] for c in sa.inspect(s.connection()).get_check_constraints(table)}
            declared = {
                str(c.name)
                for c in Base.metadata.tables[table].constraints
                if isinstance(c, sa.CheckConstraint)
            }
            assert checks == declared, table
    names = NEW_TABLES | {"admin_audit_log", "admin_changeset_id"}
    assert [d for d in diff if any(name in repr(d) for name in names)] == []


_TRIGGERS_SQL = sa.text(
    "SELECT c.relname, pg_get_triggerdef(t.oid), pg_get_functiondef(t.tgfoid) FROM pg_trigger t "
    "JOIN pg_class c ON c.oid = t.tgrelid WHERE NOT t.tgisinternal "
    "AND (t.tgname LIKE 'trg_reference%' OR t.tgname LIKE '%reference_version%' "
    "OR t.tgname = 'trg_admin_audit_log_append_only') ORDER BY 1, 2"
)

_IDENTITY_SQL = sa.text(
    "SELECT table_name, column_name, data_type, is_nullable, identity_generation "
    "FROM information_schema.columns WHERE table_schema = 'public' "
    "AND table_name LIKE 'reference%' AND is_identity = 'YES'"
)


def test_create_all_installs_the_same_triggers_and_version_row(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Databases built from the models (the test harness) enforce what the migration enforces."""
    engine = migrated_sessionmaker.kw["bind"]
    with engine.begin() as conn:
        migrated = conn.execute(_TRIGGERS_SQL).all()
        identity = conn.execute(_IDENTITY_SQL).all()
        conn.execute(sa.text("DROP SCHEMA public CASCADE"))
        conn.execute(sa.text("CREATE SCHEMA public"))
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        assert conn.execute(_TRIGGERS_SQL).all() == migrated
        assert conn.execute(_IDENTITY_SQL).all() == identity
        assert conn.execute(sa.text("SELECT id, version FROM reference_version")).all() == [(1, 1)]
    assert [tuple(row) for row in identity] == [
        ("reference_changesets", "position", "bigint", "NO", "ALWAYS")
    ]
    assert {row[0] for row in migrated} == WATCHED_TABLES | {
        "reference_change_rows",
        "reference_changesets",
        "admin_audit_log",
    }


# ── reference_version ────────────────────────────────────────────────────────


def test_version_starts_at_one_and_is_a_single_row(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    assert _version(migrated_sessionmaker) == 1
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as s:
        s.execute(sa.text("INSERT INTO reference_version (id, version) VALUES (2, 1)"))


def test_bump_once_per_transaction(migrated_sessionmaker: sessionmaker[Session]) -> None:
    before = _version(migrated_sessionmaker)
    with migrated_sessionmaker.begin() as s:
        for n in range(100):
            s.execute(_THRESHOLD, {"year": 1900 + n})
    assert _version(migrated_sessionmaker) == before + 1


def test_every_watched_table_bumps_on_insert_update_and_delete(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        _subject(s, "7777")
    inserts = {
        "component_thresholds": str(_THRESHOLD).replace(":year", "2050"),
        "option_thresholds": "INSERT INTO option_thresholds (subject_code, session_month, "
        "session_year, option_code, component_numbers, thresholds, source_url) "
        "VALUES ('0625', 'may_june', 2050, 'BX', '[21]', '{}', 'https://example.invalid/x')",
        "exam_dates": "INSERT INTO exam_dates (subject_code, session_month, session_year, "
        "paper_number, paper_variant, zone, exam_date, source) "
        "VALUES ('0625', 'may_june', 2050, 2, '22', '3', '2050-05-12', 's')",
        "subjects": "INSERT INTO subjects (code, name) VALUES ('8888', 'S')",
        "syllabus_papers": "INSERT INTO syllabus_papers (subject_code, paper_number, name, "
        "duration_minutes, total_marks, practical, source_document, source_url, "
        "syllabus_version) VALUES ('7777', 1, 'P', 60, 40, false, 'd', 'u', 'v')",
        "subject_topics": "INSERT INTO subject_topics (subject_code, code, name) "
        "VALUES ('7777', '1', 'T')",
        "corpus_files": "INSERT INTO corpus_files (sha256, kind, filename, content_type, bytes, "
        "origin) VALUES (repeat('b', 64), 'other', 'f', 'application/pdf', 1, 'admin')",
    }
    keys = {
        "component_thresholds": "session_year = 2050",
        "option_thresholds": "session_year = 2050",
        "exam_dates": "session_year = 2050",
        "mark_schemes": "provenance = 'teacher_upload:deterministic'",
        "subjects": "code = '8888'",
        "syllabus_papers": "subject_code = '7777'",
        "subject_topics": "subject_code = '7777'",
        "corpus_files": "kind = 'other'",
    }
    assert set(keys) == WATCHED_TABLES
    for table, where in keys.items():
        before = _version(sm)
        with sm.begin() as s:
            if table == "mark_schemes":
                _scheme(s, 9)
            else:
                s.execute(sa.text(inserts[table]))
        assert _version(sm) == before + 1, f"insert {table}"
        with sm.begin() as s:
            s.execute(sa.text(f"UPDATE {table} SET created_at = now() WHERE {where}"))  # noqa: S608
        assert _version(sm) == before + 2, f"update {table}"
        with sm.begin() as s:
            s.execute(sa.text(f"DELETE FROM {table} WHERE {where}"))  # noqa: S608
        assert _version(sm) == before + 3, f"delete {table}"


def test_rolled_back_write_does_not_bump(migrated_sessionmaker: sessionmaker[Session]) -> None:
    before = _version(migrated_sessionmaker)
    with migrated_sessionmaker() as s:
        s.execute(_THRESHOLD, {"year": 2050})
        s.rollback()
    assert _version(migrated_sessionmaker) == before


def test_on_conflict_do_nothing_does_not_bump(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as s:
        s.execute(_THRESHOLD, {"year": 2050})
    before = _version(migrated_sessionmaker)
    with migrated_sessionmaker.begin() as s:
        s.execute(sa.text(str(_THRESHOLD) + " ON CONFLICT DO NOTHING"), {"year": 2050})
    assert _version(migrated_sessionmaker) == before


def test_the_next_transaction_on_the_same_connection_bumps_again(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """The guard is transaction-local: a pooled connection must not stay "already bumped"."""
    before = _version(migrated_sessionmaker)
    with migrated_sessionmaker.kw["bind"].connect() as conn:
        setting = sa.text("SELECT current_setting('lemely.reference_bumped', true)")
        assert conn.execute(setting).scalar_one() is None  # never set: the guard sees NULL
        for n in range(3):
            conn.execute(_THRESHOLD, {"year": 2050 + n})
            conn.commit()
            assert conn.execute(setting).scalar_one() == ""  # reset, not NULL
            conn.rollback()
            conn.execute(_THRESHOLD, {"year": 2060 + n})
            conn.rollback()
    assert _version(migrated_sessionmaker) == before + 3


@pytest.mark.parametrize("immediate", [False, True])
def test_a_rolled_back_savepoint_does_not_suppress_a_later_bump(
    migrated_sessionmaker: sessionmaker[Session], immediate: bool
) -> None:
    """Immediate mode makes the bump (and its guard) happen inside the savepoint, then undoes it."""
    before = _version(migrated_sessionmaker)
    with migrated_sessionmaker.begin() as s:
        if immediate:
            s.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
        with pytest.raises(RuntimeError), s.begin_nested():
            s.execute(_THRESHOLD, {"year": 2050})
            raise RuntimeError
        s.execute(_THRESHOLD, {"year": 2051})
        s.execute(_THRESHOLD, {"year": 2052})
    assert _version(migrated_sessionmaker) == before + 1


def test_a_savepoint_rolled_back_after_the_only_write_does_not_bump(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    before = _version(migrated_sessionmaker)
    with migrated_sessionmaker.begin() as s, pytest.raises(RuntimeError), s.begin_nested():
        s.execute(_THRESHOLD, {"year": 2050})
        raise RuntimeError
    assert _version(migrated_sessionmaker) == before


def test_open_ingest_does_not_block_a_teacher_upload(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    before = _version(sm)
    with sm() as ingest:
        ingest.execute(_THRESHOLD, {"year": 2050})
        held = ingest.execute(
            sa.text(
                "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() "
                "AND relation = 'reference_version'::regclass"
            )
        ).scalar_one()
        assert held == 0, "the version row must not be locked before commit"
        with sm.begin() as teacher:
            teacher.execute(sa.text("SET LOCAL lock_timeout = '2s'"))
            _scheme(teacher, 1)
        assert _version(sm) == before + 1
        ingest.commit()
    assert _version(sm) == before + 2


# ── Changeset order ──────────────────────────────────────────────────────────

_REFERENCE_LOCK = sa.text("SELECT pg_advisory_xact_lock(hashtextextended('test_reference', 0))")


def test_position_follows_lock_order(migrated_sessionmaker: sessionmaker[Session]) -> None:
    """The transaction that began first waits for the lock: it is the newer change.

    ``created_at`` is the transaction's start, so it sorts these two the wrong way round.
    """
    sm = migrated_sessionmaker
    done: list[uuid.UUID] = []
    with sm() as first, sm() as second:
        first.execute(sa.text("SET LOCAL lock_timeout = '30s'"))
        pid = first.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
        second.execute(_REFERENCE_LOCK)

        def publish() -> None:
            first.execute(_REFERENCE_LOCK)
            done.append(_changeset(first))
            first.commit()

        waiter = threading.Thread(target=publish)
        waiter.start()
        try:
            deadline = time.monotonic() + 20
            with sm() as observer:
                while not observer.execute(
                    sa.text(
                        "SELECT count(*) FROM pg_locks "
                        "WHERE pid = :p AND locktype = 'advisory' AND NOT granted"
                    ),
                    {"p": pid},
                ).scalar_one():
                    assert time.monotonic() < deadline, "the first transaction never waited"
                    time.sleep(0.05)
            earlier = _changeset(second)
            second.commit()
        finally:
            second.rollback()
            waiter.join(30)
    (later,) = done
    with sm() as s:

        def ids(column: str) -> list[uuid.UUID]:
            return list(
                s.execute(
                    sa.text(f"SELECT id FROM reference_changesets ORDER BY {column}")  # noqa: S608
                ).scalars()
            )

        assert ids("position") == [earlier, later]
        assert ids("created_at") == [later, earlier]


def test_position_is_assigned_by_the_database_only(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        changeset = _changeset(s)
    with sm() as s:  # a rolled-back publish leaves a gap, never a reused position
        _changeset(s)
        s.rollback()
    with sm.begin() as s:
        _changeset(s)
        assert s.execute(
            sa.text("SELECT position FROM reference_changesets ORDER BY position")
        ).scalars().all() == [1, 3]
    with pytest.raises(DBAPIError, match="position"), sm.begin() as s:
        s.execute(
            sa.text("UPDATE reference_changesets SET position = 9 WHERE id = :c"), {"c": changeset}
        )
    unique = sa.inspect(sm.kw["bind"]).get_unique_constraints("reference_changesets")
    assert ["position"] in [u["column_names"] for u in unique]


def test_the_model_reads_the_position_the_database_assigned(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    from lemely.db.models.reference_admin import ReferenceChangeset

    with migrated_sessionmaker.begin() as s:
        rows = [
            ReferenceChangeset(
                kind="publish",
                datasets=[],
                summary={},
                reason="why",
                request_id=uuid.uuid4(),
                request_sha256="a" * 64,
            )
            for _ in range(2)
        ]
        for row in rows:
            s.add(row)
            s.flush()
        assert [row.position for row in rows] == [1, 2]


# ── Constraints ──────────────────────────────────────────────────────────────


def test_second_revert_of_a_changeset_violates_unique(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as s:
        original = _changeset(s)
        _changeset(s, reverts=original)
    with (
        pytest.raises(IntegrityError, match="uq_reference_changesets_reverts_id"),
        migrated_sessionmaker.begin() as s,
    ):
        _changeset(s, reverts=original)


def test_a_request_id_is_used_once(migrated_sessionmaker: sessionmaker[Session]) -> None:
    insert = sa.text(
        "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
        "request_sha256) VALUES ('publish', '{}', '{}', 'why', "
        "'00000000-0000-0000-0000-000000000001', repeat('a', 64))"
    )
    with migrated_sessionmaker.begin() as s:
        s.execute(insert)
    with (
        pytest.raises(IntegrityError, match="uq_reference_changesets_request_id"),
        migrated_sessionmaker.begin() as s,
    ):
        s.execute(insert)


def test_two_pending_drafts_for_a_key_violate_unique(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as s:
        _draft(s, status="discarded")
        _draft(s, status="published")
        _draft(s)
        _draft(s, key_id="other")
    with (
        pytest.raises(IntegrityError, match="uq_reference_drafts_pending_key"),
        migrated_sessionmaker.begin() as s,
    ):
        _draft(s)


def test_change_rows_refuse_update_and_delete(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as s:
        _change_row(s, _changeset(s))
    for statement in (
        "UPDATE reference_change_rows SET after = NULL",
        "DELETE FROM reference_change_rows",
    ):
        with (
            pytest.raises(DBAPIError, match="reference_change_rows is append-only"),
            migrated_sessionmaker.begin() as s,
        ):
            s.execute(sa.text(statement))


def test_changesets_are_append_only_except_for_a_deleted_author(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        admin = _user(s, "gone@example.com")
        other = _user(s, "other@example.com")
        original = _changeset(s, created_by=admin)
        rollback = _changeset(s, reverts=original)
        spare = _changeset(s)
    ids = {"o": original, "r": rollback, "s": spare, "u": other}
    for statement in (
        "UPDATE reference_changesets SET reason = 'edited' WHERE id = :o",
        "UPDATE reference_changesets SET kind = 'rollback', reverts_id = :r WHERE id = :s",
        "UPDATE reference_changesets SET reverts_id = :s WHERE id = :r",
        "UPDATE reference_changesets SET position = DEFAULT WHERE id = :o",
        "UPDATE reference_changesets SET created_by = :u WHERE id = :o",
        "UPDATE reference_changesets SET created_by = NULL, reason = 'x' WHERE id = :o",
        "DELETE FROM reference_changesets WHERE id = :s",
    ):
        with (
            pytest.raises(DBAPIError, match="reference_changesets is append-only"),
            sm.begin() as s,
        ):
            s.execute(sa.text(statement), ids)
    before = _changesets(sm)
    with sm.begin() as s:  # ON DELETE SET NULL is the one update allowed
        s.execute(sa.text("DELETE FROM users WHERE id = :u"), {"u": admin})
    after = _changesets(sm)
    assert after[original] == (*before[original][:-1], None)
    assert {k: v for k, v in after.items() if k != original} == {
        k: v for k, v in before.items() if k != original
    }


def _changesets(sm: sessionmaker[Session]) -> dict[uuid.UUID, tuple[object, ...]]:
    with sm() as s:
        rows = s.execute(
            sa.text(
                "SELECT id, position, kind, reason, reverts_id, request_id, created_at, created_by "
                "FROM reference_changesets"
            )
        )
        return {row[0]: tuple(row[1:]) for row in rows}


@pytest.mark.parametrize("kind", ["publish", "rollback"])
def test_only_a_rollback_names_the_changeset_it_reverts(
    migrated_sessionmaker: sessionmaker[Session], kind: str
) -> None:
    with migrated_sessionmaker.begin() as s:
        original = _changeset(s)
    with (
        pytest.raises(IntegrityError, match="ck_reference_changesets_rollback_names_target"),
        migrated_sessionmaker.begin() as s,
    ):
        s.execute(
            sa.text(
                "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
                "request_sha256, reverts_id) VALUES (:k, '{}', '{}', 'why', gen_random_uuid(), "
                "repeat('a', 64), :r)"
            ),
            {"k": kind, "r": original if kind == "publish" else None},
        )


def test_a_draft_status_is_one_of_three(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with (
        pytest.raises(IntegrityError, match="ck_reference_drafts_status_known"),
        migrated_sessionmaker.begin() as s,
    ):
        _draft(s, status="approved")


def test_a_writer_with_another_search_path_still_commits(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    before = _version(migrated_sessionmaker)
    with migrated_sessionmaker.begin() as s:
        s.execute(sa.text("SET LOCAL search_path = pg_catalog"))
        s.execute(
            sa.text(str(_THRESHOLD).replace("INTO ", "INTO public.", 1)),
            {"year": 2050},
        )
    assert _version(migrated_sessionmaker) == before + 1


def test_a_changeset_holds_a_key_once(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as s:
        changeset = _changeset(s)
        _change_row(s, changeset)
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as s:
        _change_row(s, changeset, seq=2)


@pytest.mark.parametrize(
    ("column", "value"), [("bytes", "0"), ("sha256", "'../x'"), ("kind", "'exe'")]
)
def test_corpus_file_checks(
    migrated_sessionmaker: sessionmaker[Session], column: str, value: str
) -> None:
    row = {
        "sha256": "repeat('b', 64)",
        "kind": "'other'",
        "filename": "'f'",
        "content_type": "'application/pdf'",
        "bytes": "1",
        "origin": "'admin'",
    } | {column: value}
    with pytest.raises(IntegrityError), migrated_sessionmaker.begin() as s:
        s.execute(
            sa.text(
                f"INSERT INTO corpus_files ({', '.join(row)}) "  # noqa: S608
                f"VALUES ({', '.join(row.values())})"
            )
        )


# ── Downgrade and purge ──────────────────────────────────────────────────────


def test_downgrade_refuses_when_changesets_exist(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        _change_row(s, _changeset(s))
    downgrade_to(REVISION)
    with pytest.raises(RuntimeError, match="reference_changesets"):
        downgrade_to(DOWN_REVISION)
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM reference_change_rows")).scalar_one() == 1
        assert REVISION in MigrationContext.configure(s.connection()).get_current_heads()


def test_downgrade_refuses_when_drafts_are_pending(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        _draft(s)
    with pytest.raises(RuntimeError, match="reference_drafts"):
        downgrade_to(DOWN_REVISION)


_CORPUS_FILE = sa.text(
    "INSERT INTO corpus_files (sha256, kind, filename, content_type, bytes, origin) "
    "VALUES (repeat('b', 64), 'other', 'f', 'application/pdf', 1, 'script')"
)

_UPLOAD = sa.text(
    "INSERT INTO corpus_uploads (sha256, bytes, filename, content_type, object_path, status, "
    "expires_at) VALUES (repeat('b', 64), 1, 'f', 'application/pdf', 'uploads/x', :s, now())"
)


@pytest.mark.parametrize(
    ("status", "refused"),
    [
        ("file", True),
        ("open", True),
        ("verifying", True),
        ("verified", True),
        ("rejected", False),
        ("expired", False),
    ],
)
def test_downgrade_refuses_while_corpus_objects_are_indexed(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
    status: str,
    refused: bool,
) -> None:
    """A script can store a corpus file without a changeset, and an upload may still finish."""
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        if status == "file":
            s.execute(_CORPUS_FILE)
        else:
            s.execute(_UPLOAD, {"s": status})
    if not refused:
        downgrade_to(DOWN_REVISION)
        return
    table = "corpus_files" if status == "file" else "corpus_uploads"
    with pytest.raises(RuntimeError, match=table):
        downgrade_to(DOWN_REVISION)
    with sm() as s:
        assert s.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one() == 1  # noqa: S608


def test_downgrade_waits_for_a_draft_being_written_then_refuses(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """The check must not miss a draft that commits while the downgrade runs."""
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    errors: list[BaseException] = []

    def downgrade() -> None:
        try:
            downgrade_to(DOWN_REVISION)
        except Exception as exc:  # reported below
            errors.append(exc)

    with sm() as writer:
        _draft(writer)
        thread = threading.Thread(target=downgrade)
        thread.start()
        try:
            deadline = time.monotonic() + 4  # inside the migration's 5 s lock_timeout
            with sm() as observer:
                while not observer.execute(
                    sa.text(
                        "SELECT count(*) FROM pg_locks WHERE NOT granted "
                        "AND relation = 'reference_drafts'::regclass"
                    )
                ).scalar_one():
                    assert thread.is_alive() and time.monotonic() < deadline, errors
                    time.sleep(0.05)
            writer.commit()
        finally:
            writer.rollback()
            thread.join(30)
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError), errors
    assert "reference_drafts" in str(errors[0])


def _migration_module() -> ModuleType:
    path = Path("lemely/db/migrations/versions/0064_reference_admin.py")
    spec = importlib.util.spec_from_file_location("migration_0064_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_lock_timeout_fails_a_blocked_migration_and_is_reset_after_it(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """``env.py`` runs every migration of one run on one connection, in one transaction."""
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(DOWN_REVISION)
    migration = _migration_module()
    engine = sm.kw["bind"]
    show = sa.text("SHOW lock_timeout")
    with engine.connect() as blocker:
        blocker.execute(_THRESHOLD, {"year": 2050})  # an ingest holding component_thresholds
        with engine.connect() as conn:
            conn.execute(sa.text("SET statement_timeout = '15s'"))
            with (
                pytest.raises(OperationalError, match="lock timeout"),
                Operations.context(MigrationContext.configure(conn)),
            ):
                migration.upgrade()
            conn.rollback()
        blocker.rollback()
    with engine.connect() as conn:
        baseline = conn.execute(show).scalar_one()
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            assert conn.execute(show).scalar_one() == baseline
            migration.downgrade()
            assert conn.execute(show).scalar_one() == baseline
        conn.rollback()


def _catalog(sm: sessionmaker[Session]) -> list[tuple[object, ...]]:
    with sm() as s:
        return [
            *map(
                tuple,
                s.execute(
                    sa.text(
                        "SELECT table_name, column_name, data_type, is_nullable, column_default, "
                        "is_identity, identity_generation "
                        "FROM information_schema.columns WHERE table_schema = 'public' "
                        "ORDER BY 1, 2"
                    )
                ),
            ),
            *map(
                tuple,
                s.execute(
                    sa.text(
                        "SELECT c.relname::text, t.tgname::text FROM pg_trigger t "
                        "JOIN pg_class c ON c.oid = t.tgrelid WHERE NOT t.tgisinternal "
                        "ORDER BY 1, 2"
                    )
                ),
            ),
            *map(
                tuple,
                s.execute(
                    sa.text(
                        "SELECT proname::text, '' FROM pg_proc p JOIN pg_language l "
                        "ON l.oid = p.prolang WHERE l.lanname = 'plpgsql' ORDER BY 1"
                    )
                ),
            ),
        ]


def test_up_down_up_is_clean(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    first = _catalog(sm)
    with sm.begin() as s:
        s.execute(_THRESHOLD, {"year": 2050})
    downgrade_to(DOWN_REVISION)
    down = repr(_catalog(sm))
    leftovers = (*NEW_TABLES, "admin_changeset_id", "reference_version_bump", "trg_reference")
    assert [name for name in leftovers if name in down] == []
    with sm.begin() as s:  # no trigger is left behind that would refuse the write
        s.execute(_THRESHOLD, {"year": 2051})
    command.upgrade(Config("alembic.ini"), "head")
    assert _catalog(sm) == first
    assert _version(sm) == 1
    with sm() as s:
        years = s.execute(
            sa.text("SELECT count(*) FROM component_thresholds WHERE session_year > 2049")
        ).scalar_one()
    assert years == 2


def test_purging_an_admin_keeps_changesets(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        admin = _user(s, "gone@example.com")
        changeset = _changeset(s, created_by=admin)
        _change_row(s, changeset)
        s.execute(_THRESHOLD, {"year": 2050})
        for table in OWNED_TABLES:
            s.execute(
                sa.text(f"UPDATE {table} SET admin_changeset_id = :c"),  # noqa: S608
                {"c": changeset},
            )
        _draft(s)
        s.execute(sa.text("UPDATE reference_drafts SET created_by = :u"), {"u": admin})
        s.execute(
            sa.text(
                "INSERT INTO corpus_files (sha256, kind, filename, content_type, bytes, origin, "
                "uploaded_by) VALUES (repeat('b', 64), 'other', 'f', 'application/pdf', 1, "
                "'admin', :u)"
            ),
            {"u": admin},
        )
        s.execute(
            sa.text(
                "INSERT INTO corpus_uploads (sha256, bytes, filename, content_type, object_path, "
                "status, expires_at, created_by) VALUES (repeat('b', 64), 1, 'f', "
                "'application/pdf', 'uploads/x', 'open', now(), :u)"
            ),
            {"u": admin},
        )
    with sm.begin() as s:
        conn = s.connection()
        plan = plan_purge(conn, ("lemelyig.com",))
        execute_purge(conn, plan)
        assert plan.detached_rows["reference_changesets.created_by"] == 1
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM users")).scalar_one() == 0
        for table, column in (
            ("reference_changesets", "created_by"),
            ("reference_drafts", "created_by"),
            ("corpus_files", "uploaded_by"),
            ("corpus_uploads", "created_by"),
        ):
            rows = s.execute(sa.text(f"SELECT {column} FROM {table}")).scalars().all()  # noqa: S608
            assert rows == [None], table
        assert s.execute(sa.text("SELECT count(*) FROM reference_change_rows")).scalar_one() == 1
        owner = s.execute(
            sa.text("SELECT admin_changeset_id FROM component_thresholds WHERE session_year = 2050")
        ).scalar_one()
        assert owner == changeset


# ── AdminAuditLog ────────────────────────────────────────────────────────────


def test_admin_audit_log_maps_the_0057_table(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    from lemely.db.models import AdminAuditLog

    with migrated_sessionmaker.begin() as s:
        admin = _user(s, "boss@lemelyig.com")
        s.add(
            AdminAuditLog(
                admin_user_id=admin,
                action="reference.publish",
                target_kind="reference_changeset",
                target_id=uuid.uuid4(),
                reason="why",
                after={"keys": []},
            )
        )
    with migrated_sessionmaker() as s:
        row = s.execute(sa.select(AdminAuditLog)).scalar_one()
        assert row.admin_user_id == admin and row.created_at is not None and row.before is None
        row.reason = "changed"
        with pytest.raises(DBAPIError, match="append-only"):
            s.flush()
