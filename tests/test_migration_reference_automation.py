"""0071_reference_automation: automation jobs, runs, anomaly acks, link checks and admin alerts."""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DataError, IntegrityError

from lemely.db.base import Base
from lemely.db.models import import_all_models
from lemely.db.user_purge import execute_purge, plan_purge
from tests.test_migration_reference_admin import _catalog

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

REVISION = "0071_reference_automation"
DOWN_REVISION = "0070_merge_billing_kind_check"
MERGE_REVISION = "0072_merge_practice_automation"
HEAD_REVISION = "0073_merge_run_claim_practice"
UPLOAD_JOIN_REVISION = "0074_merge_upload_develop"
PAPER_RETRY_REVISION = "0075_paper_retry_state"
TEACHER_UPLOAD_IDEMPOTENCY_REVISION = "0076_teacher_upload_idempotency"
PAPER_SELECTION_REVISION = "0080_paper_selection"
PEARSON_JANUARY_REVISION = "0081_pearson_january_session"
NEW_TABLES = {
    "automation_jobs",
    "automation_runs",
    "automation_run_steps",
    "reference_anomaly_acks",
    "source_link_checks",
    "corpus_object_checks",
    "anomaly_scan_fingerprints",
    "admin_alerts",
    "admin_alert_emails",
}
JOBS = {
    "thresholds": 60,
    "mark_schemes": 60,
    "timetable": 1440,
    "anomaly_scan": 60,
    "link_check": 1440,
    "corpus_gc": 10080,
}


def _user(s: Session, email: str) -> uuid.UUID:
    user: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO users (id, email, role) "
            "VALUES (gen_random_uuid(), :e, 'platform_admin') RETURNING id"
        ),
        {"e": email},
    ).scalar_one()
    return user


def _run(
    s: Session,
    *,
    job: str = "thresholds",
    status: str = "queued",
    by: uuid.UUID | None = None,
) -> uuid.UUID:
    run: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO automation_runs (job_id, trigger, triggered_by, status, finished_at) "
            "VALUES (:j, 'manual', :b, :s, CASE WHEN CAST(:s AS varchar) IN ('queued', 'running') "
            "THEN NULL "
            "ELSE now() END) RETURNING id"
        ),
        {"j": job, "b": by, "s": status},
    ).scalar_one()
    return run


_STAGED = '{"examDate": "2025-05-09"}'


def _draft(
    s: Session,
    *,
    origin: str,
    run: uuid.UUID | None,
    key: str = "k1",
    staged: str | None = _STAGED,
) -> uuid.UUID:
    """A draft; an automation's carries what it staged unless ``staged`` says otherwise."""
    draft: uuid.UUID = s.execute(
        sa.text(
            "INSERT INTO reference_drafts (dataset, key_id, natural_key, op, payload, origin, "
            "automation_run_id, staged_payload) VALUES ('grade_boundaries', :k, '{}', 'upsert', "
            "'{}', :o, :r, CASE WHEN :o LIKE 'automation:%' THEN CAST(:h AS jsonb) END) "
            "RETURNING id"
        ),
        {"k": key, "o": origin, "r": run, "h": staged},
    ).scalar_one()
    return draft


def _alert(s: Session, key: str, *, resolved: bool = False, by: uuid.UUID | None = None) -> None:
    s.execute(
        sa.text(
            "INSERT INTO admin_alerts (dedupe_key, kind, severity, title, body, resolved_at, "
            "resolved_by) VALUES (:k, 'run_failed', 'high', 't', 'b', "
            "CASE WHEN :resolved THEN now() END, :b)"
        ),
        {"k": key, "b": by, "resolved": resolved},
    )


def _refused(sm: sessionmaker[Session], sql: str, params: dict[str, object] | None = None) -> None:
    with pytest.raises(IntegrityError), sm.begin() as s:
        s.execute(sa.text(sql), params or {})


# ── The revision ─────────────────────────────────────────────────────────────


