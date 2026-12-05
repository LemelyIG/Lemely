"""ORM models for releases: reference data copied from staging to production (migration 0065).

A *transfer* is one bundle on its way. In staging it is ``outgoing``: the frozen export, read back
in chunks by the admin who made it. In production it is ``incoming``: the chunks as they arrive,
the corpus files the release needs, and, once committed, the changeset it became. Chunks and file
rows are deleted with their transfer; a committed transfer is kept (without chunks) so a late
retry of its commit finds the release.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.reference_admin.limits import CHUNK_MAX_BYTES


class ReleaseTransfer(Base):
    """One bundle: frozen in staging (``outgoing``) or being received in production."""

    __tablename__ = "release_transfers"
    __table_args__ = (
        sa.CheckConstraint("direction IN ('outgoing', 'incoming')", name="direction_known"),
        sa.CheckConstraint("status IN ('open', 'committed', 'abandoned')", name="status_known"),
        sa.CheckConstraint(
            "(status = 'committed') = (changeset_id IS NOT NULL)", name="committed_names_changeset"
        ),
        sa.CheckConstraint("manifest_sha256 ~ '^[0-9a-f]{64}$'", name="manifest_sha256_hex"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    direction: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    manifest: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(sa.Text, nullable=False)
    status: Mapped[str] = mapped_column(
        sa.String(16), server_default=sa.text("'open'"), nullable=False
    )
    changeset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("reference_changesets.id"), nullable=True, unique=True
    )
    #: Purging the admin keeps the transfer; nobody can read an outgoing bundle afterwards.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    #: When the incoming transfer's ``release_files`` were planned: once, even when none.
    files_planned_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )


class ReleaseChunk(Base):
    """One chunk of a dataset: canonical JSON ``{"dataset", "seq", "rows"}``, at most 4 MiB."""

    __tablename__ = "release_chunks"
    __table_args__ = (
        sa.CheckConstraint(f"octet_length(body) <= {CHUNK_MAX_BYTES}", name="body_size"),
        sa.CheckConstraint("seq >= 0", name="seq_min"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
    )

    transfer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("release_transfers.id", ondelete="CASCADE"),
        primary_key=True,
    )
    dataset: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    seq: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=False)
    sha256: Mapped[str] = mapped_column(sa.Text, nullable=False)
    body: Mapped[bytes] = mapped_column(sa.LargeBinary, nullable=False)


class ReleaseFile(Base):
    """A corpus file an incoming release needs, and the upload that holds it in production."""

    __tablename__ = "release_files"
    __table_args__ = (
        sa.CheckConstraint("status IN ('needed', 'staged', 'promoted')", name="status_known"),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
    )

    transfer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("release_transfers.id", ondelete="CASCADE"),
        primary_key=True,
    )
    sha256: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    upload_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("corpus_uploads.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        sa.String(16), server_default=sa.text("'needed'"), nullable=False
    )
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # The bundle row's facts, copied once when the transfer's files are planned, so staging a
    # file does not parse the whole bundle again.
    bytes: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    content_type: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    pages: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    filename: Mapped[str | None] = mapped_column(sa.Text, nullable=True)


__all__ = ["ReleaseChunk", "ReleaseFile", "ReleaseTransfer"]
