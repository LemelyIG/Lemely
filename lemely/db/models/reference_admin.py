"""ORM models for the reference-data admin console (migration ``0064_reference_admin``).

Drafts (``reference_drafts``) are staged edits; publishing a set of them writes one
``reference_changesets`` row and its ``reference_change_rows``, the before/after snapshot that a
rollback replays. ``corpus_files`` is the catalogue of stored source files, ``corpus_uploads`` the
uploads in progress.

``reference_version`` is one counter every cache of reference data compares itself with
(:mod:`lemely.io.reference_version`). A *deferred* constraint trigger on each table in
:data:`WATCHED_TABLES` bumps it, so any writer counts (an admin publish, an ingest script, a
teacher's mark-scheme upload) and the row is locked only while the transaction commits. The bump
runs once per transaction: the guard setting is transaction-local and undone with a savepoint.

The migration installs the triggers and the version row on real databases; the ``after_create``
listeners below install the same SQL on ``create_all`` databases (the test harness). The parity
test compares the two catalogues.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.admin_audit import APPEND_ONLY_FUNCTION_SQL

#: Tables whose committed changes bump ``reference_version``.
WATCHED_TABLES: Final[tuple[str, ...]] = (
    "component_thresholds",
    "option_thresholds",
    "exam_dates",
    "mark_schemes",
    "subjects",
    "syllabus_papers",
    "subject_topics",
    "corpus_files",
)

BUMP_FUNCTION_SQL: Final = """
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

BUMP_TRIGGER_SQL: Final = """
CREATE CONSTRAINT TRIGGER trg_{table}_reference_version
AFTER INSERT OR UPDATE OR DELETE ON {table}
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION reference_version_bump()
"""