def test_one_head() -> None:
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    # 0072_merge_practice_automation joins this revision with 0071_merge_practice_states, and
    # 0073_merge_run_claim_practice joins that with 0071_upload_run_claim, and
    # 0074_merge_upload_develop joins that with the upload lane, 0075_paper_retry_state follows it,
    # 0076_teacher_upload_idempotency follows that, 0080_paper_selection follows it, and
    # 0081_pearson_january_session follows that. Later migrations sit on top; the head is
    # checked by ancestry, so adding one never breaks this.
    (head_rev,) = scripts.get_heads()
    ancestry = {r.revision for r in scripts.iterate_revisions(head_rev, "base")}
    assert {
        REVISION,
        TEACHER_UPLOAD_IDEMPOTENCY_REVISION,
        PAPER_SELECTION_REVISION,
        PEARSON_JANUARY_REVISION,
    } <= ancestry
    pearson_january = scripts.get_revision(PEARSON_JANUARY_REVISION)
    assert pearson_january is not None
    assert pearson_january.down_revision == PAPER_SELECTION_REVISION
    paper_selection = scripts.get_revision(PAPER_SELECTION_REVISION)
    assert paper_selection is not None
    assert paper_selection.down_revision == TEACHER_UPLOAD_IDEMPOTENCY_REVISION
    teacher_idempotency = scripts.get_revision(TEACHER_UPLOAD_IDEMPOTENCY_REVISION)
    assert teacher_idempotency is not None
    assert teacher_idempotency.down_revision == PAPER_RETRY_REVISION
    paper_retry = scripts.get_revision(PAPER_RETRY_REVISION)
    assert paper_retry is not None
    assert paper_retry.down_revision == UPLOAD_JOIN_REVISION
    upload_join = scripts.get_revision(UPLOAD_JOIN_REVISION)
    assert upload_join is not None
    assert HEAD_REVISION in (upload_join.down_revision or ())
    head = scripts.get_revision(HEAD_REVISION)
    assert head is not None
    assert MERGE_REVISION in (head.down_revision or ())
    merge = scripts.get_revision(MERGE_REVISION)
    assert merge is not None
    assert REVISION in (merge.down_revision or ())
    revision = scripts.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32


MIGRATION = Path(__file__).resolve().parents[1] / (f"lemely/db/migrations/versions/{REVISION}.py")
DRAFT_CONSTRAINTS = (
    "fk_reference_drafts_automation_run_id_automation_runs",
    "ck_reference_drafts_run_is_automation",
    "ck_reference_drafts_staged_is_automation",
    "ck_reference_drafts_staged_payload_object",
)


def _function(name: str) -> ast.FunctionDef:
    tree = ast.parse(MIGRATION.read_text(encoding="utf-8"))
    return next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name
    )


def _executed(node: ast.stmt) -> str | None:
    """The SQL text of an ``op.execute("...")`` statement, else ``None``."""
    if (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr == "execute"
        and node.value.args
        and isinstance(node.value.args[0], ast.Constant)
    ):
        return str(node.value.args[0].value)
    return None


@pytest.mark.parametrize("name", ["upgrade", "downgrade"])
def test_each_direction_sets_lock_timeout_first_and_resets_it_last(name: str) -> None:
    """Nothing behavioural can see a missing timeout; pin it in the source (as 0037 does)."""
    function = _function(name)
    body = function.body[1:] if ast.get_docstring(function) else function.body
    assert _executed(body[0]) == "SET lock_timeout = '5s'"
    assert _executed(body[-1]) == "RESET lock_timeout"


