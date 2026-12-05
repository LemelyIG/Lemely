"""Releases: copy reference data from staging to production.

Revision ID: 0068_reference_release
Revises: 0067_quiz_retry_claim
Create Date: 2026-12-03 00:00:00.000000

Additive only:

* ``reference_changesets``: ``kind`` may also be ``release``; ``release_no`` (``R-NNNN``, unique,
  set exactly on releases), ``source`` (where a release came from) and ``kept`` (the blocked rows a
  rollback left alone). Nullable columns, no rewrite. The append-only trigger is unchanged: it
  compares whole rows, so it covers the new columns.
* ``release_transfers``: one bundle, ``outgoing`` (frozen in staging) or ``incoming`` (received in
  production); committed exactly when it names its changeset.
* ``release_chunks`` (at most 4 MiB each) and ``release_files``: deleted with their transfer.

Every user foreign key is ``SET NULL``, so purging an admin keeps the history. The foreign keys to
``reference_changesets`` and ``corpus_uploads`` are NO ACTION.

**Lock behaviour:** the ``ALTER TABLE`` on ``reference_changesets`` takes an ACCESS EXCLUSIVE lock
until the migration commits; only the console writes that table. ``lock_timeout`` makes a blocked
statement fail fast; both directions reset it, because ``env.py`` shares the transaction with the
next migration.

``downgrade`` refuses while any changeset has a release number, a source or kept rows: they are the
record of what a release changed in production and the only way to roll it back. A rollback of a
release keeps its release, so this also covers rollbacks. Transfers that never became a release
are temporary (a day at most) and are dropped.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0068_reference_release"
down_revision: str | Sequence[str] | None = "0067_quiz_retry_claim"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHUNK_MAX_BYTES = 4_194_304


def _kind_check(kinds: str) -> None:
    op.create_check_constraint(
        op.f("ck_reference_changesets_kind_known"), "reference_changesets", f"kind IN ({kinds})"
    )


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("SET lock_timeout = '5s'")

    op.drop_constraint(
        op.f("ck_reference_changesets_kind_known"), "reference_changesets", type_="check"
    )
    _kind_check("'publish', 'rollback', 'release'")
    op.add_column("reference_changesets", sa.Column("release_no", sa.Integer(), nullable=True))
    op.add_column(
        "reference_changesets",
        sa.Column("source", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "reference_changesets",
        sa.Column("kept", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_unique_constraint(
        op.f("uq_reference_changesets_release_no"), "reference_changesets", ["release_no"]
    )
    op.create_check_constraint(
        op.f("ck_reference_changesets_release_has_number"),
        "reference_changesets",
        "(kind = 'release') = (release_no IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_reference_changesets_release_no_positive"),
        "reference_changesets",
        "release_no > 0",
    )

    op.create_table(
        "release_transfers",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("manifest", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("manifest_sha256", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'open'"), nullable=False),
        sa.Column("changeset_id", sa.UUID(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("files_planned_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "direction IN ('outgoing', 'incoming')",
            name=op.f("ck_release_transfers_direction_known"),
        ),
        sa.CheckConstraint(
            "status IN ('open', 'committed', 'abandoned')",
            name=op.f("ck_release_transfers_status_known"),
        ),
        sa.CheckConstraint(
            "(status = 'committed') = (changeset_id IS NOT NULL)",
            name=op.f("ck_release_transfers_committed_names_changeset"),
        ),
        sa.CheckConstraint(
            "manifest_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_release_transfers_manifest_sha256_hex"),
        ),
        sa.ForeignKeyConstraint(
            ["changeset_id"],
            ["reference_changesets.id"],
            name=op.f("fk_release_transfers_changeset_id_reference_changesets"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_release_transfers_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_release_transfers")),
        sa.UniqueConstraint("changeset_id", name=op.f("uq_release_transfers_changeset_id")),
    )

    op.create_table(
        "release_chunks",
        sa.Column("transfer_id", sa.UUID(), nullable=False),
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("seq", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint(
            f"octet_length(body) <= {_CHUNK_MAX_BYTES}", name=op.f("ck_release_chunks_body_size")
        ),
        sa.CheckConstraint("seq >= 0", name=op.f("ck_release_chunks_seq_min")),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_release_chunks_sha256_hex")),
        sa.ForeignKeyConstraint(
            ["transfer_id"],
            ["release_transfers.id"],
            name=op.f("fk_release_chunks_transfer_id_release_transfers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("transfer_id", "dataset", "seq", name=op.f("pk_release_chunks")),
    )

    op.create_table(
        "release_files",
        sa.Column("transfer_id", sa.UUID(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("upload_id", sa.UUID(), nullable=True),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'needed'"), nullable=False
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("bytes", sa.BigInteger(), nullable=True),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("filename", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('needed', 'staged', 'promoted')",
            name=op.f("ck_release_files_status_known"),
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_release_files_sha256_hex")),
        sa.ForeignKeyConstraint(
            ["transfer_id"],
            ["release_transfers.id"],
            name=op.f("fk_release_files_transfer_id_release_transfers"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["upload_id"],
            ["corpus_uploads.id"],
            name=op.f("fk_release_files_upload_id_corpus_uploads"),
        ),
        sa.PrimaryKeyConstraint("transfer_id", "sha256", name=op.f("pk_release_files")),
    )

    op.execute("RESET lock_timeout")


def downgrade() -> None:
    """Downgrade schema. Refuses while any changeset records a release (module docstring)."""
    op.execute("SET lock_timeout = '5s'")
    op.execute("LOCK TABLE reference_changesets, release_transfers IN ACCESS EXCLUSIVE MODE")
    probe = (
        "SELECT 1 FROM reference_changesets WHERE release_no IS NOT NULL OR source IS NOT NULL "
        "OR kept IS NOT NULL LIMIT 1"
    )
    if op.get_bind().execute(sa.text(probe)).first() is not None:
        msg = (
            "Cannot downgrade 0068_reference_release: reference_changesets records a release or "
            "rows a rollback kept. They are the record of what a release changed in production "
            "and the only way to roll it back. Downgrading past 0065 is not possible once "
            "anything was released."
        )
        raise RuntimeError(msg)
    op.drop_table("release_files")
    op.drop_table("release_chunks")
    op.drop_table("release_transfers")
    op.drop_constraint(
        op.f("ck_reference_changesets_release_no_positive"), "reference_changesets", type_="check"
    )
    op.drop_constraint(
        op.f("ck_reference_changesets_release_has_number"), "reference_changesets", type_="check"
    )
    op.drop_constraint(
        op.f("uq_reference_changesets_release_no"), "reference_changesets", type_="unique"
    )
    op.drop_column("reference_changesets", "kept")
    op.drop_column("reference_changesets", "source")
    op.drop_column("reference_changesets", "release_no")
    op.drop_constraint(
        op.f("ck_reference_changesets_kind_known"), "reference_changesets", type_="check"
    )
    _kind_check("'publish', 'rollback'")
    op.execute("RESET lock_timeout")
