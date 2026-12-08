"""ORM model for a teacher-console paper (spec 2026-09-03 §4.2, DS2/DS11/DS13)."""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base
from lemely.db.models.enums import TimestampMixin, UploadStatus


class TeacherPaper(TimestampMixin, Base):
    """One scan uploaded through the grading console, and its run state.

    Replaces the in-process ``_PaperStore``. Every field the grading worker
    used to mutate on an in-memory entry is a column, so any instance can
    answer the polled routes from the row and a restart loses nothing.
    ``graded`` versus ``review`` is *derived* from ``report_json`` at read time
    — ``status`` records only the run's lifecycle.
    """

    __tablename__ = "teacher_papers"
    __table_args__ = (
        sa.Index("ix_teacher_papers_uploaded_by_created_at", "uploaded_by", "created_at"),
        sa.CheckConstraint(
            "(result_class_id IS NULL) = (result_exam_key IS NULL)",
            name="result_class_pair",
        ),
        sa.Index("ix_teacher_papers_batch_id", "batch_id"),
        sa.CheckConstraint(
            "link_state IN ('auto','confirmed','declined','weak','no_match','no_name',"
            "'no_roster','read_failed')",
            name="link_state",
        ),
        sa.Index(
            "uq_teacher_papers_batch_student",
            "batch_id",
            "student_id",
            unique=True,
            postgresql_where=sa.text(
                "batch_id IS NOT NULL AND student_id IS NOT NULL AND deleted_at IS NULL"
            ),
        ),
        sa.Index(
            "ux_teacher_papers_uploader_idempotency",
            "uploaded_by",
            "idempotency_key",
            unique=True,
            postgresql_where=sa.text("idempotency_key IS NOT NULL AND deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    storage_path: Mapped[str] = mapped_column(sa.String, nullable=False)
    scheme_storage_path: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    original_filename: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    content_type: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    byte_size: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    status: Mapped[UploadStatus] = mapped_column(
        # Same Postgres type ``uploads.status`` already uses; SQLAlchemy dedups
        # enum types by name at ``create_all``, and the migration below passes
        # ``create_type=False`` so Alembic never tries to re-create it.
        sa.Enum(UploadStatus, name="uploadstatus"),
        nullable=False,
        server_default=sa.text("'pending'::uploadstatus"),
    )
    stage: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    progress_index: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    progress_total: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # type: ignore[type-arg]
    mark_scheme_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # type: ignore[type-arg]
    report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # type: ignore[type-arg]
    error: Mapped[str | None] = mapped_column(sa.String, nullable=True)
    run_started_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    page_crops: Mapped[list | None] = mapped_column(JSONB, nullable=True)  # type: ignore[type-arg]
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(128), nullable=True)
    """The client's per-upload ``Idempotency-Key``, unique per uploader among live papers.

    A retry of the same upload finds this row instead of making a second paper.
    """
    result_class_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("classes.id", ondelete="SET NULL"), nullable=True
    )
    result_exam_key: Mapped[str | None] = mapped_column(sa.String(120), nullable=True)
    result_attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("attempts.id", ondelete="SET NULL"), nullable=True
    )
    """Where this upload's marks can be read once marked (decision 9), all NULL until known.

    A class set links to ``(result_class_id, result_exam_key)``, the class-exam results page. A
    single-student upload links to ``(student_id, result_attempt_id)``, that student's paper.
    The two shapes exclude each other (the repo clears one when it sets the other).
    """

    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("teacher_upload_batches.id", ondelete="CASCADE"),
        nullable=True,
    )
    link_state: Mapped[str | None] = mapped_column(sa.String(16), nullable=True)
    link_candidates: Mapped[list[object] | None] = mapped_column(JSONB, nullable=True)
    """Cover linking (redesign L6). ``batch_id`` NULL is a row from before the feature: never
    linked, never released. ``link_state`` NULL means not read yet. ``link_candidates`` holds
    student ids and scores only; the scanned name is never stored."""

    retired_attempt_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    """The student copy a delete retired and a restore could not reinstate yet (PR #385).

    Set only when a restore falls back to bringing the paper back without its copy, and only for
    an attempt the paper's own delete retired for the paper's own student. The next sync
    reinstates exactly that attempt while the student and the stored report are unchanged; a
    changed student, a finished run or an unlink leaves it retired and clears this. **No foreign
    key**, as ``quiz_submissions.marking_retry_audit_id``: attempts are hot and unindexed on
    this column, and a dangling id is read as "no copy to reinstate".
    """

    retired_report_digest: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    """Digest of the stored report when the retired reference was kept."""

    cover_read_started_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    """When a failed cover read was re-opened for a retry (PR #385); NULL when none is pending.

    Meaningful only while ``link_state`` is NULL: the read that concludes (a match, an unread
    cover, a failure) clears it. While set and inside the stale window the paper reads
    ``reading`` whatever its grading status; past the window the worker is presumed lost, the
    paper reads ``read_failed`` and the teacher may retry again. It is its own column because
    ``updated_at`` must not move for a cover write (it is the grading run's liveness clock).
    """

    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    """When a teacher deleted this row; NULL means live (design 2026-09-22 §3, R I4).

    Added alongside :attr:`~lemely.db.models.attempts.Attempt.deleted_at` and
    :attr:`~lemely.db.models.attempts.Upload.deleted_at` so a later task never
    has to edit an already-applied migration. Nothing reads or writes this
    column yet — the teacher-console deletion backend does that.
    """


__all__ = ["TeacherPaper"]
