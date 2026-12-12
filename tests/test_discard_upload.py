"""DELETE /api/student/uploads/{id}: the scan flow removes the copy a re-send replaced.

Only an unsent-for-marking scan goes. A marked paper and one being marked never do.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import sqlalchemy as sa
from fastapi.testclient import TestClient

from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.session import INCLUDE_DELETED
from lemely.db.upload_repo import StudentUploadRepository
from lemely.web import create_app
from lemely.web.deps import AuthContext, get_auth_context, get_student_upload_repo
from lemely.web.routers.marking import ALREADY_MARKED_MESSAGE, NOT_REMOVABLE_MESSAGE
from lemely.web.routers.student import BEING_MARKED_MESSAGE, MARKING_RUN_STALE_AFTER
from tests.marking_fixtures import pg_sessionmaker, seed_upload, seed_user  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _client(sm: sessionmaker[Session], user_id: uuid.UUID) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user_id), role=Role.student.value
    )
    app.dependency_overrides[get_student_upload_repo] = lambda: StudentUploadRepository(sm)
    return TestClient(app)


def _row(
    sm: sessionmaker[Session], pid: uuid.UUID
) -> sa.Row[tuple[datetime | None, str | None, UploadStatus]]:
    with sm() as session:
        return session.execute(
            sa.select(Upload.deleted_at, Upload.idempotency_key, Upload.status)
            .where(Upload.id == pid)
            .execution_options(**{INCLUDE_DELETED: True})
        ).one()


def _age(sm: sessionmaker[Session], pid: uuid.UUID, by: timedelta) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == pid).values(updated_at=datetime.now(UTC) - by)
        )


def test_an_unmarked_upload_is_removed_and_its_key_released(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.pending)
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == pid).values(idempotency_key="k-1"))
    api = _client(sm, student)

    assert api.delete(f"/api/student/uploads/{pid}").status_code == 204

    deleted_at, key, status = _row(sm, pid)
    assert deleted_at is not None and key is None and status is UploadStatus.pending
    # Gone for every reader, and removing it twice is the same 404 as any unknown paper.
    assert api.get(f"/api/student/uploads/{pid}").status_code == 404
    assert api.delete(f"/api/student/uploads/{pid}").status_code == 404


def test_a_marked_upload_is_never_removed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.complete)

    resp = _client(sm, student).delete(f"/api/student/uploads/{pid}")

    assert resp.status_code == 409
    assert resp.json()["detail"] == ALREADY_MARKED_MESSAGE
    deleted_at, _, status = _row(sm, pid)
    assert deleted_at is None and status is UploadStatus.complete


def test_an_upload_being_marked_is_never_removed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    api = _client(sm, student)

    live = api.delete(f"/api/student/uploads/{pid}")
    assert live.status_code == 409
    assert live.json()["detail"] == BEING_MARKED_MESSAGE

    # A run nothing is behind any more is not "being marked", yet it is still not deleted here.
    _age(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(minutes=1))
    lost = api.delete(f"/api/student/uploads/{pid}")
    assert lost.status_code == 409
    assert lost.json()["detail"] == NOT_REMOVABLE_MESSAGE

    deleted_at, _, status = _row(sm, pid)
    assert deleted_at is None and status is UploadStatus.processing


def test_an_upload_waiting_for_the_marking_slot_is_never_removed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """Queued for the run slot is a claimed run (processing, stage queued), not an unsent scan."""
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.pending)
    repo = StudentUploadRepository(sm)
    assert repo.claim_run(pid, stale_after=MARKING_RUN_STALE_AFTER) is not None
    progress = MarkingProgressRepository(sm)
    attempt = progress.reset(pid, owner_kind="student")
    progress.set_stage(pid, "queued", attempt=attempt)

    resp = _client(sm, student).delete(f"/api/student/uploads/{pid}")

    assert resp.status_code == 409
    assert resp.json()["detail"] == BEING_MARKED_MESSAGE
    deleted_at, _, status = _row(sm, pid)
    assert deleted_at is None and status is UploadStatus.processing


def test_a_failed_upload_is_left_alone(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.failed)

    resp = _client(sm, student).delete(f"/api/student/uploads/{pid}")

    assert resp.status_code == 409
    assert resp.json()["detail"] == NOT_REMOVABLE_MESSAGE
    assert _row(sm, pid)[0] is None


def test_someone_elses_upload_and_a_malformed_id_are_the_same_404(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    owner, other = seed_user(sm), seed_user(sm)
    pid = seed_upload(sm, owner, status=UploadStatus.pending)
    api = _client(sm, other)

    assert api.delete(f"/api/student/uploads/{pid}").status_code == 404
    assert api.delete("/api/student/uploads/not-a-uuid").status_code == 404
    assert api.delete(f"/api/student/uploads/{uuid.uuid4()}").status_code == 404
    assert _row(sm, pid)[0] is None


def test_a_run_and_a_removal_cannot_both_win(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The delete is conditional on the row being unclaimed, so a claim in between wins alone."""
    sm = pg_sessionmaker
    student = seed_user(sm)
    repo = StudentUploadRepository(sm)

    claimed_first = seed_upload(sm, student, status=UploadStatus.pending)
    assert repo.claim_run(claimed_first, stale_after=MARKING_RUN_STALE_AFTER) is not None
    assert repo.delete_unmarked(claimed_first) is False
    deleted_at, _, status = _row(sm, claimed_first)
    assert deleted_at is None and status is UploadStatus.processing

    deleted_first = seed_upload(sm, student, status=UploadStatus.pending)
    assert repo.delete_unmarked(deleted_first) is True
    assert repo.claim_run(deleted_first, stale_after=MARKING_RUN_STALE_AFTER) is None
    assert _row(sm, deleted_first)[2] is UploadStatus.pending
