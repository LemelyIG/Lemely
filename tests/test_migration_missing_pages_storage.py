"""Migration 0077_missing_pages_storage (missing pages B7, design v17 §6.1, D1-G2).

Five new tables, none of which any existing code reads or writes yet:
``feature_switches`` (seeded off), ``upload_scheme_versions``, ``marking_generations``,
``result_publications`` and ``publish_receipts``. The tests assert the constraint NAME that
rejects each bad row, not just that something raised, so a row refused for the wrong reason
cannot pass.

Most tests share one throwaway database (module scope) and never leave a committed row that
another needs absent; the three that must change the schema (downgrade, default privileges
before upgrade, lock timeout) use their own.
"""

from __future__ import annotations

import importlib
import json
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.models.enums import Role
from tests.ci_gate import require_or_fail_in_ci
from tests.marking_fixtures import seed_teacher_paper, seed_upload, seed_user
from tests.test_migration_tutoring_enums import current_revision, head_revision, upgrade_head

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from sqlalchemy.orm import Session

import_all_models()

REVISION = "0077_missing_pages_storage"
DOWN_REVISION = "0082_console_question_overrides"
TABLES = (
    "feature_switches",
    "upload_scheme_versions",
    "marking_generations",
    "result_publications",
    "publish_receipts",
)
COLUMN_COUNTS = {
    "feature_switches": 7,
    "upload_scheme_versions": 11,  # 0077's ten plus unused_since (migration 0078)
    "marking_generations": 39,  # v5's 30 plus v17's 9
    "result_publications": 18,  # v5's 16 plus lane and retired_lease
    "publish_receipts": 7,
}
JSONB_COLUMNS = {
    "resolved_inputs",
    "scope_snapshot",
    "progress",
    "mark_scheme",
    "metadata",
    "page_crops",
    "report",
    "flagged_leaf_ids",
    "review_row_ids",
    "scheme",
    "acknowledged_leaf_ids",
}
CLIENT_ROLES = ("anon", "authenticated")


# --- plumbing -----------------------------------------------------------------


def _migration_module() -> Any:
    return importlib.import_module(f"lemely.db.migrations.versions.{REVISION}")


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    """One throwaway database at head, shared by the row-level tests in this module."""
    from lemely.runtime.config import DatabaseSettings

    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    try:
        probe = create_engine(server_url)
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        pytest.skip("local Postgres not reachable")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_mig_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    url = make_url(base_url).set(database=dbname)
    rendered = url.render_as_string(hide_password=False)
    previous = os.environ.get("LEMELY_DATABASE__URL")
    os.environ["LEMELY_DATABASE__URL"] = rendered
    engine = create_engine(url)
    try:
        command.upgrade(Config("alembic.ini"), "head")
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        if previous is None:
            os.environ.pop("LEMELY_DATABASE__URL", None)
        else:
            os.environ["LEMELY_DATABASE__URL"] = previous
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


def _insert(session: Session, table: str, values: dict[str, Any]) -> uuid.UUID | None:
    columns = ", ".join(f'"{c}"' for c in values)
    marks = ", ".join(f"CAST(:{c} AS jsonb)" if c in JSONB_COLUMNS else f":{c}" for c in values)
    bind = {
        c: (json.dumps(v) if c in JSONB_COLUMNS and v is not None else v) for c, v in values.items()
    }
    returning = " RETURNING id" if table != "feature_switches" else ""
    row = session.execute(
        sa.text(f"INSERT INTO {table} ({columns}) VALUES ({marks}){returning}"),  # noqa: S608
        bind,
    ).first()
    return row[0] if row else None


def _add(sm: sessionmaker[Session], table: str, values: dict[str, Any]) -> uuid.UUID:
    with sm.begin() as session:
        new_id = _insert(session, table, values)
    assert new_id is not None
    return new_id


def _rejects(
    sm: sessionmaker[Session], table: str, values: dict[str, Any], constraint: str
) -> None:
    """The insert must fail, and fail on exactly ``constraint``."""
    with pytest.raises(IntegrityError) as caught, sm.begin() as session:
        _insert(session, table, values)
    assert caught.value.orig is not None
    assert caught.value.orig.diag.constraint_name == constraint  # type: ignore[attr-defined]


def _accepts(sm: sessionmaker[Session], table: str, values: dict[str, Any]) -> None:
    """The insert must succeed; the row is rolled back so no test leaks state."""
    with sm() as session:
        _insert(session, table, values)
        session.rollback()


def _rejects_sql(sm: sessionmaker[Session], statement: str, constraint: str, **bind: Any) -> None:
    with pytest.raises(IntegrityError) as caught, sm.begin() as session:
        session.execute(sa.text(statement), bind)
    assert caught.value.orig.diag.constraint_name == constraint  # type: ignore[union-attr,attr-defined]


def _now() -> datetime:
    return datetime.now(UTC)


# --- row builders that satisfy every constraint, so a test varies one thing ------


def _owner(sm: sessionmaker[Session]) -> uuid.UUID:
    return seed_user(sm, Role.student)


def _scheme_version(sm: sessionmaker[Session], upload: uuid.UUID, version: int = 1) -> uuid.UUID:
    return _add(
        sm,
        "upload_scheme_versions",
        {
            "upload_id": upload,
            "version": version,
            "source_kind": "corpus",
            "source_revision": "rev-1",
            "input_identity": "scan+crops+paper",
            "scheme_sha256": "a" * 64,
            "scheme": {"questions": []},
        },
    )


def _claim(**record: Any) -> dict[str, Any]:
    """A valid ``claimed`` feature generation. ``record`` names the paper or upload."""
    base: dict[str, Any] = {
        "generation": 1,
        "lane": "main",
        "scope": "partial",
        "state": "claimed",
        "claim_identity": "photos+paper",
        "consent_at": _now(),
        "main_epoch": 0,
        "mcq_epoch": 0,
        "lease_expires_at": _now() + timedelta(minutes=15),
    }
    if "upload_id" in record:
        base["run_attempt"] = 0
    else:
        base["run_stamp"] = _now()
    base.update(record)
    return base


def _readable(state: str = "draft", **record: Any) -> dict[str, Any]:
    """A valid readable partial (``known_missing``) generation; needs an acquired lease."""
    values = _claim(**record)
    values.update(
        {
            "state": state,
            "lease_token": uuid.uuid4(),
            "lease_acquired_at": _now(),
            "format": "theory",
            "completeness_basis": "known_missing",
            "evidence_version": "ev-1",
            "report": {"total": 40},
            "report_sha256": "b" * 64,
            "input_revision": "rev",
            "resolved_inputs": {"pages": 3},
            "scope_snapshot": {"missing": ["q4"]},
            "awarded_marks": 24,
            "supplied_marks": 40,
        }
    )
    values.update(record)
    return values


