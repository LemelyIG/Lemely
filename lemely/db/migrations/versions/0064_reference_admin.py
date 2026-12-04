"""Reference-data admin console: changesets, drafts, corpus files, reference version.

Revision ID: 0064_reference_admin
Revises: 0062_quiz_marking_claim
Create Date: 2026-11-30 00:00:00.000000

Additive only:

* ``reference_changesets`` and ``reference_change_rows``: each publish or rollback and the
  before/after of every key it touched. The rows are the rollback snapshot, so a BEFORE UPDATE OR
  DELETE trigger (0057's ``admin_audit_log_append_only()``) refuses to change them. Changesets are
  append-only too (``reference_changesets_append_only()``), except an UPDATE that only clears
  ``created_by``: the ``SET NULL`` of a deleted admin.
  ``position`` orders changesets: an identity value taken at INSERT, which a publish runs while it
  holds the exclusive reference advisory lock. ``created_at`` is the transaction's start, before
  the wait for that lock, so it can put them in the wrong order.
* ``reference_drafts``: staged edits, at most one pending per ``(dataset, key_id)``.
* ``corpus_files`` (by content hash) and ``corpus_uploads`` (uploads in progress).
* ``admin_changeset_id`` on ``component_thresholds``, ``option_thresholds``, ``exam_dates`` and
  ``subjects``: the changeset that owns the row, NULL when no admin has written it.
* ``reference_version``: one counter, seeded ``(1, 1)``. ``reference_version_bump()`` raises it
  once per transaction from a constraint trigger on eight tables. The trigger is DEFERRABLE
  INITIALLY DEFERRED, so the counter row is locked only while a transaction commits and a long
  ingest never blocks a teacher's mark-scheme upload. It inserts the row if it is missing. Its own
  ``search_path`` is fixed, so a writer that changed its own still commits.

Every user foreign key is ``SET NULL``, so purging an admin keeps the history. The foreign keys to
``reference_changesets`` and ``papers`` are NO ACTION.

**Later migrations:** writing rows of a watched table queues deferred trigger events, and ``ALTER
TABLE`` on that table then fails with "cannot ALTER TABLE ... because it has pending trigger
events". ``env.py`` runs all migrations of one run in one transaction, so a migration that writes a
watched table must ``SET CONSTRAINTS ALL IMMEDIATE`` (and ``SET CONSTRAINTS ALL DEFERRED`` after)
before it, or a later migration, alters that table. ``SET CONSTRAINTS ALL IMMEDIATE`` fires the
queued bumps at once, so the ``reference_version`` row stays locked until the whole migration run
commits: every grading commit that stores a mark scheme waits for it. Keep such migrations short.

**Lock behaviour:** each ``ADD COLUMN`` and foreign key takes a brief ACCESS EXCLUSIVE or SHARE ROW
EXCLUSIVE lock (nullable column, no rewrite), and ``CREATE TRIGGER`` a SHARE ROW EXCLUSIVE lock, on
the watched tables and on ``users`` and ``papers`` (referenced). They are held until the migration
commits, so writers of those tables wait for it. ``lock_timeout`` makes a blocked statement fail
fast and the whole migration roll back; both directions reset it, because ``env.py`` shares the
transaction with the next migration.

``downgrade`` refuses while any changeset or pending draft exists: they are the record of who
changed what students are graded against, and edits not yet published. It also refuses while
``corpus_files`` has a row (a script can store one without a changeset) or an upload is still
open, verifying or verified: dropping them would orphan stored objects nothing indexes. The four
tables are locked first, so none can gain a row between the check and the drop.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0064_reference_admin"
down_revision: str | Sequence[str] | None = "0062_quiz_marking_claim"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNED_TABLES = ("component_thresholds", "option_thresholds", "exam_dates", "subjects")
_WATCHED_TABLES = (
    "component_thresholds",
    "option_thresholds",
    "exam_dates",
    "mark_schemes",
    "subjects",
    "syllabus_papers",
    "subject_topics",
    "corpus_files",
)

#: The ORM declares the same SQL (``lemely.db.models.reference_admin``); the parity test compares
#: the catalogue definitions of the functions and the triggers.
_BUMP_FUNCTION = """
CREATE OR REPLACE FUNCTION reference_version_bump() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    -- NULL before the setting's first use on a connection, '' after a transaction that used it.
    IF current_setting('lemely.reference_bumped', true) IS DISTINCT FROM txid_current()::text THEN
        INSERT INTO reference_version AS v (id, version) VALUES (1, 1)
        ON CONFLICT (id) DO UPDATE SET version = v.version + 1;
        PERFORM set_config('lemely.reference_bumped', txid_current()::text, true);
    END IF;
    RETURN NULL;
