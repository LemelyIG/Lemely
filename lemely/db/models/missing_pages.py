"""Storage for the missing-pages feature (design v17 §6.1, migration 0065).

Five tables, none of which any other code reads or writes yet: ``feature_switches``,
``upload_scheme_versions``, ``marking_generations``, ``result_publications`` and
``publish_receipts``. The database
carries the invariants (one record per row, scoped composite keys that carry ``lane``, one live
claim, no output without a lease, no content on a row that ended without a result); the
repository will carry the write-once and owner-match rules. The constraint text here is the
text migration ``0065_missing_pages_storage`` creates; a test pins the names.

``Base.metadata`` has a naming convention, so every check is named by its short name below
(``ck_<table>_<name>``) and the two composite uniqueness keys and two composite foreign keys,
whose conventional names would collide, are named in full.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from lemely.db.base import Base

READABLE_STATES = "('draft','current','replaced')"
CLEARED_STATES = "('held','failed','superseded','withdrawn')"

SUPPLIED_MARKS_COMMENT = (
    "The whole paper's mark total (N5), not the share the supplied pages carry; "
    "awarded_marks is out of this total."
)


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


class FeatureSwitch(Base):
    """One row per switch. ``epoch`` goes up on every off; a drain clears the pending marker."""

    __tablename__ = "feature_switches"
    __table_args__ = (
        sa.CheckConstraint("name IN ('missing_pages','missing_pages_mcq')", name="name_known"),
        sa.CheckConstraint("epoch >= 0", name="epoch_not_negative"),
        sa.CheckConstraint(
            "NOT (enabled AND pending_drain_epoch IS NOT NULL)", name="drain_only_when_off"
        ),
        sa.Index(
            "ix_feature_switches_changed_by",
            "changed_by",
            postgresql_where=sa.text("changed_by IS NOT NULL"),
        ),
    )

    name: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.text("false")
    )
    epoch: Mapped[int] = mapped_column(sa.BigInteger, nullable=False, server_default=sa.text("0"))
    pending_drain_epoch: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    changed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    changed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    reason: Mapped[str | None] = mapped_column(sa.Text, nullable=True)


class UploadSchemeVersion(Base):
    """An immutable, upload-scoped copy of the mark scheme a generation was marked against.

    There is no owner column: ownership is through ``uploads.user_id``, which the repository
    checks on every access. One live (unretired) version per upload.

    ``unused_since`` is the retention clock (migration 0068): when the version stopped being
    referenced by any live, draft, current or replaced generation or publication. ``NULL`` means
    the clock is not running (in use, or never marked). Thirty days after it, the erase job empties
    ``scheme`` and sets ``retired_at`` (:mod:`lemely.db.scheme_retention`).
    """

    __tablename__ = "upload_scheme_versions"
    __table_args__ = (
        sa.CheckConstraint("version >= 1", name="version_positive"),
        sa.CheckConstraint(
            "source_kind IN ('sibling_upload','corpus','model_parse','official_attempt')",
            name="source_kind_known",
        ),
        sa.CheckConstraint("retired_at IS NOT NULL OR scheme IS NOT NULL", name="live_has_scheme"),
        sa.UniqueConstraint("upload_id", "version"),
        sa.UniqueConstraint("id", "upload_id"),
        sa.Index(
            "uq_upload_scheme_live",
            "upload_id",
            unique=True,
            postgresql_where=sa.text("retired_at IS NULL"),
        ),
        # The erase job's work list: copies whose thirty-day clock is running and not yet erased.
        sa.Index(
            "ix_upload_scheme_versions_unused_since",
            "unused_since",
            postgresql_where=sa.text("unused_since IS NOT NULL AND scheme IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    upload_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("uploads.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    source_kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    source_revision: Mapped[str] = mapped_column(sa.Text, nullable=False)
    input_identity: Mapped[str] = mapped_column(sa.Text, nullable=False)
    scheme_sha256: Mapped[str] = mapped_column(sa.Text, nullable=False)
    scheme: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    retired_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    unused_since: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class MarkingGeneration(Base):
    """One marking attempt on one record (a teacher paper or a student upload).

    ``lane`` separates the official result from a side run; ``scope`` says what the result
    covers. Official rows carry no feature epochs or lease. A row that ended without a result
    (held, failed, superseded, withdrawn) holds no content.
    """

    __tablename__ = "marking_generations"
    __table_args__ = (
        # Enumerations.
        sa.CheckConstraint("lane IN ('main','side')", name="lane_known"),
        sa.CheckConstraint(
            "scope IN ('complete','partial','unverified_completeness')", name="scope_known"
        ),
        sa.CheckConstraint(
            "state IN ('claimed','draft','current','replaced','held','failed','superseded',"
            "'withdrawn')",
            name="state_known",
        ),
        sa.CheckConstraint("origin IN ('run','imported')", name="origin_known"),
        sa.CheckConstraint("generation >= 1", name="generation_positive"),
        sa.CheckConstraint("format IN ('theory','mcq')", name="format_known"),
        sa.CheckConstraint(
            "completeness_basis IN ('unknown','known_missing','known_missing_zero')",
            name="basis_known",
        ),
        sa.CheckConstraint(
            "evidence_version ~ '^[A-Za-z0-9._+-]{1,64}$'", name="evidence_version_shape"
        ),
        sa.CheckConstraint("hold_reason ~ '^[a-z_]{1,40}$'", name="hold_reason_code"),
        # v5 shape.
        sa.CheckConstraint("(teacher_paper_id IS NULL) <> (upload_id IS NULL)", name="one_record"),
        sa.CheckConstraint("upload_id IS NULL OR scope <> 'complete'", name="student_partial_only"),
        sa.CheckConstraint("upload_id IS NULL OR run_attempt IS NOT NULL", name="student_fence"),
        sa.CheckConstraint(
            "teacher_paper_id IS NULL OR origin = 'imported' OR run_stamp IS NOT NULL",
            name="teacher_fence",
        ),
        sa.CheckConstraint("scope = 'complete' OR consent_at IS NOT NULL", name="consent"),
        sa.CheckConstraint("lane = 'main' OR scope <> 'complete'", name="side_is_partial"),
        sa.CheckConstraint(
            "lane = 'main' OR state NOT IN ('current','replaced')", name="side_never_current"
        ),
        sa.CheckConstraint(
            "origin = 'run' OR (scope = 'complete' AND NOT pins_verified)", name="import_shape"
        ),
        sa.CheckConstraint(
            f"state NOT IN {READABLE_STATES} OR (report IS NOT NULL AND report_sha256 IS NOT NULL "
            "AND input_revision IS NOT NULL AND resolved_inputs IS NOT NULL "
            "AND scope_snapshot IS NOT NULL)",
            name="readable_has_inputs",
        ),
        sa.CheckConstraint(
            f"scope = 'complete' OR state NOT IN {READABLE_STATES} OR "
            "(awarded_marks IS NOT NULL AND supplied_marks > 0 "
            "AND awarded_marks BETWEEN 0 AND supplied_marks)",
            name="denominator",
        ),
        sa.CheckConstraint(f"state IN {READABLE_STATES} OR report IS NULL", name="retention"),
        # v17 additions.
        sa.CheckConstraint(
            "scope = 'complete' OR (main_epoch IS NOT NULL AND mcq_epoch IS NOT NULL)",
            name="epochs_at_claim",
        ),
        sa.CheckConstraint(
            "scope = 'complete' OR lease_expires_at IS NOT NULL", name="feature_claim_expires"
        ),
        sa.CheckConstraint(
            "(lease_token IS NULL) = (lease_acquired_at IS NULL)", name="acquired_pair"
        ),
        sa.CheckConstraint(
            f"scope = 'complete' OR state NOT IN {READABLE_STATES} OR lease_token IS NOT NULL",
            name="output_needs_lease",
        ),
        sa.CheckConstraint(
            "scheme_version_id IS NULL OR upload_id IS NOT NULL", name="scheme_needs_upload"
        ),
        sa.CheckConstraint(
            f"upload_id IS NULL OR state NOT IN {READABLE_STATES} OR scheme_version_id IS NOT NULL",
            name="upload_output_needs_scheme",
        ),
        sa.CheckConstraint(
            f"scope = 'complete' OR state NOT IN {READABLE_STATES} OR format IS NOT NULL",
            name="readable_has_format",
        ),
        sa.CheckConstraint(
            f"state NOT IN {READABLE_STATES} OR CASE scope "
            "WHEN 'complete' THEN completeness_basis IS NULL "
            "WHEN 'partial' THEN completeness_basis IS NOT DISTINCT FROM 'known_missing' "
            "ELSE completeness_basis IS NOT NULL "
            "AND completeness_basis IN ('unknown','known_missing_zero') END",
            name="basis_shape",
        ),
        sa.CheckConstraint(
            "completeness_basis IS NULL OR completeness_basis = 'unknown' "
            "OR evidence_version IS NOT NULL",
            name="basis_evidence",
        ),
        sa.CheckConstraint(
            f"state NOT IN {CLEARED_STATES} OR (report IS NULL AND report_sha256 IS NULL "
            "AND resolved_inputs IS NULL AND scope_snapshot IS NULL AND mark_scheme IS NULL "
            "AND metadata IS NULL AND page_crops IS NULL AND progress IS NULL "
            "AND awarded_marks IS NULL AND supplied_marks IS NULL "
            "AND flagged_leaf_ids = '[]'::jsonb AND review_row_ids = '[]'::jsonb)",
            name="cleared",
        ),
        # The composite keys a publication references. Both lead with ``id`` and carry
        # ``lane`` and ``scope``, so a publication can neither name a side row nor the other
        # record; the conventional names would collide, so they are spelled out.
        sa.UniqueConstraint(
            "id", "lane", "scope", "teacher_paper_id", name="uq_generation_key_paper"
        ),
        sa.UniqueConstraint("id", "lane", "scope", "upload_id", name="uq_generation_key_upload"),
        sa.ForeignKeyConstraint(
            ["scheme_version_id", "upload_id"],
            ["upload_scheme_versions.id", "upload_scheme_versions.upload_id"],
            ondelete="CASCADE",
        ),
        sa.Index(
            "uq_generation_paper",
            "teacher_paper_id",
            "generation",
            unique=True,
            postgresql_where=sa.text("teacher_paper_id IS NOT NULL"),
        ),
        sa.Index(
            "uq_generation_upload",
            "upload_id",
            "generation",
            unique=True,
            postgresql_where=sa.text("upload_id IS NOT NULL"),
        ),
        sa.Index(
            "uq_generation_claim_paper",
            "teacher_paper_id",
            unique=True,
            postgresql_where=sa.text("state = 'claimed' AND teacher_paper_id IS NOT NULL"),
        ),
        sa.Index(
            "uq_generation_claim_upload",
            "upload_id",
            unique=True,
            postgresql_where=sa.text("state = 'claimed' AND upload_id IS NOT NULL"),
        ),
        # A paper has one current complete and one current non-complete; an upload has one.
        sa.Index(
            "uq_generation_current_paper",
            "teacher_paper_id",
            sa.text("(scope = 'complete')"),
            unique=True,
            postgresql_where=sa.text("state = 'current' AND teacher_paper_id IS NOT NULL"),
        ),
        sa.Index(
            "uq_generation_current_upload",
            "upload_id",
            unique=True,
            postgresql_where=sa.text("state = 'current' AND upload_id IS NOT NULL"),
        ),
        sa.Index(
            "ix_generation_consent_by",
            "consent_by",
            postgresql_where=sa.text("consent_by IS NOT NULL"),
        ),
        sa.Index(
            "ix_generation_scheme",
            "scheme_version_id",
            postgresql_where=sa.text("scheme_version_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    teacher_paper_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("teacher_papers.id", ondelete="CASCADE"), nullable=True
    )
    upload_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("uploads.id", ondelete="CASCADE"), nullable=True
    )
    generation: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    lane: Mapped[str] = mapped_column(sa.Text, nullable=False)
    scope: Mapped[str] = mapped_column(sa.Text, nullable=False)
    state: Mapped[str] = mapped_column(sa.Text, nullable=False)
    origin: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="run")
    pins_verified: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.text("true")
    )
    run_stamp: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    run_attempt: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    claim_identity: Mapped[str] = mapped_column(sa.Text, nullable=False)
    resolved_inputs: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    input_revision: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    scope_snapshot: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    progress: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    consent_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    consent_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    mark_scheme: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    # ``metadata`` is reserved on a declarative class, so the attribute carries a trailing
    # underscore and the column keeps its name.
    metadata_: Mapped[dict[str, object] | None] = mapped_column("metadata", JSONB, nullable=True)
    page_crops: Mapped[list[object] | None] = mapped_column(JSONB, nullable=True)
    report: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    report_sha256: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    flagged_leaf_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
    )
    review_row_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
    )
    awarded_marks: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    supplied_marks: Mapped[int | None] = mapped_column(
        sa.Integer, nullable=True, comment=SUPPLIED_MARKS_COMMENT
    )
    hold_reason: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    format: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    completeness_basis: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    evidence_version: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    lease_acquired_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    main_epoch: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    mcq_epoch: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    scheme_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class ResultPublication(Base):
    """A generation made visible to someone. Only ever the main lane.

    The two composite foreign keys are ``MATCH SIMPLE``: exactly one record column is set, so
    exactly one of them is enforced, and it carries ``lane`` and ``scope``.
    """

    __tablename__ = "result_publications"
    __table_args__ = (
        sa.CheckConstraint("lane = 'main'", name="lane_main"),
        sa.CheckConstraint("kind IN ('official','partial')", name="kind_known"),
        sa.CheckConstraint(
            "authority IN ('teacher_publish','batch_release','teacher_link','owner_consent',"
            "'automatic')",
            name="authority_known",
        ),
        sa.CheckConstraint(
            "retire_reason IN ('replaced','relink','unlink','demotion','delete','class_link',"
            "'superseded','official_result','outside','shutdown')",
            name="retire_reason_known",
        ),
        sa.CheckConstraint("(teacher_paper_id IS NULL) <> (upload_id IS NULL)", name="one_record"),
        sa.CheckConstraint("(kind = 'official') = (scope = 'complete')", name="kind_scope"),
        sa.CheckConstraint("kind = 'official' OR attempt_id IS NULL", name="partial_no_attempt"),
        sa.CheckConstraint("kind = 'partial' OR upload_id IS NULL", name="official_teacher_only"),
        sa.CheckConstraint(
            "authority <> 'automatic' OR (approved_by IS NULL AND kind = 'official')",
            name="automatic_shape",
        ),
        sa.CheckConstraint("(retired_at IS NULL) = (retire_reason IS NULL)", name="retired_pair"),
        sa.CheckConstraint(
            "retired_lease IS NULL OR retire_reason IS NOT DISTINCT FROM 'delete'",
            name="retired_lease_only_on_delete",
        ),
        sa.ForeignKeyConstraint(
            ["generation_id", "lane", "scope", "teacher_paper_id"],
            [
                "marking_generations.id",
                "marking_generations.lane",
                "marking_generations.scope",
                "marking_generations.teacher_paper_id",
            ],
            name="fk_result_publications_generation_paper",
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
            name="fk_result_publications_generation_upload",
            ondelete="CASCADE",
        ),
        sa.Index(
            "uq_publication_live_paper",
            "teacher_paper_id",
            "kind",
            unique=True,
            postgresql_where=sa.text("retired_at IS NULL AND teacher_paper_id IS NOT NULL"),
        ),
        sa.Index(
            "uq_publication_live_upload",
            "upload_id",
            "kind",
            unique=True,
            postgresql_where=sa.text("retired_at IS NULL AND upload_id IS NOT NULL"),
        ),
        sa.Index(
            "uq_publication_key",
            "approved_by",
            "idempotency_key",
            unique=True,
            postgresql_where=sa.text("authority <> 'automatic'"),
        ),
        sa.Index(
            "uq_publication_key_auto",
            "idempotency_key",
            unique=True,
            postgresql_where=sa.text("authority = 'automatic'"),
        ),
        sa.Index("ix_publication_student", "student_id"),
        sa.Index("ix_publication_generation", "generation_id"),
        sa.Index(
            "ix_publication_attempt",
            "attempt_id",
            postgresql_where=sa.text("attempt_id IS NOT NULL"),
        ),
        sa.Index(
            "ix_publication_approved",
            "approved_by",
            postgresql_where=sa.text("approved_by IS NOT NULL"),
        ),
        sa.Index("ix_publication_paper", "teacher_paper_id"),
        sa.Index("ix_publication_upload", "upload_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    generation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("marking_generations.id", ondelete="CASCADE"),
        nullable=False,
    )
    lane: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="main")
    scope: Mapped[str] = mapped_column(sa.Text, nullable=False)
    teacher_paper_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    upload_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    student_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("attempts.id", ondelete="SET NULL"), nullable=True
    )
    acknowledged_leaf_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    authority: Mapped[str] = mapped_column(sa.Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(sa.Text, nullable=False)
    request_digest: Mapped[str] = mapped_column(sa.Text, nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    retired_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    retire_reason: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    retired_lease: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)


class PublishReceipt(Base):
    """The answer to one publish request, kept so a retry can be told from a new request.

    ``publish_in`` writes one for every success (v17 §5.1, "Uploader-only response needs a replay
    receipt without synthesizing a student publication"). An uploader-only publish makes no
    ``result_publications`` row, so without a receipt a lost response could not be replayed once a
    newer generation was published, and a reused key naming another generation could not be
    refused. ``(actor_id, idempotency_key)`` is unique, so the key space is one per actor
    whichever way the request was answered.

    ``publication_id`` is ``NULL`` for an uploader-only publish, and when the publication was
    later deleted with its student. Nothing here is a result: the row says what was asked
    (``request_digest``, which binds the generation, scope, student, authority and
    acknowledgement) and which generation it made current.
    """

    __tablename__ = "publish_receipts"
    __table_args__ = (
        sa.Index("uq_publish_receipt_key", "actor_id", "idempotency_key", unique=True),
        sa.Index("ix_publish_receipt_generation", "generation_id"),
        sa.Index(
            "ix_publish_receipt_publication",
            "publication_id",
            postgresql_where=sa.text("publication_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    generation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("marking_generations.id", ondelete="CASCADE"),
        nullable=False,
    )
    publication_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("result_publications.id", ondelete="SET NULL")
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(sa.Text, nullable=False)
    request_digest: Mapped[str] = mapped_column(sa.Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


__all__ = [
    "FeatureSwitch",
    "MarkingGeneration",
    "PublishReceipt",
    "ResultPublication",
    "UploadSchemeVersion",
]
