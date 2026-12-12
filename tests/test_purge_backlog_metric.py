"""Purge-backlog visibility on the platform-admin pipeline-health metric (Task 11).

A purge that keeps failing (Task 10's sweeper) is otherwise invisible: the rows
it should have removed are already hidden from every tenant-facing reader by
the soft-delete loader criterion, so nothing downstream would ever notice the
sweep has stalled. ``PlatformAdminService.pipeline_health().purge_backlog``
counts attempts more than a day past their purge cutoff and still present,
giving an administrator the one aggregate number that catches it.

``now`` is fixed and injected (matching :meth:`PlatformAdminService.counts`'s
own convention) so the boundary between "purge is keeping up" and "purge is
overdue" is exercised precisely, rather than racing the wall clock.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import sqlalchemy as sa

from lemely.core.deletion import purge_cutoff
from lemely.db.admin_repo import PlatformAdminService
from lemely.db.models import Attempt, TeacherPaper, Upload, User
from lemely.db.models.enums import Role

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

_NOW = datetime(2026, 1, 15, tzinfo=UTC)


@dataclass(frozen=True)
class _Seeded:
    attempt_id: uuid.UUID


def _seed_deleted_attempt(sm: sessionmaker[Session], *, deleted_at: datetime) -> _Seeded:
    """A student, one upload, and one attempt, soft-deleted at ``deleted_at``.

    The ``UPDATE`` that stamps ``deleted_at`` is a Core statement, not a
    session add/flush, so it is unaffected by the soft-delete loader criterion
    that governs ORM ``SELECT``s.
    """
    uid = uuid.uuid4()
    upload_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=Role.student))
        session.flush()
        session.add(Upload(id=upload_id, user_id=uid, storage_path=f"uploads/{upload_id}.pdf"))
        session.flush()
        session.add(
            Attempt(
                id=attempt_id,
                user_id=uid,
                upload_id=upload_id,
                subject_code="0625",
                awarded_marks=30,
                maximum_marks=40,
                percentage=75.0,
                recorded_at=_NOW,
            )
        )
    with sm.begin() as session:
        result = session.execute(
            sa.update(Attempt).where(Attempt.id == attempt_id).values(deleted_at=deleted_at)
        )
        assert result.rowcount == 1  # type: ignore[attr-defined]
    return _Seeded(attempt_id=attempt_id)


def test_backlog_counts_a_row_that_should_have_been_purged(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Deleted well past the one-day grace on top of the purge cutoff: overdue."""
    _seed_deleted_attempt(
        migrated_sessionmaker,
        deleted_at=purge_cutoff(_NOW) - timedelta(days=1, minutes=1),
    )
    service = PlatformAdminService(migrated_sessionmaker)

    health = service.pipeline_health(
        exact_boundary_keys=0, subject_default_boundary_keys=0, now=_NOW
    )

    assert health.purge_backlog == 1


def test_backlog_is_zero_when_purge_is_keeping_up(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Deleted right at the purge cutoff — purgeable, but not yet overdue by a
    full day, so a sweeper that simply hasn't run in the last instant is not
    reported as backlogged.
    """
    _seed_deleted_attempt(migrated_sessionmaker, deleted_at=purge_cutoff(_NOW))
    service = PlatformAdminService(migrated_sessionmaker)

    health = service.pipeline_health(
        exact_boundary_keys=0, subject_default_boundary_keys=0, now=_NOW
    )

    assert health.purge_backlog == 0


def _seed_deleted_console_paper(sm: sessionmaker[Session], *, deleted_at: datetime) -> uuid.UUID:
    """A teacher and one grading-console paper, soft-deleted at ``deleted_at`` (R2)."""
    uid = uuid.uuid4()
    paper_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=Role.teacher))
        session.flush()
        session.add(
            TeacherPaper(
                id=paper_id,
                uploaded_by=uid,
                storage_path=f"teacher/{uid}/{paper_id.hex}/scan.pdf",
                deleted_at=deleted_at,
            )
        )
    return paper_id


def test_backlog_counts_an_overdue_console_paper_too(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """A stuck console purge is as invisible as a stuck student one, so it counts."""
    _seed_deleted_attempt(
        migrated_sessionmaker,
        deleted_at=purge_cutoff(_NOW) - timedelta(days=1, minutes=1),
    )
    _seed_deleted_console_paper(
        migrated_sessionmaker,
        deleted_at=purge_cutoff(_NOW) - timedelta(days=1, minutes=1),
    )
    _seed_deleted_console_paper(migrated_sessionmaker, deleted_at=purge_cutoff(_NOW))
    service = PlatformAdminService(migrated_sessionmaker)

    health = service.pipeline_health(
        exact_boundary_keys=0, subject_default_boundary_keys=0, now=_NOW
    )

    assert health.purge_backlog == 2


# -- the scheme-erase backlog beside it (missing-pages retention) -------------------------------


def _seed_scheme_version(sm: sessionmaker[Session], *, unused_since: datetime | None) -> uuid.UUID:
    """A student's upload with one private scheme copy whose retention clock is ``unused_since``."""
    uid = uuid.uuid4()
    upload_id = uuid.uuid4()
    version_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=Role.student))
        session.flush()
        session.add(Upload(id=upload_id, user_id=uid, storage_path=f"uploads/{upload_id}.pdf"))
        session.flush()
        session.execute(
            sa.text(
                "INSERT INTO upload_scheme_versions (id, upload_id, version, source_kind, "
                "source_revision, input_identity, scheme_sha256, scheme, unused_since) "
                "VALUES (:id, :u, 1, 'corpus', 'r', 'i', 'h', CAST('{}' AS jsonb), :since)"
            ),
            {"id": version_id, "u": upload_id, "since": unused_since},
        )
    return version_id


def test_scheme_erase_backlog_counts_a_copy_more_than_a_day_past_its_erase_time(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    _seed_scheme_version(migrated_sessionmaker, unused_since=_NOW - timedelta(days=31, minutes=1))
    service = PlatformAdminService(migrated_sessionmaker)

    health = service.pipeline_health(
        exact_boundary_keys=0, subject_default_boundary_keys=0, now=_NOW
    )

    assert health.scheme_erase_backlog == 1
    assert health.purge_backlog == 0  # the two counts are separate


def test_scheme_erase_backlog_is_zero_while_the_job_keeps_up(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Due at thirty days, not yet a day late, and a copy whose clock never started: no backlog."""
    _seed_scheme_version(migrated_sessionmaker, unused_since=_NOW - timedelta(days=30))
    _seed_scheme_version(migrated_sessionmaker, unused_since=_NOW - timedelta(days=31))
    _seed_scheme_version(migrated_sessionmaker, unused_since=None)
    service = PlatformAdminService(migrated_sessionmaker)

    health = service.pipeline_health(
        exact_boundary_keys=0, subject_default_boundary_keys=0, now=_NOW
    )

    assert health.scheme_erase_backlog == 0
