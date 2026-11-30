"""Upload batches for teacher bulk upload (redesign L6, cover linking).

Only the uploader reaches a batch to add papers or release it. A school admin of the
uploader's school can read it (the same rule as :func:`teacher_paper_visible`) but never
change it, and a platform admin has no access at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy import select

from lemely.db.models.enums import MembershipRole, Role
from lemely.db.models.orgs import SchoolMembership
from lemely.db.models.teacher_upload_batches import TeacherUploadBatch

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session, sessionmaker


class BatchNotFoundError(Exception):
    """No such batch for this actor (never tells a stranger it exists)."""


class BatchReleasedError(Exception):
    """The batch is released, so no paper can be added to it."""


@dataclass(frozen=True, slots=True)
class BatchRow:
    """Detached snapshot of a batch."""

    id: uuid.UUID
    uploaded_by: uuid.UUID
    scheme_storage_path: str | None
    released_at: datetime | None
    released_by: uuid.UUID | None
    created_at: datetime


def _row(batch: TeacherUploadBatch) -> BatchRow:
    return BatchRow(
        id=batch.id,
        uploaded_by=batch.uploaded_by,
        scheme_storage_path=batch.scheme_storage_path,
        released_at=batch.released_at,
        released_by=batch.released_by,
        created_at=batch.created_at,
    )


class UploadBatchRepository:
    """Create, read and release :class:`TeacherUploadBatch` rows."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Bind to a ``sessionmaker``."""
        self._sm = session_factory

    def create(self, *, uploaded_by: uuid.UUID, scheme_storage_path: str | None) -> uuid.UUID:
        """Insert an unreleased batch and return its id."""
        with self._sm.begin() as session:
            batch = TeacherUploadBatch(
                uploaded_by=uploaded_by, scheme_storage_path=scheme_storage_path
            )
            session.add(batch)
            session.flush()
            return batch.id

    def get_for_upload(self, batch_id: uuid.UUID, *, actor_id: uuid.UUID) -> BatchRow:
        """The batch for adding a paper: uploader only, and only while unreleased."""
        with self._sm() as session:
            batch = session.get(TeacherUploadBatch, batch_id)
            if batch is None or batch.uploaded_by != actor_id:
                raise BatchNotFoundError(str(batch_id))
            if batch.released_at is not None:
                raise BatchReleasedError(str(batch_id))
            return _row(batch)

    def get_visible(
        self, batch_id: uuid.UUID, viewer_id: uuid.UUID, viewer_role: Role
    ) -> BatchRow | None:
        """The batch for its uploader or a school admin of the uploader's school, else ``None``."""
        if viewer_role is Role.platform_admin:
            return None
        cond = TeacherUploadBatch.uploaded_by == viewer_id
        if viewer_role is Role.school_admin:
            admin_schools = select(SchoolMembership.school_id).where(
                SchoolMembership.user_id == viewer_id,
                SchoolMembership.membership_role == MembershipRole.school_admin,
            )
            teachers = select(SchoolMembership.user_id).where(
                SchoolMembership.school_id.in_(admin_schools),
                SchoolMembership.membership_role == MembershipRole.teacher,
            )
            cond = sa.or_(cond, TeacherUploadBatch.uploaded_by.in_(teachers))
        with self._sm() as session:
            batch = session.scalars(
                select(TeacherUploadBatch).where(TeacherUploadBatch.id == batch_id, cond)
            ).one_or_none()
            return None if batch is None else _row(batch)

    def release(self, batch_id: uuid.UUID, *, actor_id: uuid.UUID) -> BatchRow:
        """Release the batch. Uploader only; the first release wins, later calls are no-ops."""
        with self._sm.begin() as session:
            session.execute(
                sa.update(TeacherUploadBatch)
                .where(
                    TeacherUploadBatch.id == batch_id,
                    TeacherUploadBatch.uploaded_by == actor_id,
                    TeacherUploadBatch.released_at.is_(None),
                )
                .values(released_at=datetime.now(UTC), released_by=actor_id)
            )
            batch = session.get(TeacherUploadBatch, batch_id, populate_existing=True)
            if batch is None or batch.uploaded_by != actor_id:
                raise BatchNotFoundError(str(batch_id))
            return _row(batch)


__all__ = [
    "BatchNotFoundError",
    "BatchReleasedError",
    "BatchRow",
    "UploadBatchRepository",
]