CHANGESETS_FUNCTION_SQL: Final = """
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

CHANGESETS_TRIGGER_SQL: Final = """
CREATE TRIGGER trg_reference_changesets_append_only
BEFORE UPDATE OR DELETE ON reference_changesets
FOR EACH ROW EXECUTE FUNCTION reference_changesets_append_only()
"""

CHANGE_ROWS_TRIGGER_SQL: Final = """
CREATE TRIGGER trg_reference_change_rows_append_only
BEFORE UPDATE OR DELETE ON reference_change_rows
FOR EACH ROW EXECUTE FUNCTION admin_audit_log_append_only()
"""


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _admin_fk() -> Mapped[uuid.UUID | None]:
    """The acting admin; purging the account keeps the record and clears the name."""
    return mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


class ReferenceChangeset(Base):
    """One publish, rollback or release (migration ``0068_reference_release`` adds releases).

    Append-only, except clearing ``created_by`` (a deleted admin).
    """

    __tablename__ = "reference_changesets"
    __table_args__ = (
        sa.CheckConstraint("kind IN ('publish', 'rollback', 'release')", name="kind_known"),
        sa.CheckConstraint(
            "(kind = 'rollback') = (reverts_id IS NOT NULL)", name="rollback_names_target"
        ),
        sa.CheckConstraint("request_sha256 ~ '^[0-9a-f]{64}$'", name="request_sha256_hex"),
        sa.CheckConstraint(
            "(kind = 'release') = (release_no IS NOT NULL)", name="release_has_number"
        ),
        sa.CheckConstraint("release_no > 0", name="release_no_positive"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    #: The order of changesets: "newest" is the highest. Assigned when the row is inserted, so the
    #: writer must already hold the exclusive reference advisory lock. ``created_at`` is the
    #: transaction's start, before any wait for that lock, and must not be used for order. A
    #: rolled-back publish leaves a gap.
    position: Mapped[int] = mapped_column(
        sa.BigInteger, sa.Identity(always=True), nullable=False, unique=True
    )
    kind: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    datasets: Mapped[list[str]] = mapped_column(ARRAY(sa.Text), nullable=False)
    summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(sa.Text, nullable=False)
    #: The client's idempotency key and the hash of the request it was first used with.
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, unique=True)
    request_sha256: Mapped[str] = mapped_column(sa.Text, nullable=False)
    created_by: Mapped[uuid.UUID | None] = _admin_fk()
    #: Unique: a changeset is reverted at most once (restoring reverts the rollback).
    reverts_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("reference_changesets.id"), nullable=True, unique=True
    )
    created_at: Mapped[datetime] = _created_at()
    #: ``R-NNNN`` of a release: ``max + 1`` under the exclusive reference lock, so gapless (R11).
    release_no: Mapped[int | None] = mapped_column(sa.Integer, nullable=True, unique=True)
    #: Where a release came from: manifest hash, bundle id, staging reference version, preview.
    source: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    #: The blocked rows a rollback left alone (R13).
    kept: Mapped[list[object] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)


class ReferenceChangeRow(Base):
    """One key a changeset touched. Append-only: this is the rollback snapshot."""

    __tablename__ = "reference_change_rows"
    __table_args__ = (
        sa.UniqueConstraint(
            "changeset_id", "dataset", "key_id", name="uq_reference_change_rows_key"
        ),
        sa.Index("ix_reference_change_rows_key", "dataset", "key_id"),
    )

    changeset_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("reference_changesets.id"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=False)
    dataset: Mapped[str] = mapped_column(sa.Text, nullable=False)
    key_id: Mapped[str] = mapped_column(sa.Text, nullable=False)
    natural_key: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    #: ``{"row": ..., "owner": ...}``; SQL NULL means the row did not exist (before) or was
    #: deleted (after).
    before: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    after: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)


class ReferenceDraft(Base):
    """A staged edit to one key."""

    __tablename__ = "reference_drafts"
    __table_args__ = (
        sa.CheckConstraint("op IN ('upsert', 'delete')", name="op_known"),
        sa.CheckConstraint("status IN ('pending', 'published', 'discarded')", name="status_known"),
        sa.CheckConstraint("op = 'delete' OR payload IS NOT NULL", name="upsert_has_payload"),
        sa.CheckConstraint("revision >= 1", name="revision_min"),
        # Migration 0071: only an automation's draft names the run that wrote it.
        sa.CheckConstraint(
            "origin LIKE 'automation:%' OR automation_run_id IS NULL", name="run_is_automation"
        ),
        # Migration 0071: only an automation's draft keeps what it staged (NULL on one left
        # over from a downgrade and re-upgrade: it rejects nothing).
        sa.CheckConstraint(
            "origin LIKE 'automation:%' OR staged_payload IS NULL", name="staged_is_automation"
        ),
        sa.CheckConstraint("jsonb_typeof(staged_payload) = 'object'", name="staged_payload_object"),
        sa.Index("ix_reference_drafts_automation_run", "automation_run_id", "dataset", "key_id"),
        # Migration 0071: staging joins each candidate to its published drafts.
        sa.Index(
            "ix_reference_drafts_changeset",
            "changeset_id",
            postgresql_where=sa.text("changeset_id IS NOT NULL"),
        ),
        sa.Index(
            "uq_reference_drafts_pending_key",
            "dataset",
            "key_id",
            unique=True,
            postgresql_where=sa.text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    dataset: Mapped[str] = mapped_column(sa.Text, nullable=False)
    key_id: Mapped[str] = mapped_column(sa.Text, nullable=False)
    natural_key: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    op: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    payload: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    #: Hash of the live row the edit started from; NULL when it did not exist.
    base_sha256: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    origin: Mapped[str] = mapped_column(sa.Text, nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(16), server_default=sa.text("'pending'"), nullable=False
    )
    #: Bumped on every edit of the draft (optimistic concurrency).
    revision: Mapped[int] = mapped_column(sa.Integer, server_default=sa.text("1"), nullable=False)
    #: Groups the drafts of one import.
    import_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    upload_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("corpus_uploads.id"), nullable=True
    )
    changeset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("reference_changesets.id"), nullable=True
    )
    #: NULL for an automation's draft (A9): the run and ``automation_run_id`` are the record.
    created_by: Mapped[uuid.UUID | None] = _admin_fk()
    created_at: Mapped[datetime] = _created_at()
    #: The automation run that wrote the draft (migration 0071); cleared when the run is deleted.
    automation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("automation_runs.id", ondelete="SET NULL"),
        nullable=True,
    )
    #: An automation's draft: the payload it staged. Edits never change it, so a later run
    #: can tell, field by field, a staged value a person edited away and published (0071).
    staged_payload: Mapped[dict[str, object] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )


class CorpusFile(Base):
    """One stored source file, named by its content hash."""

    __tablename__ = "corpus_files"
    __table_args__ = (
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        sa.CheckConstraint(
            "kind IN ('question_paper', 'mark_scheme', 'insert', 'source_pdf', 'other')",
            name="kind_known",
        ),
        sa.CheckConstraint("bytes > 0", name="bytes_positive"),
        sa.Index("ix_corpus_files_kind_paper", "kind", "paper_id"),
    )

    sha256: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    kind: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    paper_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("papers.id"), nullable=True
    )
    source_url: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    filename: Mapped[str] = mapped_column(sa.Text, nullable=False)
    content_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    bytes: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    pages: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    uploaded_by: Mapped[uuid.UUID | None] = _admin_fk()
    origin: Mapped[str] = mapped_column(sa.Text, nullable=False)
    #: The changeset that last wrote the row, or NULL when no admin has.
    admin_changeset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("reference_changesets.id"), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()


class CorpusUpload(Base):
    """An upload in progress: the object is not trusted until ``status`` is ``verified``."""

    __tablename__ = "corpus_uploads"
    __table_args__ = (
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        sa.CheckConstraint("bytes > 0", name="bytes_positive"),
        sa.CheckConstraint(
            "status IN ('open', 'verifying', 'verified', 'rejected', 'expired')",
            name="status_known",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    sha256: Mapped[str] = mapped_column(sa.Text, nullable=False)
    bytes: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    filename: Mapped[str] = mapped_column(sa.Text, nullable=False)
    content_type: Mapped[str] = mapped_column(sa.Text, nullable=False)
    object_path: Mapped[str] = mapped_column(sa.Text, nullable=False, unique=True)
    #: The storage generation that was verified.
    generation: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(
        sa.String(16), server_default=sa.text("'open'"), nullable=False
    )
    facts: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    created_by: Mapped[uuid.UUID | None] = _admin_fk()
    created_at: Mapped[datetime] = _created_at()


class ReferenceVersion(Base):
    """The single reference-data counter."""

    __tablename__ = "reference_version"
    __table_args__ = (sa.CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(sa.SmallInteger, primary_key=True, autoincrement=False)
    version: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)


def _install_bump_trigger(target: sa.Table, connection: sa.Connection, **_kw: object) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(BUMP_FUNCTION_SQL))
        connection.execute(sa.text(BUMP_TRIGGER_SQL.format(table=target.name)))


def _install_change_rows_trigger(
    target: sa.Table, connection: sa.Connection, **_kw: object
) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(APPEND_ONLY_FUNCTION_SQL))
        connection.execute(sa.text(CHANGE_ROWS_TRIGGER_SQL))


def _install_changesets_trigger(target: sa.Table, connection: sa.Connection, **_kw: object) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(sa.text(CHANGESETS_FUNCTION_SQL))
        connection.execute(sa.text(CHANGESETS_TRIGGER_SQL))


def _seed_version(target: sa.Table, connection: sa.Connection, **_kw: object) -> None:
    connection.execute(target.insert().values(id=1, version=1))


def _register_listeners() -> None:
    # The watched tables' models must exist before their listeners can attach to them.
    from lemely.db.models import academic, catalogue, thresholds  # noqa: F401

    for name in WATCHED_TABLES:
        event.listen(Base.metadata.tables[name], "after_create", _install_bump_trigger)
    event.listen(
        Base.metadata.tables["reference_changesets"], "after_create", _install_changesets_trigger
    )
    event.listen(
        Base.metadata.tables["reference_change_rows"],
        "after_create",
        _install_change_rows_trigger,
    )
    event.listen(Base.metadata.tables["reference_version"], "after_create", _seed_version)


_register_listeners()

__all__ = [
    "WATCHED_TABLES",
    "CorpusFile",
    "CorpusUpload",
    "ReferenceChangeRow",
    "ReferenceChangeset",
    "ReferenceDraft",
    "ReferenceVersion",
]