def test_the_draft_constraints_are_validated(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker() as s:
        rows = s.execute(
            sa.text("SELECT conname, convalidated FROM pg_constraint WHERE conname = ANY(:n)"),
            {"n": list(DRAFT_CONSTRAINTS)},
        ).all()
    assert sorted(tuple(r) for r in rows) == sorted((n, True) for n in DRAFT_CONSTRAINTS)


def test_the_migrated_schema_matches_the_models(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    tables = NEW_TABLES | {"reference_drafts"}
    with migrated_sessionmaker.begin() as s:
        context = MigrationContext.configure(
            s.connection(), opts={"compare_type": True, "compare_server_default": True}
        )
        diff = compare_metadata(context, Base.metadata)
        inspector = sa.inspect(s.connection())
        for table in tables:
            checks = {c["name"] for c in inspector.get_check_constraints(table)}
            declared = {
                str(c.name)
                for c in Base.metadata.tables[table].constraints
                if isinstance(c, sa.CheckConstraint)
            }
            assert checks == declared, table
    assert [d for d in diff if any(name in repr(d) for name in tables)] == []


# ── Jobs ─────────────────────────────────────────────────────────────────────


def test_every_job_is_seeded_disabled(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as s:
        rows = s.execute(
            sa.text(
                "SELECT id, enabled, interval_minutes, revision, failures, cursor "
                "FROM automation_jobs"
            )
        ).all()
    assert {r.id: r.interval_minutes for r in rows} == JOBS
    assert {(r.enabled, r.revision, r.failures) for r in rows} == {(False, 1, 0)}
    assert all(r.cursor == {} for r in rows)


def test_jobs_have_no_mode_column(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as s:
        columns = {c["name"] for c in sa.inspect(s.connection()).get_columns("automation_jobs")}
    assert "mode" not in columns
    assert columns == {
        "id",
        "enabled",
        "interval_minutes",
        "next_due_at",
        "revision",
        "failures",
        "cursor",
    }


def test_interval_is_at_least_15_minutes(migrated_sessionmaker: sessionmaker[Session]) -> None:
    _refused(migrated_sessionmaker, "UPDATE automation_jobs SET interval_minutes = 14")


# ── Runs ─────────────────────────────────────────────────────────────────────


def test_two_open_runs_of_one_job_violate_unique(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        _run(s, status="queued")
        _run(s, status="ok")  # finished runs do not count
        _run(s, job="timetable", status="running")
    with pytest.raises(IntegrityError), sm.begin() as s:
        _run(s, status="running")


_RUN = "INSERT INTO automation_runs (job_id, trigger, status)"


@pytest.mark.parametrize(
    "sql",
    [
        f"{_RUN} VALUES ('thresholds', 'x', 'queued')",
        f"{_RUN} VALUES ('thresholds', 'cron', 'x')",
        f"{_RUN} VALUES ('nope', 'cron', 'queued')",
        # a finished run has a finish time, an open one has none
        f"{_RUN} VALUES ('thresholds', 'cron', 'ok')",
        "INSERT INTO automation_runs (job_id, trigger, status, finished_at) "
        "VALUES ('thresholds', 'cron', 'queued', now())",
        # a lease has a token and an expiry together
        "INSERT INTO automation_runs (job_id, trigger, status, lease_token) "
        "VALUES ('thresholds', 'cron', 'running', gen_random_uuid())",
    ],
)
def test_run_checks(migrated_sessionmaker: sessionmaker[Session], sql: str) -> None:
    _refused(migrated_sessionmaker, sql)


def test_run_steps_go_with_their_run_and_cap_the_message(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    step = (
        "INSERT INTO automation_run_steps (run_id, seq, level, code, message) "
        "VALUES (:r, :q, :l, 'c', :m)"
    )
    with sm.begin() as s:
        run = _run(s)
        s.execute(sa.text(step), {"r": run, "q": 1, "l": "ok", "m": "x" * 300})
    with pytest.raises(DataError), sm.begin() as s:
        s.execute(sa.text(step), {"r": run, "q": 2, "l": "ok", "m": "x" * 301})
    _refused(sm, step, {"r": run, "q": 2, "l": "info", "m": "m"})
    _refused(sm, step, {"r": run, "q": 1, "l": "ok", "m": "again"})
    with sm.begin() as s:
        s.execute(sa.text("DELETE FROM automation_runs WHERE id = :r"), {"r": run})
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM automation_run_steps")).scalar_one() == 0


# ── Drafts and changesets ────────────────────────────────────────────────────


def test_automation_changeset_kind_violates_check(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _refused(
        migrated_sessionmaker,
        "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
        "request_sha256) VALUES ('automation', ARRAY['grade_boundaries'], '{}', 'w', "
        "gen_random_uuid(), repeat('a', 64))",
    )


def test_admin_draft_cannot_carry_a_run(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        run = _run(s)
        _draft(s, origin="automation:thresholds", run=run, key="a")
        _draft(s, origin="automation:thresholds", run=None, key="b")
        _draft(s, origin="admin", run=None, key="c")
    with pytest.raises(IntegrityError), sm.begin() as s:
        _draft(s, origin="admin", run=run, key="d")


def test_only_an_automation_draft_carries_a_staged_payload(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        _draft(s, origin="automation:thresholds", run=None, key="a")
        # One left over from a downgrade and re-upgrade has none (insert_draft always sets it).
        _draft(s, origin="automation:thresholds", run=None, key="b", staged=None)
    with pytest.raises(IntegrityError), sm.begin() as s:
        _draft(s, origin="automation:thresholds", run=None, key="c", staged='["examDate"]')
    with pytest.raises(IntegrityError), sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO reference_drafts (dataset, key_id, natural_key, op, payload, origin, "
                "created_by, staged_payload) VALUES ('grade_boundaries', 'c', '{}', 'upsert', "
                "'{}', 'admin', NULL, CAST(:h AS jsonb))"
            ),
            {"h": _STAGED},
        )


def test_deleting_a_run_keeps_its_drafts(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        run = _run(s, status="ok")
        draft = _draft(s, origin="automation:thresholds", run=run)
    with sm.begin() as s:
        s.execute(sa.text("DELETE FROM automation_runs WHERE id = :r"), {"r": run})
    with sm() as s:
        assert s.execute(
            sa.text("SELECT automation_run_id FROM reference_drafts WHERE id = :d"), {"d": draft}
        ).scalars().all() == [None]


# ── Acks, checks, alerts ─────────────────────────────────────────────────────


def test_ack_rules(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    ack = (
        "INSERT INTO reference_anomaly_acks (rule, dataset, key_id, natural_key, finding_sha256, "
        "reason) VALUES ('boundary_outlier', 'grade_boundaries', 'k', '{}', :h, :r)"
    )
    with sm.begin() as s:
        s.execute(sa.text(ack), {"h": "a" * 64, "r": "known"})
        s.execute(sa.text(ack), {"h": "b" * 64, "r": "another value"})
    _refused(sm, ack, {"h": "a" * 64, "r": "same finding"})
    _refused(sm, ack, {"h": "c" * 64, "r": " \t"})
    _refused(sm, ack, {"h": "nothex", "r": "why"})


def test_check_vocabularies(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO source_link_checks (url, result, status, checked_at) "
                "VALUES ('https://a.example/x', 'broken', 404, now())"
            )
        )
        s.execute(
            sa.text(
                "INSERT INTO corpus_object_checks (sha256, result, checked_at) "
                "VALUES (repeat('a', 64), 'missing', now())"
            )
        )
    _refused(
        sm,
        "INSERT INTO source_link_checks (url, result, checked_at) VALUES ('u', 'gone', now())",
    )
    _refused(
        sm,
        "INSERT INTO corpus_object_checks (sha256, result, checked_at) "
        "VALUES (repeat('b', 64), 'gone', now())",
    )


def test_observed_size_only_on_a_mismatch(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    insert = (
        "INSERT INTO corpus_object_checks (sha256, result, observed_bytes, checked_at) "
        "VALUES (repeat('{}', 64), '{}', {}, now())"
    )
    with sm.begin() as s:
        s.execute(sa.text(insert.format("c", "mismatch", 49)))
        s.execute(sa.text(insert.format("d", "missing", "NULL")))
    _refused(sm, insert.format("e", "mismatch", "NULL"))
    _refused(sm, insert.format("e", "ok", 49))
    _refused(sm, insert.format("e", "mismatch", -1))


def test_scan_fingerprints_are_hashes_once_per_rule(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    insert = "INSERT INTO anomaly_scan_fingerprints (rule, fingerprint) VALUES ('{}', '{}')"
    with sm.begin() as s:
        s.execute(sa.text(insert.format("corpus_object", "a" * 64)))
        s.execute(sa.text(insert.format("dataset_empty", "a" * 64)))
    _refused(sm, insert.format("corpus_object", "a" * 64))
    _refused(sm, insert.format("corpus_object", "nothex"))


def test_second_open_alert_with_one_key_violates_unique(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        _alert(s, "run_failed:thresholds", resolved=True)
        _alert(s, "run_failed:thresholds", resolved=True)
        _alert(s, "run_failed:thresholds")
    with pytest.raises(IntegrityError), sm.begin() as s:
        _alert(s, "run_failed:thresholds")
    _refused(
        sm,
        "INSERT INTO admin_alerts (dedupe_key, kind, severity, title, body) "
        "VALUES ('x', 'k', 'urgent', 't', 'b')",
    )


#: Sets ``sent_at`` (allowed) together with another column (refused).
_SENT_AND_CHANGED = "UPDATE admin_alert_emails SET sent_at = now(), severity_high = true"

_LOG_ROW = (
    "INSERT INTO admin_alert_emails (idempotency_key, claimed_at, severity_high, alert_ids) "
    "VALUES ('k', now(), false, ARRAY[gen_random_uuid()])"
)


def test_the_alert_email_log_is_append_only_but_for_sending_once(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        s.execute(sa.text(_LOG_ROW))
    for sql in (
        "UPDATE admin_alert_emails SET severity_high = true",
        _SENT_AND_CHANGED,
        "UPDATE admin_alert_emails SET claimed_at = now() - interval '1 day'",
        "UPDATE admin_alert_emails SET alert_ids = '{}'",
        "DELETE FROM admin_alert_emails",
    ):
        _refused(sm, sql)
    with sm.begin() as s:
        s.execute(sa.text("UPDATE admin_alert_emails SET sent_at = now()"))
    _refused(sm, "UPDATE admin_alert_emails SET sent_at = now() + interval '1 second'")
    _refused(sm, "UPDATE admin_alert_emails SET sent_at = NULL")
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM admin_alert_emails")).scalar_one() == 1


_LOG_TRIGGER_SQL = sa.text(
    "SELECT pg_get_triggerdef(t.oid), pg_get_functiondef(t.tgfoid) FROM pg_trigger t "
    "JOIN pg_class c ON c.oid = t.tgrelid WHERE NOT t.tgisinternal "
    "AND c.relname = 'admin_alert_emails'"
)


def test_create_all_installs_the_same_log_trigger(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    engine = migrated_sessionmaker.kw["bind"]
    with engine.begin() as conn:
        migrated = conn.execute(_LOG_TRIGGER_SQL).all()
        conn.execute(sa.text("DROP SCHEMA public CASCADE"))
        conn.execute(sa.text("CREATE SCHEMA public"))
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        assert conn.execute(_LOG_TRIGGER_SQL).all() == migrated
        conn.execute(sa.text(_LOG_ROW))
    assert len(migrated) == 1
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(sa.text(_SENT_AND_CHANGED))
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE admin_alert_emails SET sent_at = now()"))


def test_published_drafts_are_indexed_by_changeset(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker() as s:
        defs = s.execute(
            sa.text(
                "SELECT indexdef FROM pg_indexes WHERE tablename = 'reference_drafts' "
                "AND indexname = 'ix_reference_drafts_changeset'"
            )
        ).scalars()
        assert defs.all() == [
            "CREATE INDEX ix_reference_drafts_changeset ON public.reference_drafts "
            "USING btree (changeset_id) WHERE (changeset_id IS NOT NULL)"
        ]


# ── Downgrade and purge ──────────────────────────────────────────────────────


def test_up_down_up_keeps_changesets_and_drafts(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    first = _catalog(sm)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
                "request_sha256) VALUES ('publish', ARRAY['grade_boundaries'], '{}', 'w', "
                "gen_random_uuid(), repeat('a', 64))"
            )
        )
        run = _run(s, status="ok")
        draft = _draft(s, origin="automation:thresholds", run=run)
    downgrade_to(DOWN_REVISION)
    down = _catalog(sm)
    assert [row for row in down if row[0] in NEW_TABLES] == []
    assert [r for r in down if r[0] == "reference_drafts" and r[1] == "automation_run_id"] == []
    assert [r for r in down if r[0] == "admin_alert_emails_append_only"] == []
    with sm() as s:
        indexes = (
            "SELECT count(*) FROM pg_indexes WHERE indexname = 'ix_reference_drafts_changeset'"
        )
        assert s.execute(sa.text(indexes)).scalar_one() == 0
        assert s.execute(sa.text("SELECT count(*) FROM reference_changesets")).scalar_one() == 1
        rows = s.execute(sa.text("SELECT id, origin FROM reference_drafts")).all()
        assert [tuple(r) for r in rows] == [(draft, "automation:thresholds")]
    command.upgrade(Config("alembic.ini"), "head")
    assert _catalog(sm) == first
    with sm() as s:
        drafts = s.execute(
            sa.text("SELECT automation_run_id, staged_payload FROM reference_drafts")
        )
        assert [tuple(r) for r in drafts] == [(None, None)]
        assert s.execute(sa.text("SELECT count(*) FROM automation_jobs")).scalar_one() == len(JOBS)


def test_purging_an_admin_keeps_runs_acks_and_alerts(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    with sm.begin() as s:
        admin = _user(s, "gone@example.com")
        run = _run(s, by=admin)
        s.execute(
            sa.text(
                "INSERT INTO reference_anomaly_acks (rule, dataset, key_id, natural_key, "
                "finding_sha256, reason, acked_by) VALUES ('row_unverified', 'grade_boundaries', "
                "'k', '{}', repeat('a', 64), 'known', :a)"
            ),
            {"a": admin},
        )
        _alert(s, "x", resolved=True, by=admin)
        s.execute(sa.text(_LOG_ROW))
    with sm.begin() as s:
        conn = s.connection()
        execute_purge(conn, plan_purge(conn, ("lemelyig.com",)))
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM users")).scalar_one() == 0
        runs = s.execute(sa.text("SELECT id, triggered_by FROM automation_runs")).all()
        assert [tuple(r) for r in runs] == [(run, None)]
        acks = s.execute(sa.text("SELECT acked_by FROM reference_anomaly_acks"))
        assert acks.scalars().all() == [None]
        alerts = s.execute(sa.text("SELECT resolved_by FROM admin_alerts"))
        assert alerts.scalars().all() == [None]
