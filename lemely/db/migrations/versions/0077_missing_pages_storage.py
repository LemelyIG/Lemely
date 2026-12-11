"""Storage for the missing-pages feature (design v17 §6.1, D1-G2).

Revision ID: 0077_missing_pages_storage
Revises: 0082_console_question_overrides

Five new tables and no change to any existing one: ``feature_switches`` (both rows seeded off,
epoch 0), ``upload_scheme_versions``, ``marking_generations``, ``result_publications`` and
``publish_receipts`` (the replay receipt of a publish request, which an uploader-only publish
needs because it makes no publication row; v17 §5.1). Nothing reads or writes them yet. The database holds the invariants the design lists: one
record per row, scoped composite keys that carry ``lane`` so a publication can never name a side
row or another record, one live claim, no output without an acquired lease, and no content on a
row that ended without a result.

Access (D1-G2). Deploy migrates on push, and a writable ``feature_switches`` could turn the
feature on. The pipeline checks the ``postgres`` default privileges before this runs
(``scripts/check_default_acl.py``); this migration also revokes from ``PUBLIC``, ``anon`` and
``authenticated`` (each only if it exists) and, in the same transaction, raises if any of them
still holds a privilege on a new table, so nothing is left half-applied.

Locks. ``CREATE TABLE ... REFERENCES`` takes ``SHARE ROW EXCLUSIVE`` on ``users``,
``uploads``, ``teacher_papers`` and ``attempts``, which blocks their writes. The locks are held
until the upgrade transaction commits (``env.py`` runs the whole invocation in one), not only
for the statement. ``SET LOCAL lock_timeout`` makes a held lock fail the migration, and with it the
transaction, in five seconds instead of queueing every writer behind it; re-running is safe.
Both directions ``RESET lock_timeout`` at the end, because ``env.py`` shares one transaction
across the migrations of an invocation.

Downgrade drops the five tables, the receipts first (they point at the other two). The design's rollback never downgrades (a revert keeps this
file), so it exists for the migration tests and for a database that has not used the feature.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0077_missing_pages_storage"
down_revision: str | Sequence[str] | None = "0082_console_question_overrides"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CLIENT_ROLES = ("anon", "authenticated")
# Every client role is checked, and PUBLIC (grantee 0), which every role inherits.
TABLES = (
    "marking_generations",
    "result_publications",
    "feature_switches",
    "upload_scheme_versions",
    "publish_receipts",
)

READABLE_STATES = "('draft','current','replaced')"
CLEARED_STATES = "('held','failed','superseded','withdrawn')"
SUPPLIED_MARKS_COMMENT = (
    "The whole paper's mark total (N5), not the share the supplied pages carry; "
    "awarded_marks is out of this total."
)

# Check constraints by short name; the stored name is ck_<table>_<short name>. The ORM model
# declares the same text and a test compares the two.
FEATURE_SWITCH_CHECKS: dict[str, str] = {
    "name_known": "name IN ('missing_pages','missing_pages_mcq')",
    "epoch_not_negative": "epoch >= 0",
    "drain_only_when_off": "NOT (enabled AND pending_drain_epoch IS NOT NULL)",
}
SCHEME_VERSION_CHECKS: dict[str, str] = {
    "version_positive": "version >= 1",
    "source_kind_known": (
        "source_kind IN ('sibling_upload','corpus','model_parse','official_attempt')"
    ),
    "live_has_scheme": "retired_at IS NOT NULL OR scheme IS NOT NULL",
}
GENERATION_CHECKS: dict[str, str] = {
    # Enumerations.
    "lane_known": "lane IN ('main','side')",
    "scope_known": "scope IN ('complete','partial','unverified_completeness')",
    "state_known": (
        "state IN ('claimed','draft','current','replaced','held','failed','superseded','withdrawn')"
    ),
    "origin_known": "origin IN ('run','imported')",
    "generation_positive": "generation >= 1",
    "format_known": "format IN ('theory','mcq')",
    "basis_known": "completeness_basis IN ('unknown','known_missing','known_missing_zero')",
    "evidence_version_shape": "evidence_version ~ '^[A-Za-z0-9._+-]{1,64}$'",
    "hold_reason_code": "hold_reason ~ '^[a-z_]{1,40}$'",
    # v5 shape.
    "one_record": "(teacher_paper_id IS NULL) <> (upload_id IS NULL)",
    "student_partial_only": "upload_id IS NULL OR scope <> 'complete'",
    "student_fence": "upload_id IS NULL OR run_attempt IS NOT NULL",
    "teacher_fence": "teacher_paper_id IS NULL OR origin = 'imported' OR run_stamp IS NOT NULL",
    "consent": "scope = 'complete' OR consent_at IS NOT NULL",
    "side_is_partial": "lane = 'main' OR scope <> 'complete'",
    "side_never_current": "lane = 'main' OR state NOT IN ('current','replaced')",
    "import_shape": "origin = 'run' OR (scope = 'complete' AND NOT pins_verified)",
    "readable_has_inputs": (
        f"state NOT IN {READABLE_STATES} OR (report IS NOT NULL AND report_sha256 IS NOT NULL "
        "AND input_revision IS NOT NULL AND resolved_inputs IS NOT NULL "
        "AND scope_snapshot IS NOT NULL)"
    ),
    "denominator": (
        f"scope = 'complete' OR state NOT IN {READABLE_STATES} OR "
        "(awarded_marks IS NOT NULL AND supplied_marks > 0 "
        "AND awarded_marks BETWEEN 0 AND supplied_marks)"
    ),
    "retention": f"state IN {READABLE_STATES} OR report IS NULL",
    # v17 additions.
    "epochs_at_claim": "scope = 'complete' OR (main_epoch IS NOT NULL AND mcq_epoch IS NOT NULL)",
    "feature_claim_expires": "scope = 'complete' OR lease_expires_at IS NOT NULL",
    "acquired_pair": "(lease_token IS NULL) = (lease_acquired_at IS NULL)",
    "output_needs_lease": (
        f"scope = 'complete' OR state NOT IN {READABLE_STATES} OR lease_token IS NOT NULL"
    ),
    "scheme_needs_upload": "scheme_version_id IS NULL OR upload_id IS NOT NULL",
    "upload_output_needs_scheme": (
        f"upload_id IS NULL OR state NOT IN {READABLE_STATES} OR scheme_version_id IS NOT NULL"
    ),
    "readable_has_format": (
        f"scope = 'complete' OR state NOT IN {READABLE_STATES} OR format IS NOT NULL"
    ),
    "basis_shape": (
        f"state NOT IN {READABLE_STATES} OR CASE scope "
        "WHEN 'complete' THEN completeness_basis IS NULL "
        "WHEN 'partial' THEN completeness_basis IS NOT DISTINCT FROM 'known_missing' "
        "ELSE completeness_basis IS NOT NULL "
        "AND completeness_basis IN ('unknown','known_missing_zero') END"
    ),
    "basis_evidence": (
        "completeness_basis IS NULL OR completeness_basis = 'unknown' "
        "OR evidence_version IS NOT NULL"
    ),
    "cleared": (
        f"state NOT IN {CLEARED_STATES} OR (report IS NULL AND report_sha256 IS NULL "
        "AND resolved_inputs IS NULL AND scope_snapshot IS NULL AND mark_scheme IS NULL "
        "AND metadata IS NULL AND page_crops IS NULL AND progress IS NULL "
        "AND awarded_marks IS NULL AND supplied_marks IS NULL "
        "AND flagged_leaf_ids = '[]'::jsonb AND review_row_ids = '[]'::jsonb)"
    ),
}
PUBLICATION_CHECKS: dict[str, str] = {
    "lane_main": "lane = 'main'",
    "kind_known": "kind IN ('official','partial')",
    "authority_known": (
        "authority IN ('teacher_publish','batch_release','teacher_link','owner_consent',"
        "'automatic')"
    ),
    "retire_reason_known": (
        "retire_reason IN ('replaced','relink','unlink','demotion','delete','class_link',"
        "'superseded','official_result','outside','shutdown')"
    ),
    "one_record": "(teacher_paper_id IS NULL) <> (upload_id IS NULL)",
    "kind_scope": "(kind = 'official') = (scope = 'complete')",
    "partial_no_attempt": "kind = 'official' OR attempt_id IS NULL",
    "official_teacher_only": "kind = 'partial' OR upload_id IS NULL",
    "automatic_shape": "authority <> 'automatic' OR (approved_by IS NULL AND kind = 'official')",
    "retired_pair": "(retired_at IS NULL) = (retire_reason IS NULL)",
    "retired_lease_only_on_delete": (
        "retired_lease IS NULL OR retire_reason IS NOT DISTINCT FROM 'delete'"
    ),
}


def _uuid() -> postgresql.UUID:
    return postgresql.UUID(as_uuid=True)


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def _timestamp() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _checks(table: str, checks: dict[str, str]) -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint(sql, name=op.f(f"ck_{table}_{name}")) for name, sql in checks.items()
    ]


def revoke_client_access(
    connection: sa.engine.Connection, roles: Sequence[str] = CLIENT_ROLES
) -> None:
    """Revoke every privilege on the new tables from PUBLIC and each of ``roles`` that exists."""
    targets = ", ".join(TABLES)
    connection.execute(sa.text(f"REVOKE ALL ON {targets} FROM PUBLIC"))
    quote = connection.dialect.identifier_preparer.quote
    present = connection.execute(
        sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:roles)"),
        {"roles": list(roles)},
    ).scalars()
    for role in sorted(present):
        connection.execute(sa.text(f"REVOKE ALL ON {targets} FROM {quote(role)}"))


def assert_closed_to_clients(connection: sa.engine.Connection) -> None:
    """Raise, inside the caller's transaction, if PUBLIC or a client role holds any privilege."""
    tables = ", ".join(f"'{t}'" for t in TABLES)
    roles = ", ".join(f"'{r}'" for r in CLIENT_ROLES)
    # Both lists are module constants, never input, so the interpolation is safe.
    connection.execute(
        sa.text(
            f"""
            DO $$
            DECLARE offenders text;
            BEGIN
              SELECT string_agg(c.relname || ' -> ' || coalesce(r.rolname, 'PUBLIC'), ', '
                                ORDER BY c.relname, r.rolname)
                INTO offenders
                FROM pg_class c
                CROSS JOIN LATERAL aclexplode(c.relacl) a
                LEFT JOIN pg_roles r ON r.oid = a.grantee
               WHERE c.relnamespace = 'public'::regnamespace
                 AND c.relname IN ({tables})
                 AND (a.grantee = 0 OR r.rolname IN ({roles}));
              IF offenders IS NOT NULL THEN
                RAISE EXCEPTION 'missing-pages storage is open to clients: %', offenders;
              END IF;
            END $$;
            """  # noqa: S608
        )
    )