END;
$$
"""

_BUMP_TRIGGER = """
CREATE CONSTRAINT TRIGGER trg_{table}_reference_version
AFTER INSERT OR UPDATE OR DELETE ON {table}
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION reference_version_bump()
"""

_CHANGESETS_FUNCTION = """
CREATE OR REPLACE FUNCTION reference_changesets_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- Deleting an admin clears created_by (ON DELETE SET NULL); nothing else may change.
    IF TG_OP = 'UPDATE' AND NEW.created_by IS NULL
        AND to_jsonb(NEW) - 'created_by' = to_jsonb(OLD) - 'created_by' THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END;
$$
"""

_CHANGESETS_TRIGGER = """
CREATE TRIGGER trg_reference_changesets_append_only
BEFORE UPDATE OR DELETE ON reference_changesets
FOR EACH ROW EXECUTE FUNCTION reference_changesets_append_only()
"""

_CHANGE_ROWS_TRIGGER = """
CREATE TRIGGER trg_reference_change_rows_append_only
BEFORE UPDATE OR DELETE ON reference_change_rows
FOR EACH ROW EXECUTE FUNCTION admin_audit_log_append_only()
"""


def _uuid_pk() -> sa.Column[uuid.UUID]:
    return sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def _created_at() -> sa.Column[datetime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def _jsonb(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, postgresql.JSONB(astext_type=sa.Text()), nullable=nullable)


def _foreign_key(
    table: str, column: str, target: str, *, ondelete: str | None = None
) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target}.id"],
        name=op.f(f"fk_{table}_{column}_{target}"),
        ondelete=ondelete,
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("SET lock_timeout = '5s'")

    op.create_table(
        "reference_changesets",
        _uuid_pk(),
        sa.Column("position", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("datasets", postgresql.ARRAY(sa.Text()), nullable=False),
        _jsonb("summary"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("request_id", sa.UUID(), nullable=False),
        sa.Column("request_sha256", sa.Text(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("reverts_id", sa.UUID(), nullable=True),
        _created_at(),
        sa.CheckConstraint(
            "kind IN ('publish', 'rollback')", name=op.f("ck_reference_changesets_kind_known")
        ),
        sa.CheckConstraint(
            "(kind = 'rollback') = (reverts_id IS NOT NULL)",
            name=op.f("ck_reference_changesets_rollback_names_target"),
        ),
        sa.CheckConstraint(
            "request_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_reference_changesets_request_sha256_hex"),
        ),
        _foreign_key("reference_changesets", "created_by", "users", ondelete="SET NULL"),
        _foreign_key("reference_changesets", "reverts_id", "reference_changesets"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reference_changesets")),
        sa.UniqueConstraint("position", name=op.f("uq_reference_changesets_position")),
        sa.UniqueConstraint("request_id", name=op.f("uq_reference_changesets_request_id")),
        sa.UniqueConstraint("reverts_id", name=op.f("uq_reference_changesets_reverts_id")),
    )
    op.execute(_CHANGESETS_FUNCTION)
    op.execute(_CHANGESETS_TRIGGER)

    op.create_table(
        "reference_change_rows",
        sa.Column("changeset_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("key_id", sa.Text(), nullable=False),
        _jsonb("natural_key"),
        _jsonb("before", nullable=True),
        _jsonb("after", nullable=True),
        _foreign_key("reference_change_rows", "changeset_id", "reference_changesets"),
        sa.PrimaryKeyConstraint("changeset_id", "seq", name=op.f("pk_reference_change_rows")),
        sa.UniqueConstraint(
            "changeset_id", "dataset", "key_id", name="uq_reference_change_rows_key"
        ),
    )
    op.create_index("ix_reference_change_rows_key", "reference_change_rows", ["dataset", "key_id"])
    op.execute(_CHANGE_ROWS_TRIGGER)

    op.create_table(
        "corpus_uploads",
        _uuid_pk(),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("object_path", sa.Text(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'open'"), nullable=False),
        _jsonb("facts", nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        _created_at(),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_corpus_uploads_sha256_hex")),
        sa.CheckConstraint("bytes > 0", name=op.f("ck_corpus_uploads_bytes_positive")),
        sa.CheckConstraint(
            "status IN ('open', 'verifying', 'verified', 'rejected', 'expired')",
            name=op.f("ck_corpus_uploads_status_known"),
        ),
        _foreign_key("corpus_uploads", "created_by", "users", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_corpus_uploads")),
        sa.UniqueConstraint("object_path", name=op.f("uq_corpus_uploads_object_path")),
    )

    op.create_table(
        "reference_drafts",
        _uuid_pk(),
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("key_id", sa.Text(), nullable=False),
        _jsonb("natural_key"),
        sa.Column("op", sa.String(length=16), nullable=False),
        _jsonb("payload", nullable=True),
        sa.Column("base_sha256", sa.Text(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("import_id", sa.UUID(), nullable=True),
        sa.Column("upload_id", sa.UUID(), nullable=True),
        sa.Column("changeset_id", sa.UUID(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        _created_at(),
        sa.CheckConstraint("op IN ('upsert', 'delete')", name=op.f("ck_reference_drafts_op_known")),
        sa.CheckConstraint(
            "status IN ('pending', 'published', 'discarded')",
            name=op.f("ck_reference_drafts_status_known"),
        ),
        sa.CheckConstraint(
            "op = 'delete' OR payload IS NOT NULL",
            name=op.f("ck_reference_drafts_upsert_has_payload"),
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_reference_drafts_revision_min")),
        _foreign_key("reference_drafts", "upload_id", "corpus_uploads"),
        _foreign_key("reference_drafts", "changeset_id", "reference_changesets"),
        _foreign_key("reference_drafts", "created_by", "users", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reference_drafts")),
    )
    op.create_index(
        "uq_reference_drafts_pending_key",
        "reference_drafts",
        ["dataset", "key_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "corpus_files",
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("paper_id", sa.UUID(), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("uploaded_by", sa.UUID(), nullable=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("admin_changeset_id", sa.UUID(), nullable=True),
        _created_at(),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_corpus_files_sha256_hex")),
        sa.CheckConstraint(
            "kind IN ('question_paper', 'mark_scheme', 'insert', 'source_pdf', 'other')",
            name=op.f("ck_corpus_files_kind_known"),
        ),
        sa.CheckConstraint("bytes > 0", name=op.f("ck_corpus_files_bytes_positive")),
        _foreign_key("corpus_files", "paper_id", "papers"),
        _foreign_key("corpus_files", "uploaded_by", "users", ondelete="SET NULL"),
        _foreign_key("corpus_files", "admin_changeset_id", "reference_changesets"),
        sa.PrimaryKeyConstraint("sha256", name=op.f("pk_corpus_files")),
    )
    op.create_index("ix_corpus_files_kind_paper", "corpus_files", ["kind", "paper_id"])

    for table in _OWNED_TABLES:
        op.add_column(table, sa.Column("admin_changeset_id", sa.UUID(), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_admin_changeset_id_reference_changesets"),
            table,
            "reference_changesets",
            ["admin_changeset_id"],
            ["id"],
        )

    op.create_table(
        "reference_version",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_reference_version_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reference_version")),
    )
    op.execute("INSERT INTO reference_version (id, version) VALUES (1, 1)")
    op.execute(_BUMP_FUNCTION)
    for table in _WATCHED_TABLES:
        op.execute(_BUMP_TRIGGER.format(table=table))

    op.execute("RESET lock_timeout")


def _refuse_if_any(probe: str, message: str) -> None:
    """Raise ``RuntimeError(message)`` when the ``SELECT 1 ... LIMIT 1`` probe finds a row."""
    if op.get_bind().execute(sa.text(probe)).first() is not None:
        raise RuntimeError(message)


def downgrade() -> None:
    """Downgrade schema. Refuses while any row the module docstring names exists."""
    op.execute("SET lock_timeout = '5s'")
    op.execute(
        "LOCK TABLE reference_changesets, reference_drafts, corpus_files, corpus_uploads "
        "IN ACCESS EXCLUSIVE MODE"
    )
    _refuse_if_any(
        "SELECT 1 FROM reference_changesets LIMIT 1",
        "Cannot downgrade 0064_reference_admin: reference_changesets still has rows. They are the "
        "record of who changed the data students are graded against and the only way to roll it "
        "back. Downgrading past 0064 is not possible once anything was published.",
    )
    _refuse_if_any(
        "SELECT 1 FROM reference_drafts WHERE status = 'pending' LIMIT 1",
        "Cannot downgrade 0064_reference_admin: reference_drafts holds pending edits, which "
        "would be lost silently. Publish or discard them first.",
    )
    _refuse_if_any(
        "SELECT 1 FROM corpus_files LIMIT 1",
        "Cannot downgrade 0064_reference_admin: corpus_files still indexes stored corpus "
        "objects, which nothing would point at afterwards.",
    )
    _refuse_if_any(
        "SELECT 1 FROM corpus_uploads WHERE status IN ('open', 'verifying', 'verified') LIMIT 1",
        "Cannot downgrade 0064_reference_admin: corpus_uploads has uploads in progress. Let them "
        "finish, reject or expire first.",
    )
    for table in reversed(_WATCHED_TABLES):
        op.execute(f"DROP TRIGGER trg_{table}_reference_version ON {table}")
    op.execute("DROP FUNCTION reference_version_bump()")
    op.drop_table("reference_version")
    for table in reversed(_OWNED_TABLES):
        op.drop_constraint(
            op.f(f"fk_{table}_admin_changeset_id_reference_changesets"), table, type_="foreignkey"
        )
        op.drop_column(table, "admin_changeset_id")
    op.drop_table("corpus_files")
    op.drop_table("reference_drafts")
    op.drop_table("corpus_uploads")
    op.drop_table("reference_change_rows")
    op.drop_table("reference_changesets")
    op.execute("DROP FUNCTION reference_changesets_append_only()")
    op.execute("RESET lock_timeout")