def _upload_with_scheme(sm: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    upload = seed_upload(sm, _owner(sm))
    return upload, _scheme_version(sm, upload)


def _paper(sm: sessionmaker[Session]) -> uuid.UUID:
    return seed_teacher_paper(sm, seed_user(sm, Role.teacher))


def _publication(generation: uuid.UUID, **record: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "generation_id": generation,
        "scope": "partial",
        "kind": "partial",
        "authority": "owner_consent",
        "idempotency_key": uuid.uuid4().hex,
        "request_digest": "d" * 64,
    }
    base.update(record)
    return base


def _student_publication(sm: sessionmaker[Session]) -> tuple[uuid.UUID, dict[str, Any]]:
    """A current upload generation and a valid publication of it."""
    upload, scheme = _upload_with_scheme(sm)
    generation = _add(
        sm, "marking_generations", _readable("current", upload_id=upload, scheme_version_id=scheme)
    )
    student = _owner(sm)
    return generation, _publication(
        generation, upload_id=upload, student_id=student, approved_by=student
    )


# --- revision chain -------------------------------------------------------------


def test_revision_chain_and_length() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_there_is_exactly_one_head_and_it_descends_from_this_revision() -> None:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = script.get_heads()
    assert len(heads) == 1, f"alembic has {len(heads)} heads: {heads}"
    ancestry = {r.revision for r in script.iterate_revisions(heads[0], "base")}
    assert REVISION in ancestry


# --- shape ------------------------------------------------------------------------


def test_the_five_tables_exist_with_the_specified_columns(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        for table, expected in COLUMN_COUNTS.items():
            count = session.execute(
                sa.text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = :t"
                ),
                {"t": table},
            ).scalar_one()
            assert count == expected, table


def test_schema_matches_the_orm(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        diff = compare_metadata(
            MigrationContext.configure(
                session.connection(), opts={"compare_type": True, "compare_server_default": True}
            ),
            Base.metadata,
        )
    mine = [d for d in diff if any(t in repr(d) for t in TABLES)]
    assert mine == []


def _checks_by_table() -> dict[str, dict[str, str]]:
    migration = _migration_module()
    return {
        "feature_switches": migration.FEATURE_SWITCH_CHECKS,
        "upload_scheme_versions": migration.SCHEME_VERSION_CHECKS,
        "marking_generations": migration.GENERATION_CHECKS,
        "result_publications": migration.PUBLICATION_CHECKS,
    }


def test_the_orm_declares_the_checks_the_migration_creates() -> None:
    """``compare_metadata`` does not compare check text, so compare it here."""
    for table, expected in _checks_by_table().items():
        declared = {
            str(c.name).removeprefix(f"ck_{table}_"): " ".join(str(c.sqltext).split())
            for c in Base.metadata.tables[table].constraints
            if isinstance(c, sa.CheckConstraint)
        }
        assert declared == {name: " ".join(sql.split()) for name, sql in expected.items()}, table


def test_the_database_holds_exactly_the_declared_checks(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        for table, expected in _checks_by_table().items():
            names = {
                r[0]
                for r in session.execute(
                    sa.text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE conrelid = CAST(:t AS regclass) AND contype = 'c'"
                    ),
                    {"t": f"public.{table}"},
                )
            }
            assert names == {f"ck_{table}_{n}" for n in expected}, table


def test_both_switches_are_seeded_off(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        rows = session.execute(
            sa.text(
                "SELECT name, enabled, epoch, pending_drain_epoch, changed_by, reason "
                "FROM feature_switches ORDER BY name"
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        ("missing_pages", False, 0, None, None, None),
        ("missing_pages_mcq", False, 0, None, None, None),
    ]


def test_supplied_marks_is_documented_as_the_whole_paper_total(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        comment = session.execute(
            sa.text(
                "SELECT col_description('marking_generations'::regclass, attnum) "
                "FROM pg_attribute WHERE attrelid = 'marking_generations'::regclass "
                "AND attname = 'supplied_marks'"
            )
        ).scalar_one()
    assert comment is not None
    assert "whole" in comment.lower()
    assert "total" in comment.lower()


# --- feature_switches -------------------------------------------------------------


def test_an_unknown_switch_name_is_rejected(sm: sessionmaker[Session]) -> None:
    _rejects(sm, "feature_switches", {"name": "something_else"}, "ck_feature_switches_name_known")


def test_a_negative_epoch_is_rejected(sm: sessionmaker[Session]) -> None:
    _rejects_sql(
        sm,
        "UPDATE feature_switches SET epoch = -1 WHERE name = 'missing_pages'",
        "ck_feature_switches_epoch_not_negative",
    )


def test_a_switch_cannot_be_on_while_a_drain_is_pending(sm: sessionmaker[Session]) -> None:
    _rejects_sql(
        sm,
        "UPDATE feature_switches SET enabled = true, pending_drain_epoch = 1 "
        "WHERE name = 'missing_pages'",
        "ck_feature_switches_drain_only_when_off",
    )


def test_a_switch_may_be_off_with_a_pending_drain(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        session.execute(
            sa.text(
                "UPDATE feature_switches SET epoch = 1, pending_drain_epoch = 1 "
                "WHERE name = 'missing_pages'"
            )
        )
        session.rollback()


def test_there_is_one_row_per_switch(sm: sessionmaker[Session]) -> None:
    with pytest.raises(IntegrityError), sm.begin() as session:
        session.execute(sa.text("INSERT INTO feature_switches (name) VALUES ('missing_pages')"))


# --- upload_scheme_versions -------------------------------------------------------


def test_scheme_version_numbers_start_at_one(sm: sessionmaker[Session]) -> None:
    upload = seed_upload(sm, _owner(sm))
    values = {
        "upload_id": upload,
        "version": 0,
        "source_kind": "corpus",
        "source_revision": "r",
        "input_identity": "i",
        "scheme_sha256": "a" * 64,
        "scheme": {},
    }
    _rejects(sm, "upload_scheme_versions", values, "ck_upload_scheme_versions_version_positive")


def test_an_unknown_scheme_source_kind_is_rejected(sm: sessionmaker[Session]) -> None:
    upload = seed_upload(sm, _owner(sm))
    values = {
        "upload_id": upload,
        "version": 1,
        "source_kind": "guess",
        "source_revision": "r",
        "input_identity": "i",
        "scheme_sha256": "a" * 64,
        "scheme": {},
    }
    _rejects(sm, "upload_scheme_versions", values, "ck_upload_scheme_versions_source_kind_known")


def test_a_live_scheme_version_must_carry_its_payload(sm: sessionmaker[Session]) -> None:
    upload = seed_upload(sm, _owner(sm))
    live = {
        "upload_id": upload,
        "version": 1,
        "source_kind": "corpus",
        "source_revision": "r",
        "input_identity": "i",
        "scheme_sha256": "a" * 64,
    }
    _rejects(sm, "upload_scheme_versions", live, "ck_upload_scheme_versions_live_has_scheme")
    # A retired one may have had its payload erased.
    _accepts(sm, "upload_scheme_versions", {**live, "retired_at": _now()})


def test_one_live_scheme_version_per_upload(sm: sessionmaker[Session]) -> None:
    upload, _first = _upload_with_scheme(sm)
    second = {
        "upload_id": upload,
        "version": 2,
        "source_kind": "model_parse",
        "source_revision": "r2",
        "input_identity": "i",
        "scheme_sha256": "c" * 64,
        "scheme": {},
    }
    _rejects(sm, "upload_scheme_versions", second, "uq_upload_scheme_live")
    # Retiring the live one first makes room, as the design's replacement rule says.
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE upload_scheme_versions SET retired_at = now() WHERE upload_id = :u"),
            {"u": upload},
        )
        _insert(session, "upload_scheme_versions", second)


def test_a_scheme_version_number_is_unique_per_upload(sm: sessionmaker[Session]) -> None:
    upload, _first = _upload_with_scheme(sm)
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE upload_scheme_versions SET retired_at = now() WHERE upload_id = :u"),
            {"u": upload},
        )
    again = {
        "upload_id": upload,
        "version": 1,
        "source_kind": "corpus",
        "source_revision": "r",
        "input_identity": "i",
        "scheme_sha256": "a" * 64,
        "scheme": {},
    }
    _rejects(sm, "upload_scheme_versions", again, "uq_upload_scheme_versions_upload_id")


def test_deleting_an_upload_removes_its_scheme_versions(sm: sessionmaker[Session]) -> None:
    upload, _scheme = _upload_with_scheme(sm)
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM uploads WHERE id = :u"), {"u": upload})
    with sm() as session:
        left = session.execute(
            sa.text("SELECT count(*) FROM upload_scheme_versions WHERE upload_id = :u"),
            {"u": upload},
        ).scalar_one()
    assert left == 0


# --- marking_generations: record, enums, v5 shape ---------------------------------


def test_a_generation_names_exactly_one_record(sm: sessionmaker[Session]) -> None:
    upload, _ = _upload_with_scheme(sm)
    paper = _paper(sm)
    neither = _claim()
    _rejects(sm, "marking_generations", neither, "ck_marking_generations_one_record")
    both = _claim(upload_id=upload, teacher_paper_id=paper, run_stamp=_now())
    _rejects(sm, "marking_generations", both, "ck_marking_generations_one_record")


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("lane", "elsewhere", "ck_marking_generations_lane_known"),
        ("scope", "everything", "ck_marking_generations_scope_known"),
        ("state", "pending", "ck_marking_generations_state_known"),
        ("generation", 0, "ck_marking_generations_generation_positive"),
        ("format", "essay", "ck_marking_generations_format_known"),
    ],
)
def test_enumerated_generation_columns_reject_unknown_values(
    sm: sessionmaker[Session], column: str, value: Any, constraint: str
) -> None:
    _rejects(
        sm,
        "marking_generations",
        _claim(teacher_paper_id=_paper(sm), **{column: value}),
        constraint,
    )


def test_an_unknown_completeness_basis_is_rejected_by_its_own_check(
    sm: sessionmaker[Session],
) -> None:
    """With an evidence version, ``basis_evidence``, which sorts first, is satisfied."""
    values = _claim(teacher_paper_id=_paper(sm), completeness_basis="maybe", evidence_version="e1")
    _rejects(sm, "marking_generations", values, "ck_marking_generations_basis_known")


def test_an_unknown_origin_is_rejected_by_its_own_check(sm: sessionmaker[Session]) -> None:
    """A complete, unverified row satisfies ``import_shape``, which sorts first."""
    values = _claim(
        teacher_paper_id=_paper(sm),
        origin="guess",
        scope="complete",
        pins_verified=False,
        consent_at=None,
        main_epoch=None,
        mcq_epoch=None,
        lease_expires_at=None,
    )
    _rejects(sm, "marking_generations", values, "ck_marking_generations_origin_known")


def test_a_student_generation_cannot_be_a_complete_scope(sm: sessionmaker[Session]) -> None:
    upload, _ = _upload_with_scheme(sm)
    values = _claim(upload_id=upload, scope="complete")
    _rejects(sm, "marking_generations", values, "ck_marking_generations_student_partial_only")


def test_a_student_generation_needs_a_run_attempt(sm: sessionmaker[Session]) -> None:
    upload, _ = _upload_with_scheme(sm)
    values = _claim(upload_id=upload, run_attempt=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_student_fence")


def test_a_run_generation_for_a_teacher_paper_needs_a_run_stamp(sm: sessionmaker[Session]) -> None:
    values = _claim(teacher_paper_id=_paper(sm), run_stamp=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_teacher_fence")


def test_a_partial_generation_needs_consent(sm: sessionmaker[Session]) -> None:
    values = _claim(teacher_paper_id=_paper(sm), consent_at=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_consent")


def test_a_side_generation_is_always_partial(sm: sessionmaker[Session]) -> None:
    values = _claim(teacher_paper_id=_paper(sm), lane="side", scope="complete", consent_at=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_side_is_partial")


@pytest.mark.parametrize("state", ["current", "replaced"])
def test_a_side_generation_is_never_current_or_replaced(
    sm: sessionmaker[Session], state: str
) -> None:
    values = _readable(state, teacher_paper_id=_paper(sm), lane="side")
    _rejects(sm, "marking_generations", values, "ck_marking_generations_side_never_current")


def test_an_imported_generation_must_be_complete_and_unverified(sm: sessionmaker[Session]) -> None:
    values = _claim(teacher_paper_id=_paper(sm), origin="imported", run_stamp=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_import_shape")


@pytest.mark.parametrize(
    "missing", ["report", "report_sha256", "input_revision", "resolved_inputs", "scope_snapshot"]
)
def test_a_readable_generation_needs_its_pins(sm: sessionmaker[Session], missing: str) -> None:
    values = _readable("draft", teacher_paper_id=_paper(sm))
    values[missing] = None
    _rejects(sm, "marking_generations", values, "ck_marking_generations_readable_has_inputs")


def test_a_readable_partial_needs_a_denominator(sm: sessionmaker[Session]) -> None:
    paper = _paper(sm)
    _rejects(
        sm,
        "marking_generations",
        _readable("draft", teacher_paper_id=paper, supplied_marks=0),
        "ck_marking_generations_denominator",
    )
    _rejects(
        sm,
        "marking_generations",
        _readable("draft", teacher_paper_id=paper, awarded_marks=41),
        "ck_marking_generations_denominator",
    )
    _rejects(
        sm,
        "marking_generations",
        _readable("draft", teacher_paper_id=paper, awarded_marks=None),
        "ck_marking_generations_denominator",
    )


def test_only_a_readable_generation_may_hold_a_report(sm: sessionmaker[Session]) -> None:
    values = _claim(teacher_paper_id=_paper(sm), report={"total": 40})
    _rejects(sm, "marking_generations", values, "ck_marking_generations_retention")


# --- marking_generations: v17 additions ---------------------------------------------


@pytest.mark.parametrize("column", ["main_epoch", "mcq_epoch"])
def test_a_feature_claim_snapshots_both_epochs(sm: sessionmaker[Session], column: str) -> None:
    values = _claim(teacher_paper_id=_paper(sm), **{column: None})
    _rejects(sm, "marking_generations", values, "ck_marking_generations_epochs_at_claim")


def test_a_feature_claim_always_expires(sm: sessionmaker[Session]) -> None:
    values = _claim(teacher_paper_id=_paper(sm), lease_expires_at=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_feature_claim_expires")


def test_the_lease_token_and_its_acquisition_time_come_together(sm: sessionmaker[Session]) -> None:
    paper = _paper(sm)
    _rejects(
        sm,
        "marking_generations",
        _claim(teacher_paper_id=paper, lease_token=uuid.uuid4()),
        "ck_marking_generations_acquired_pair",
    )
    _rejects(
        sm,
        "marking_generations",
        _claim(teacher_paper_id=paper, lease_acquired_at=_now()),
        "ck_marking_generations_acquired_pair",
    )


@pytest.mark.parametrize("state", ["draft", "current", "replaced"])
def test_only_an_acquired_worker_has_output(sm: sessionmaker[Session], state: str) -> None:
    values = _readable(state, teacher_paper_id=_paper(sm), lease_token=None, lease_acquired_at=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_output_needs_lease")


def test_a_scheme_version_needs_an_upload(sm: sessionmaker[Session]) -> None:
    _upload, scheme = _upload_with_scheme(sm)
    values = _claim(teacher_paper_id=_paper(sm), scheme_version_id=scheme)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_scheme_needs_upload")


def test_a_readable_student_generation_needs_its_scheme_version(sm: sessionmaker[Session]) -> None:
    upload, _scheme = _upload_with_scheme(sm)
    values = _readable("draft", upload_id=upload)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_upload_output_needs_scheme")


def test_a_generation_cannot_use_another_uploads_scheme_version(sm: sessionmaker[Session]) -> None:
    upload_a, _scheme_a = _upload_with_scheme(sm)
    _upload_b, scheme_b = _upload_with_scheme(sm)
    values = _readable("draft", upload_id=upload_a, scheme_version_id=scheme_b)
    _rejects(
        sm,
        "marking_generations",
        values,
        "fk_marking_generations_scheme_version_id_upload_scheme_versions",
    )


def test_deleting_a_scheme_version_deletes_the_generations_that_used_it(
    sm: sessionmaker[Session],
) -> None:
    upload, scheme = _upload_with_scheme(sm)
    generation = _add(
        sm, "marking_generations", _readable("draft", upload_id=upload, scheme_version_id=scheme)
    )
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM upload_scheme_versions WHERE id = :s"), {"s": scheme})
    with sm() as session:
        left = session.execute(
            sa.text("SELECT count(*) FROM marking_generations WHERE id = :g"), {"g": generation}
        ).scalar_one()
    assert left == 0


@pytest.mark.parametrize("format_", [None])
def test_a_readable_generation_needs_a_format(
    sm: sessionmaker[Session], format_: str | None
) -> None:
    values = _readable("draft", teacher_paper_id=_paper(sm), format=format_)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_readable_has_format")


def test_a_partial_draft_needs_the_known_missing_basis(sm: sessionmaker[Session]) -> None:
    paper = _paper(sm)
    for basis in (None, "unknown", "known_missing_zero"):
        _rejects(
            sm,
            "marking_generations",
            _readable("draft", teacher_paper_id=paper, completeness_basis=basis),
            "ck_marking_generations_basis_shape",
        )


@pytest.mark.parametrize(
    ("basis", "ok"),
    [("unknown", True), ("known_missing_zero", True), ("known_missing", False), (None, False)],
)
def test_an_unverified_completeness_draft_takes_unknown_or_known_missing_zero(
    sm: sessionmaker[Session], basis: str | None, ok: bool
) -> None:
    values = _readable(
        "draft",
        teacher_paper_id=_paper(sm),
        scope="unverified_completeness",
        completeness_basis=basis,
    )
    if ok:
        _accepts(sm, "marking_generations", values)
    else:
        _rejects(sm, "marking_generations", values, "ck_marking_generations_basis_shape")


def test_a_complete_generation_has_no_basis(sm: sessionmaker[Session]) -> None:
    paper = _paper(sm)
    official = _readable(
        "current",
        teacher_paper_id=paper,
        scope="complete",
        consent_at=None,
        completeness_basis="unknown",
        evidence_version=None,
        main_epoch=None,
        mcq_epoch=None,
        lease_expires_at=None,
        lease_token=None,
        lease_acquired_at=None,
        format=None,
        awarded_marks=None,
        supplied_marks=None,
    )
    _rejects(sm, "marking_generations", official, "ck_marking_generations_basis_shape")
    official["completeness_basis"] = None
    _accepts(sm, "marking_generations", official)


def test_a_known_missing_basis_names_its_evidence_version(sm: sessionmaker[Session]) -> None:
    values = _readable("draft", teacher_paper_id=_paper(sm), evidence_version=None)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_basis_evidence")


@pytest.mark.parametrize("bad", ["", "has space", "x" * 65, "semi;colon"])
def test_an_evidence_version_is_a_short_token(sm: sessionmaker[Session], bad: str) -> None:
    values = _readable("draft", teacher_paper_id=_paper(sm), evidence_version=bad)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_evidence_version_shape")


@pytest.mark.parametrize("bad", ["Has Caps", "has space", "x" * 41, "with-dash", ""])
def test_a_hold_reason_is_a_fixed_code_never_text(sm: sessionmaker[Session], bad: str) -> None:
    values = _claim(teacher_paper_id=_paper(sm), state="held", hold_reason=bad)
    _rejects(sm, "marking_generations", values, "ck_marking_generations_hold_reason_code")


def test_a_clean_hold_is_accepted(sm: sessionmaker[Session]) -> None:
    _accepts(
        sm,
        "marking_generations",
        _claim(teacher_paper_id=_paper(sm), state="held", hold_reason="queue_expired"),
    )


@pytest.mark.parametrize("state", ["held", "failed", "superseded", "withdrawn"])
@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("scope_snapshot", {"missing": ["q4"]}),
        ("mark_scheme", {"q": 1}),
        ("metadata", {"board": "caie"}),
        ("page_crops", [1]),
        ("progress", {"stage": "x"}),
        ("resolved_inputs", {"p": 1}),
        ("awarded_marks", 1),
        ("supplied_marks", 40),
        ("flagged_leaf_ids", ["q1"]),
        ("review_row_ids", ["r1"]),
    ],
)
def test_a_row_that_ended_without_a_result_holds_no_content(
    sm: sessionmaker[Session], state: str, column: str, value: Any
) -> None:
    values = _claim(teacher_paper_id=_paper(sm), state=state, **{column: value})
    # ``report``-bearing columns trip retention first; the rest trip the cleared check.
    _rejects(sm, "marking_generations", values, "ck_marking_generations_cleared")


@pytest.mark.parametrize("state", ["held", "failed", "superseded", "withdrawn"])
def test_a_report_on_a_cleared_state_is_refused(sm: sessionmaker[Session], state: str) -> None:
    values = _claim(teacher_paper_id=_paper(sm), state=state, report={"total": 1})
    with pytest.raises(IntegrityError), sm.begin() as session:
        _insert(session, "marking_generations", values)


# --- marking_generations: uniqueness ------------------------------------------------


def test_a_generation_number_is_unique_per_record(sm: sessionmaker[Session]) -> None:
    paper = _paper(sm)
    _add(sm, "marking_generations", _claim(teacher_paper_id=paper, state="superseded"))
    _rejects(
        sm,
        "marking_generations",
        _claim(teacher_paper_id=paper, state="superseded"),
        "uq_generation_paper",
    )
    upload, _ = _upload_with_scheme(sm)
    _add(sm, "marking_generations", _claim(upload_id=upload, state="superseded"))
    _rejects(
        sm,
        "marking_generations",
        _claim(upload_id=upload, state="superseded"),
        "uq_generation_upload",
    )


def test_at_most_one_live_claim_per_record(sm: sessionmaker[Session]) -> None:
    paper = _paper(sm)
    _add(sm, "marking_generations", _claim(teacher_paper_id=paper))
    _rejects(
        sm,
        "marking_generations",
        _claim(teacher_paper_id=paper, generation=2),
        "uq_generation_claim_paper",
    )
    upload, _ = _upload_with_scheme(sm)
    _add(sm, "marking_generations", _claim(upload_id=upload))
    _rejects(
        sm,
        "marking_generations",
        _claim(upload_id=upload, generation=2),
        "uq_generation_claim_upload",
    )


def test_a_paper_has_one_current_complete_and_one_current_partial(
    sm: sessionmaker[Session],
) -> None:
    paper = _paper(sm)
    _add(sm, "marking_generations", _readable("current", teacher_paper_id=paper))
    # Partial and unverified_completeness share the one non-complete slot.
    _rejects(
        sm,
        "marking_generations",
        _readable(
            "current",
            teacher_paper_id=paper,
            generation=2,
            scope="unverified_completeness",
            completeness_basis="unknown",
        ),
        "uq_generation_current_paper",
    )
    # A current complete generation is a different slot.
    _accepts(
        sm,
        "marking_generations",
        _readable(
            "current",
            teacher_paper_id=paper,
            generation=3,
            scope="complete",
            consent_at=None,
            completeness_basis=None,
            evidence_version=None,
            main_epoch=None,
            mcq_epoch=None,
            lease_expires_at=None,
            lease_token=None,
            lease_acquired_at=None,
            format=None,
            awarded_marks=None,
            supplied_marks=None,
        ),
    )


def test_an_upload_has_one_current_generation(sm: sessionmaker[Session]) -> None:
    upload, scheme = _upload_with_scheme(sm)
    _add(
        sm, "marking_generations", _readable("current", upload_id=upload, scheme_version_id=scheme)
    )
    _rejects(
        sm,
        "marking_generations",
        _readable("current", upload_id=upload, scheme_version_id=scheme, generation=2),
        "uq_generation_current_upload",
    )


def test_deleting_a_record_removes_its_generations(sm: sessionmaker[Session]) -> None:
    paper = _paper(sm)
    generation = _add(sm, "marking_generations", _claim(teacher_paper_id=paper))
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM teacher_papers WHERE id = :p"), {"p": paper})
    with sm() as session:
        left = session.execute(
            sa.text("SELECT count(*) FROM marking_generations WHERE id = :g"), {"g": generation}
        ).scalar_one()
    assert left == 0


# --- result_publications -------------------------------------------------------------


def test_a_valid_publication_is_accepted(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    _accepts(sm, "result_publications", values)


def test_a_publication_cannot_be_a_side_row(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    _rejects(
        sm, "result_publications", {**values, "lane": "side"}, "ck_result_publications_lane_main"
    )


def test_a_publication_cannot_reference_a_side_generation(sm: sessionmaker[Session]) -> None:
    """The composite key carries ``lane``; a side generation can never match a main row."""
    upload, scheme = _upload_with_scheme(sm)
    side = _add(
        sm,
        "marking_generations",
        _claim(upload_id=upload, lane="side", state="draft", **_draft_extras(scheme)),
    )
    student = _owner(sm)
    values = _publication(side, upload_id=upload, student_id=student, approved_by=student)
    _rejects(
        sm,
        "result_publications",
        values,
        "fk_result_publications_generation_upload",
    )


def _draft_extras(scheme: uuid.UUID) -> dict[str, Any]:
    full = _readable("draft", scheme_version_id=scheme, teacher_paper_id=None)
    for drop in (
        "teacher_paper_id",
        "generation",
        "lane",
        "scope",
        "state",
        "claim_identity",
        "consent_at",
        "main_epoch",
        "mcq_epoch",
        "lease_expires_at",
        "run_stamp",
    ):
        full.pop(drop, None)
    return full


def test_a_publication_cannot_name_another_record_than_its_generation(
    sm: sessionmaker[Session],
) -> None:
    generation, values = _student_publication(sm)
    other_upload = seed_upload(sm, _owner(sm))
    wrong = {**values, "upload_id": other_upload}
    _rejects(
        sm,
        "result_publications",
        wrong,
        "fk_result_publications_generation_upload",
    )


def test_a_publication_cannot_claim_another_scope(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    _rejects(
        sm,
        "result_publications",
        {**values, "scope": "unverified_completeness"},
        "fk_result_publications_generation_upload",
    )


def test_a_publication_names_exactly_one_record(sm: sessionmaker[Session]) -> None:
    generation, values = _student_publication(sm)
    both = {**values, "teacher_paper_id": _paper(sm)}
    _rejects(sm, "result_publications", both, "ck_result_publications_one_record")
    neither = {k: v for k, v in values.items() if k != "upload_id"}
    _rejects(sm, "result_publications", neither, "ck_result_publications_one_record")


def test_official_means_complete_and_partial_means_not(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    _rejects(
        sm,
        "result_publications",
        {**values, "kind": "official"},
        "ck_result_publications_kind_scope",
    )


def test_a_partial_publication_has_no_attempt(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    student = values["student_id"]
    with sm.begin() as session:
        attempt = session.execute(
            sa.text(
                "INSERT INTO attempts "
                "(user_id, awarded_marks, maximum_marks, percentage, recorded_at) "
                "VALUES (:u, 1, 1, 100, now()) RETURNING id"
            ),
            {"u": student},
        ).scalar_one()
    _rejects(
        sm,
        "result_publications",
        {**values, "attempt_id": attempt},
        "ck_result_publications_partial_no_attempt",
    )


def test_an_official_publication_is_teacher_side_only(sm: sessionmaker[Session]) -> None:
    """A complete generation for an upload does not exist, so this is checked on the table alone."""
    paper = _paper(sm)
    complete = _add(
        sm,
        "marking_generations",
        _readable(
            "current",
            teacher_paper_id=paper,
            scope="complete",
            consent_at=None,
            completeness_basis=None,
            evidence_version=None,
            main_epoch=None,
            mcq_epoch=None,
            lease_expires_at=None,
            lease_token=None,
            lease_acquired_at=None,
            format=None,
            awarded_marks=None,
            supplied_marks=None,
        ),
    )
    student = _owner(sm)
    official = _publication(
        complete,
        scope="complete",
        kind="official",
        teacher_paper_id=paper,
        student_id=student,
        authority="teacher_publish",
        approved_by=student,
    )
    _accepts(sm, "result_publications", official)


def test_an_automatic_publication_has_no_approver_and_is_official(
    sm: sessionmaker[Session],
) -> None:
    _generation, values = _student_publication(sm)
    _rejects(
        sm,
        "result_publications",
        {**values, "authority": "automatic"},
        "ck_result_publications_automatic_shape",
    )


def test_a_retired_publication_has_its_time_and_reason_together(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    _rejects(
        sm,
        "result_publications",
        {**values, "retired_at": _now()},
        "ck_result_publications_retired_pair",
    )
    _rejects(
        sm,
        "result_publications",
        {**values, "retire_reason": "delete"},
        "ck_result_publications_retired_pair",
    )


def test_an_unknown_retire_reason_or_authority_is_rejected(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    _rejects(
        sm,
        "result_publications",
        {**values, "retired_at": _now(), "retire_reason": "tired"},
        "ck_result_publications_retire_reason_known",
    )
    _rejects(
        sm,
        "result_publications",
        {**values, "authority": "guess"},
        "ck_result_publications_authority_known",
    )


def test_a_retired_lease_is_only_for_a_delete(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    retired = {**values, "retired_at": _now(), "retired_lease": 3}
    _rejects(
        sm,
        "result_publications",
        {**retired, "retire_reason": "shutdown"},
        "ck_result_publications_retired_lease_only_on_delete",
    )
    _accepts(sm, "result_publications", {**retired, "retire_reason": "delete"})


def test_one_live_publication_per_record_and_kind(sm: sessionmaker[Session]) -> None:
    _generation, values = _student_publication(sm)
    _add(sm, "result_publications", values)
    _rejects(
        sm,
        "result_publications",
        {**values, "idempotency_key": uuid.uuid4().hex},
        "uq_publication_live_upload",
    )
    # A retired one does not count.
    _accepts(
        sm,
        "result_publications",
        {
            **values,
            "idempotency_key": uuid.uuid4().hex,
            "retired_at": _now(),
            "retire_reason": "replaced",
        },
    )


def test_an_idempotency_key_is_unique_per_approver(sm: sessionmaker[Session]) -> None:
    generation, values = _student_publication(sm)
    _add(sm, "result_publications", {**values, "retired_at": _now(), "retire_reason": "replaced"})
    _rejects(
        sm,
        "result_publications",
        {**values, "retired_at": _now(), "retire_reason": "replaced"},
        "uq_publication_key",
    )


def test_deleting_a_generation_removes_its_publications(sm: sessionmaker[Session]) -> None:
    generation, values = _student_publication(sm)
    publication = _add(sm, "result_publications", values)
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM marking_generations WHERE id = :g"), {"g": generation})
    with sm() as session:
        left = session.execute(
            sa.text("SELECT count(*) FROM result_publications WHERE id = :p"), {"p": publication}
        ).scalar_one()
    assert left == 0


# --- publish_receipts (v17 §5.1: the replay receipt of an uploader-only publish) ------------


def _receipt(generation: uuid.UUID, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "generation_id": generation,
        "idempotency_key": uuid.uuid4().hex,
        "request_digest": "d" * 64,
    }
    base.update(over)
    return base


def _teacher_generation(sm: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    """A current paper generation (the uploader-only case: no publication row) and its teacher."""
    teacher = seed_user(sm, Role.teacher)
    paper = seed_teacher_paper(sm, teacher)
    return _add(sm, "marking_generations", _readable("current", teacher_paper_id=paper)), teacher


def test_a_receipt_needs_no_publication(sm: sessionmaker[Session]) -> None:
    """The uploader-only publish writes a receipt and no ``result_publications`` row."""
    generation, teacher = _teacher_generation(sm)
    receipt = _add(sm, "publish_receipts", _receipt(generation, actor_id=teacher))
    with sm() as session:
        row = session.execute(
            sa.text("SELECT publication_id, actor_id FROM publish_receipts WHERE id = :r"),
            {"r": receipt},
        ).one()
        assert tuple(row) == (None, teacher)
        count = session.execute(
            sa.text("SELECT count(*) FROM result_publications WHERE generation_id = :g"),
            {"g": generation},
        ).scalar_one()
    assert count == 0


def test_a_key_is_unique_per_actor_across_generations(sm: sessionmaker[Session]) -> None:
    """The key space is the actor's whichever generation the request named, which is what lets a
    reused key naming another generation be refused (I4)."""
    generation, teacher = _teacher_generation(sm)
    other, _ = _teacher_generation(sm)
    _add(sm, "publish_receipts", _receipt(generation, actor_id=teacher, idempotency_key="k"))
    _rejects(
        sm,
        "publish_receipts",
        _receipt(other, actor_id=teacher, idempotency_key="k"),
        "uq_publish_receipt_key",
    )
    # The control: the same key for another actor is a different key.
    _accepts(
        sm,
        "publish_receipts",
        _receipt(other, actor_id=seed_user(sm, Role.teacher), idempotency_key="k"),
    )


def test_deleting_a_generation_removes_its_receipts(sm: sessionmaker[Session]) -> None:
    generation, teacher = _teacher_generation(sm)
    receipt = _add(sm, "publish_receipts", _receipt(generation, actor_id=teacher))
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM marking_generations WHERE id = :g"), {"g": generation})
    with sm() as session:
        left = session.execute(
            sa.text("SELECT count(*) FROM publish_receipts WHERE id = :r"), {"r": receipt}
        ).scalar_one()
    assert left == 0


def test_deleting_a_publication_keeps_its_receipt_with_no_publication(
    sm: sessionmaker[Session],
) -> None:
    """A retry must still be told it already succeeded, so the receipt outlives the row."""
    generation, values = _student_publication(sm)
    publication = _add(sm, "result_publications", values)
    receipt = _add(
        sm,
        "publish_receipts",
        _receipt(generation, publication_id=publication, actor_id=values["approved_by"]),
    )
    with sm.begin() as session:
        session.execute(
            sa.text("DELETE FROM result_publications WHERE id = :p"), {"p": publication}
        )
    with sm() as session:
        row = session.execute(
            sa.text("SELECT generation_id, publication_id FROM publish_receipts WHERE id = :r"),
            {"r": receipt},
        ).one()
    assert tuple(row) == (generation, None)


def test_deleting_the_actor_removes_their_receipts(sm: sessionmaker[Session]) -> None:
    generation, teacher = _teacher_generation(sm)
    receipt = _add(sm, "publish_receipts", _receipt(generation, actor_id=teacher))
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM users WHERE id = :u"), {"u": teacher})
    with sm() as session:
        left = session.execute(
            sa.text("SELECT count(*) FROM publish_receipts WHERE id = :r"), {"r": receipt}
        ).scalar_one()
    assert left == 0


def test_the_actor_key_index_serves_the_user_delete_cascade(sm: sessionmaker[Session]) -> None:
    """``DELETE FROM users`` cascades ``DELETE ... WHERE actor_id = $1``; the key index leads
    with ``actor_id``, so no second index is needed."""
    with sm() as session:
        session.execute(sa.text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            row[0]
            for row in session.execute(
                sa.text("EXPLAIN DELETE FROM publish_receipts WHERE actor_id = :a"),
                {"a": uuid.uuid4()},
            )
        )
        session.rollback()
    assert "uq_publish_receipt_key" in plan, plan
    assert "Seq Scan" not in plan, plan


# --- D1-G2: grants ----------------------------------------------------------------------


def _privileged_roles(session: Session) -> set[tuple[str, str]]:
    """``(table, role)`` for every client role holding any privilege on a new table."""
    rows = session.execute(
        sa.text(
            "SELECT c.relname, r.rolname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public' "
            "CROSS JOIN LATERAL aclexplode(c.relacl) a "
            "JOIN pg_roles r ON r.oid = a.grantee "
            "WHERE c.relname = ANY(:t) AND r.rolname = ANY(:r)"
        ),
        {"t": list(TABLES), "r": list(CLIENT_ROLES)},
    )
    return {(r[0], r[1]) for r in rows}


def _public_privileges(session: Session) -> int:
    return session.execute(
        sa.text(
            "SELECT count(*) FROM pg_class c "
            "CROSS JOIN LATERAL aclexplode(c.relacl) a "
            "WHERE c.relname = ANY(:t) AND c.relnamespace = 'public'::regnamespace "
            "AND a.grantee = 0"
        ),
        {"t": list(TABLES)},
    ).scalar_one()


def test_a_default_privilege_for_the_client_roles_does_not_reach_the_new_tables(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """The hostile starting point: the database's default ACL hands both roles every new table."""
    sm_, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm_() as session:
        roles = {r[0] for r in session.execute(sa.text("SELECT rolname FROM pg_roles"))}
    require_or_fail_in_ci(
        set(CLIENT_ROLES) <= roles, "anon/authenticated do not exist on this server"
    )
    downgrade_to(DOWN_REVISION)
    with sm_.begin() as session:
        session.execute(
            sa.text(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                "GRANT ALL ON TABLES TO anon, authenticated"
            )
        )
        session.execute(
            sa.text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO PUBLIC")
        )
    upgrade_head()
    with sm_() as session:
        # The control: the same default privileges DID reach an ordinary table made now.
        session.execute(sa.text("CREATE TABLE _control_t (id int)"))
        control = session.execute(
            sa.text(
                "SELECT count(*) FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a "
                "JOIN pg_roles r ON r.oid = a.grantee "
                "WHERE c.relname = '_control_t' AND r.rolname = 'anon'"
            )
        ).scalar_one()
        session.rollback()
        assert control > 0, "the default privilege did not apply: this test would prove nothing"
        assert _privileged_roles(session) == set()
        assert _public_privileges(session) == 0


def test_the_migration_fails_whole_when_a_revoke_does_not_stick(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """An event trigger puts the grant back after every REVOKE; the closing check must stop it."""
    sm_, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm_() as session:
        roles = {r[0] for r in session.execute(sa.text("SELECT rolname FROM pg_roles"))}
    require_or_fail_in_ci("anon" in roles, "anon does not exist on this server")
    downgrade_to(DOWN_REVISION)
    with sm_.begin() as session:
        session.execute(
            sa.text(
                "CREATE FUNCTION _regrant() RETURNS event_trigger LANGUAGE plpgsql AS $$ "
                "BEGIN IF to_regclass('public.feature_switches') IS NOT NULL THEN "
                "EXECUTE 'GRANT SELECT ON feature_switches TO anon'; END IF; END $$"
            )
        )
        session.execute(
            sa.text(
                "CREATE EVENT TRIGGER _regrant_t ON ddl_command_end WHEN TAG IN ('REVOKE') "
                "EXECUTE FUNCTION _regrant()"
            )
        )
    try:
        with pytest.raises(Exception, match="open to clients"):
            upgrade_head()
        with sm_() as session:
            assert current_revision(session) == DOWN_REVISION
            for table in TABLES:
                found = session.execute(
                    sa.text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}
                ).scalar_one()
                assert found is None, f"{table} was left behind"
    finally:
        with sm_.begin() as session:
            session.execute(sa.text("DROP EVENT TRIGGER IF EXISTS _regrant_t"))
            session.execute(sa.text("DROP FUNCTION IF EXISTS _regrant()"))


def test_the_closing_check_raises_when_a_client_role_holds_a_privilege(
    sm: sessionmaker[Session],
) -> None:
    with sm() as session:
        roles = {r[0] for r in session.execute(sa.text("SELECT rolname FROM pg_roles"))}
    require_or_fail_in_ci("anon" in roles, "anon does not exist on this server")
    migration = _migration_module()
    with sm() as session:
        session.execute(sa.text("GRANT SELECT ON feature_switches TO anon"))
        with pytest.raises(DBAPIError, match="feature_switches"):
            migration.assert_closed_to_clients(session.connection())
        session.rollback()


def test_the_closing_check_passes_on_the_migrated_tables(sm: sessionmaker[Session]) -> None:
    migration = _migration_module()
    with sm() as session:
        migration.assert_closed_to_clients(session.connection())


def test_revoking_ignores_a_role_that_does_not_exist(sm: sessionmaker[Session]) -> None:
    migration = _migration_module()
    with sm() as session:
        migration.revoke_client_access(
            session.connection(), roles=("anon", "authenticated", "no_such_role_for_this_test")
        )
        session.rollback()


# --- lock timeout ------------------------------------------------------------------------


def test_the_migration_gives_up_on_a_held_lock_instead_of_hanging(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """``CREATE TABLE ... REFERENCES`` takes SHARE ROW EXCLUSIVE on users; a held lock blocks it."""
    sm_, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(DOWN_REVISION)
    holder_ready = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with sm_() as session:
            session.execute(sa.text("LOCK TABLE users IN ROW EXCLUSIVE MODE"))
            holder_ready.set()
            release.wait(30)
            session.rollback()

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert holder_ready.wait(10)
        started = time.monotonic()
        with pytest.raises(Exception, match=r"lock timeout|LockNotAvailable"):
            upgrade_head()
        assert time.monotonic() - started < 20
    finally:
        release.set()
        thread.join()
    with sm_() as session:
        assert current_revision(session) == DOWN_REVISION  # nothing half-applied
        for table in TABLES:
            assert (
                session.execute(
                    sa.text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}
                ).scalar_one()
                is None
            )


def test_the_downgrade_also_gives_up_on_a_held_lock_instead_of_hanging(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """Dropping a table that references ``users`` needs a lock on ``users``; a held one blocks."""
    sm_, downgrade_to = migrated_sessionmaker_with_downgrade
    holder_ready = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with sm_() as session:
            session.execute(sa.text("LOCK TABLE users IN ROW EXCLUSIVE MODE"))
            holder_ready.set()
            release.wait(30)
            session.rollback()

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert holder_ready.wait(10)
        started = time.monotonic()
        with pytest.raises(Exception, match=r"lock timeout|LockNotAvailable"):
            downgrade_to(DOWN_REVISION)
        assert time.monotonic() - started < 20
    finally:
        release.set()
        thread.join()
    with sm_() as session:
        assert current_revision(session) == head_revision()  # nothing half-applied
        for table in TABLES:
            assert (
                session.execute(
                    sa.text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}
                ).scalar_one()
                is not None
            )


def test_neither_direction_leaves_its_lock_timeout_for_a_later_migration(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    """``env.py`` runs a whole ``alembic`` invocation in one transaction, so a ``SET LOCAL`` here
    would still be in force for every migration chained after this one."""
    sm_, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(DOWN_REVISION)
    migration = _migration_module()
    with sm_() as session:
        connection = session.connection()
        baseline = connection.execute(sa.text("SHOW lock_timeout")).scalar_one()
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        after_upgrade = connection.execute(sa.text("SHOW lock_timeout")).scalar_one()
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        after_downgrade = connection.execute(sa.text("SHOW lock_timeout")).scalar_one()
        session.rollback()
    assert baseline == "0", "the fixture's connection already had a lock timeout"
    assert after_upgrade == baseline
    assert after_downgrade == baseline


def test_the_student_index_serves_the_user_delete_cascade(sm: sessionmaker[Session]) -> None:
    """``DELETE FROM users`` cascades ``DELETE ... WHERE student_id = $1``, which names no
    ``retired_at`` condition, so only an index without a predicate can answer it."""
    with sm() as session:
        session.execute(sa.text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            row[0]
            for row in session.execute(
                sa.text("EXPLAIN DELETE FROM result_publications WHERE student_id = :s"),
                {"s": uuid.uuid4()},
            )
        )
        session.rollback()
    assert "ix_publication_student" in plan, plan
    assert "Seq Scan" not in plan, plan


# --- downgrade and "no existing table changes" -------------------------------------------


def _other_tables(session: Session) -> set[tuple[Any, ...]]:
    """Columns, indexes and constraints of every table that is not one of the five."""
    columns = session.execute(
        sa.text(
            "SELECT table_name, column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_schema = 'public' "
            "AND table_name <> ALL(:t)"
        ),
        {"t": list(TABLES)},
    )
    indexes = session.execute(
        sa.text(
            "SELECT tablename, indexdef FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename <> ALL(:t)"
        ),
        {"t": list(TABLES)},
    )
    constraints = session.execute(
        sa.text(
            "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
            "FROM pg_constraint "
            "WHERE connamespace = 'public'::regnamespace AND conrelid::regclass::text <> ALL(:t) "
            "AND contype <> 'n'"
        ),
        {"t": list(TABLES)},
    )
    return (
        {("c", *r) for r in columns}
        | {("i", *r) for r in indexes}
        | {("k", *r) for r in constraints}
    )


def test_downgrade_then_upgrade_touches_no_existing_table(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm_, downgrade_to = migrated_sessionmaker_with_downgrade
    user = seed_user(sm_, Role.student)
    with sm_() as session:
        before = _other_tables(session)
        assert current_revision(session) == head_revision()
        assert session.execute(sa.text("SELECT count(*) FROM feature_switches")).scalar_one() == 2

    downgrade_to(DOWN_REVISION)
    with sm_() as session:
        assert current_revision(session) == DOWN_REVISION
        for table in TABLES:
            assert (
                session.execute(
                    sa.text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}
                ).scalar_one()
                is None
            )
        leftovers = session.execute(
            sa.text("SELECT conname FROM pg_constraint WHERE conname LIKE ANY(:p)"),
            {"p": [f"%{t}%" for t in TABLES]},
        ).all()
        assert leftovers == []
        index_leftovers = session.execute(
            sa.text(
                "SELECT indexname FROM pg_indexes WHERE indexname LIKE 'uq_generation%' "
                "OR indexname LIKE 'uq_publication%' OR indexname LIKE 'ix_generation%' "
                "OR indexname LIKE 'ix_publication%' OR indexname LIKE 'uq_upload_scheme%' "
                "OR indexname LIKE 'ix_feature_switches%' OR indexname LIKE 'uq_publish_receipt%' "
                "OR indexname LIKE 'ix_publish_receipt%'"
            )
        ).all()
        assert index_leftovers == []
        assert _other_tables(session) == before
        assert (
            session.execute(
                sa.text("SELECT count(*) FROM users WHERE id = :u"), {"u": user}
            ).scalar_one()
            == 1
        )

    upgrade_head()
    with sm_() as session:
        assert current_revision(session) == head_revision()
        assert _other_tables(session) == before
        assert [
            r[0]
            for r in session.execute(sa.text("SELECT name FROM feature_switches ORDER BY name"))
        ] == [
            "missing_pages",
            "missing_pages_mcq",
        ]