def upgrade() -> None:
    """Upgrade schema."""
    connection = op.get_bind()
    connection.execute(sa.text("SET LOCAL lock_timeout = '5s'"))

    op.create_table(
        "feature_switches",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("epoch", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("pending_drain_epoch", sa.BigInteger(), nullable=True),
        sa.Column("changed_by", _uuid(), nullable=True),
        sa.Column("changed_at", _timestamp(), server_default=sa.func.now(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        *_checks("feature_switches", FEATURE_SWITCH_CHECKS),
        sa.ForeignKeyConstraint(
            ["changed_by"],
            ["users.id"],
            name=op.f("fk_feature_switches_changed_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_feature_switches")),
    )
    op.create_index(
        "ix_feature_switches_changed_by",
        "feature_switches",
        ["changed_by"],
        postgresql_where=sa.text("changed_by IS NOT NULL"),
    )
    op.execute(
        "INSERT INTO feature_switches (name) VALUES ('missing_pages'), ('missing_pages_mcq')"
    )

    op.create_table(
        "upload_scheme_versions",
        sa.Column("id", _uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("upload_id", _uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_revision", sa.Text(), nullable=False),
        sa.Column("input_identity", sa.Text(), nullable=False),
        sa.Column("scheme_sha256", sa.Text(), nullable=False),
        sa.Column("scheme", _jsonb(), nullable=True),
        sa.Column("created_at", _timestamp(), server_default=sa.func.now(), nullable=False),
        sa.Column("retired_at", _timestamp(), nullable=True),
        *_checks("upload_scheme_versions", SCHEME_VERSION_CHECKS),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["uploads.id"],
            name=op.f("fk_upload_scheme_versions_upload_id_uploads"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_upload_scheme_versions")),
        sa.UniqueConstraint(
            "upload_id", "version", name=op.f("uq_upload_scheme_versions_upload_id")
        ),
        sa.UniqueConstraint("id", "upload_id", name=op.f("uq_upload_scheme_versions_id")),
    )
    op.create_index(
        "uq_upload_scheme_live",
        "upload_scheme_versions",
        ["upload_id"],
        unique=True,
        postgresql_where=sa.text("retired_at IS NULL"),
    )

    op.create_table(
        "marking_generations",
        sa.Column("id", _uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("teacher_paper_id", _uuid(), nullable=True),
        sa.Column("upload_id", _uuid(), nullable=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("lane", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), server_default="run", nullable=False),
        sa.Column("pins_verified", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("run_stamp", _timestamp(), nullable=True),
        sa.Column("run_attempt", sa.Integer(), nullable=True),
        sa.Column("claim_identity", sa.Text(), nullable=False),
        sa.Column("resolved_inputs", _jsonb(), nullable=True),
        sa.Column("input_revision", sa.Text(), nullable=True),
        sa.Column("scope_snapshot", _jsonb(), nullable=True),
        sa.Column("progress", _jsonb(), nullable=True),
        sa.Column("consent_by", _uuid(), nullable=True),
        sa.Column("consent_at", _timestamp(), nullable=True),
        sa.Column("mark_scheme", _jsonb(), nullable=True),
        sa.Column("metadata", _jsonb(), nullable=True),
        sa.Column("page_crops", _jsonb(), nullable=True),
        sa.Column("report", _jsonb(), nullable=True),
        sa.Column("report_sha256", sa.Text(), nullable=True),
        sa.Column(
            "flagged_leaf_ids", _jsonb(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column(
            "review_row_ids", _jsonb(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("awarded_marks", sa.Integer(), nullable=True),
        sa.Column("supplied_marks", sa.Integer(), nullable=True, comment=SUPPLIED_MARKS_COMMENT),
        sa.Column("hold_reason", sa.Text(), nullable=True),
        sa.Column("created_at", _timestamp(), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", _timestamp(), nullable=True),
        sa.Column("format", sa.Text(), nullable=True),
        sa.Column("completeness_basis", sa.Text(), nullable=True),
        sa.Column("evidence_version", sa.Text(), nullable=True),
        sa.Column("lease_token", _uuid(), nullable=True),
        sa.Column("lease_acquired_at", _timestamp(), nullable=True),
        sa.Column("lease_expires_at", _timestamp(), nullable=True),
        sa.Column("main_epoch", sa.BigInteger(), nullable=True),
        sa.Column("mcq_epoch", sa.BigInteger(), nullable=True),
        sa.Column("scheme_version_id", _uuid(), nullable=True),
        *_checks("marking_generations", GENERATION_CHECKS),
        sa.ForeignKeyConstraint(
            ["teacher_paper_id"],
            ["teacher_papers.id"],
            name=op.f("fk_marking_generations_teacher_paper_id_teacher_papers"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["uploads.id"],
            name=op.f("fk_marking_generations_upload_id_uploads"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["consent_by"],
            ["users.id"],
            name=op.f("fk_marking_generations_consent_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["scheme_version_id", "upload_id"],
            ["upload_scheme_versions.id", "upload_scheme_versions.upload_id"],
            name=op.f("fk_marking_generations_scheme_version_id_upload_scheme_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_marking_generations")),
        sa.UniqueConstraint(
            "id", "lane", "scope", "teacher_paper_id", name=op.f("uq_generation_key_paper")
        ),
        sa.UniqueConstraint(
            "id", "lane", "scope", "upload_id", name=op.f("uq_generation_key_upload")
        ),
    )
    op.create_index(
        "uq_generation_paper",
        "marking_generations",
        ["teacher_paper_id", "generation"],
        unique=True,
        postgresql_where=sa.text("teacher_paper_id IS NOT NULL"),
    )
    op.create_index(
        "uq_generation_upload",
        "marking_generations",
        ["upload_id", "generation"],
        unique=True,
        postgresql_where=sa.text("upload_id IS NOT NULL"),
    )
    op.create_index(
        "uq_generation_claim_paper",
        "marking_generations",
        ["teacher_paper_id"],
        unique=True,
        postgresql_where=sa.text("state = 'claimed' AND teacher_paper_id IS NOT NULL"),
    )
    op.create_index(
        "uq_generation_claim_upload",
        "marking_generations",
        ["upload_id"],
        unique=True,
        postgresql_where=sa.text("state = 'claimed' AND upload_id IS NOT NULL"),
    )
    # A paper has one current complete and one current non-complete; an upload has one.
    op.create_index(
        "uq_generation_current_paper",
        "marking_generations",
        ["teacher_paper_id", sa.text("(scope = 'complete')")],
        unique=True,
        postgresql_where=sa.text("state = 'current' AND teacher_paper_id IS NOT NULL"),
    )
    op.create_index(
        "uq_generation_current_upload",
        "marking_generations",
        ["upload_id"],
        unique=True,
        postgresql_where=sa.text("state = 'current' AND upload_id IS NOT NULL"),
    )
    op.create_index(
        "ix_generation_consent_by",
        "marking_generations",
        ["consent_by"],
        postgresql_where=sa.text("consent_by IS NOT NULL"),
    )
    op.create_index(
        "ix_generation_scheme",
        "marking_generations",
        ["scheme_version_id"],
        postgresql_where=sa.text("scheme_version_id IS NOT NULL"),
    )

    op.create_table(
        "result_publications",
        sa.Column("id", _uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("generation_id", _uuid(), nullable=False),
        sa.Column("lane", sa.Text(), server_default="main", nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("teacher_paper_id", _uuid(), nullable=True),
        sa.Column("upload_id", _uuid(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("student_id", _uuid(), nullable=False),
        sa.Column("attempt_id", _uuid(), nullable=True),
        sa.Column(
            "acknowledged_leaf_ids", _jsonb(), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("approved_by", _uuid(), nullable=True),
        sa.Column("authority", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("request_digest", sa.Text(), nullable=False),
        sa.Column("published_at", _timestamp(), server_default=sa.func.now(), nullable=False),
        sa.Column("retired_at", _timestamp(), nullable=True),
        sa.Column("retire_reason", sa.Text(), nullable=True),
        sa.Column("retired_lease", sa.Integer(), nullable=True),
        *_checks("result_publications", PUBLICATION_CHECKS),
        sa.ForeignKeyConstraint(
            ["generation_id"],
            ["marking_generations.id"],
            name=op.f("fk_result_publications_generation_id_marking_generations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["generation_id", "lane", "scope", "teacher_paper_id"],
            [
                "marking_generations.id",
                "marking_generations.lane",
                "marking_generations.scope",
                "marking_generations.teacher_paper_id",
            ],
            name=op.f("fk_result_publications_generation_paper"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["generation_id", "lane", "scope", "upload_id"],
            [
                "marking_generations.id",
                "marking_generations.lane",
                "marking_generations.scope",
                "marking_generations.upload_id",
            ],
            name=op.f("fk_result_publications_generation_upload"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["users.id"],
            name=op.f("fk_result_publications_student_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["attempts.id"],
            name=op.f("fk_result_publications_attempt_id_attempts"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["approved_by"],
            ["users.id"],
            name=op.f("fk_result_publications_approved_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_result_publications")),
    )
    op.create_index(
        "uq_publication_live_paper",
        "result_publications",
        ["teacher_paper_id", "kind"],
        unique=True,
        postgresql_where=sa.text("retired_at IS NULL AND teacher_paper_id IS NOT NULL"),
    )
    op.create_index(
        "uq_publication_live_upload",
        "result_publications",
        ["upload_id", "kind"],
        unique=True,
        postgresql_where=sa.text("retired_at IS NULL AND upload_id IS NOT NULL"),
    )
    op.create_index(
        "uq_publication_key",
        "result_publications",
        ["approved_by", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("authority <> 'automatic'"),
    )
    op.create_index(
        "uq_publication_key_auto",
        "result_publications",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("authority = 'automatic'"),
    )
    # No predicate: the cascade from users runs ``DELETE ... WHERE student_id = $1``, which does not
    # imply ``retired_at IS NULL``, so a partial index could not serve it.
    op.create_index("ix_publication_student", "result_publications", ["student_id"])
    op.create_index("ix_publication_generation", "result_publications", ["generation_id"])
    op.create_index(
        "ix_publication_attempt",
        "result_publications",
        ["attempt_id"],
        postgresql_where=sa.text("attempt_id IS NOT NULL"),
    )
    op.create_index(
        "ix_publication_approved",
        "result_publications",
        ["approved_by"],
        postgresql_where=sa.text("approved_by IS NOT NULL"),
    )
    op.create_index("ix_publication_paper", "result_publications", ["teacher_paper_id"])
    op.create_index("ix_publication_upload", "result_publications", ["upload_id"])

    op.create_table(
        "publish_receipts",
        sa.Column("id", _uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("generation_id", _uuid(), nullable=False),
        sa.Column("publication_id", _uuid(), nullable=True),
        sa.Column("actor_id", _uuid(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("request_digest", sa.Text(), nullable=False),
        sa.Column("created_at", _timestamp(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["generation_id"],
            ["marking_generations.id"],
            name=op.f("fk_publish_receipts_generation_id_marking_generations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["publication_id"],
            ["result_publications.id"],
            name=op.f("fk_publish_receipts_publication_id_result_publications"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_publish_receipts_actor_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_publish_receipts")),
    )
    # One key space per actor, whichever way a request was answered. Its leading column also
    # serves the cascade from ``users`` (``DELETE ... WHERE actor_id = $1``).
    op.create_index(
        "uq_publish_receipt_key",
        "publish_receipts",
        ["actor_id", "idempotency_key"],
        unique=True,
    )
    op.create_index("ix_publish_receipt_generation", "publish_receipts", ["generation_id"])
    op.create_index(
        "ix_publish_receipt_publication",
        "publish_receipts",
        ["publication_id"],
        postgresql_where=sa.text("publication_id IS NOT NULL"),
    )

    revoke_client_access(connection)
    assert_closed_to_clients(connection)

    # ``env.py`` runs every migration of an invocation in ONE shared transaction, so the SET LOCAL
    # above would otherwise stay in force for each migration chained after this one.
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    """Downgrade schema. Dropping a table drops its indexes and constraints."""
    connection = op.get_bind()
    connection.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    op.drop_table("publish_receipts")
    op.drop_table("result_publications")
    op.drop_table("marking_generations")
    op.drop_table("upload_scheme_versions")
    op.drop_table("feature_switches")
    op.execute("RESET lock_timeout")
