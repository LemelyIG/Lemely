"""GET /api/teacher/uploads/recent (redesign L6)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from fastapi.testclient import TestClient

from lemely.db.models.enums import Role, UploadStatus
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.web import create_app
from lemely.web.deps import AuthContext, get_auth_context, get_teacher_paper_repo
from lemely.web.routers.teacher import NO_SCHEME_MESSAGE
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper, seed_user  # noqa: F401

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _client(sm: sessionmaker[Session], user: uuid.UUID, role: Role) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user), role=role.value
    )
    app.dependency_overrides[get_teacher_paper_repo] = lambda: TeacherPaperRepository(
        sm, stale_after=timedelta(minutes=15)
    )
    return TestClient(app)


def test_rows_map_each_state(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t = seed_user(sm, Role.teacher)
    now = datetime.now(UTC)
    seed_teacher_paper(sm, t, original_filename="a.pdf", status=UploadStatus.pending)
    seed_teacher_paper(
        sm,
        t,
        original_filename="b.pdf",
        status=UploadStatus.processing,
        stage="queued",
        run_started_at=now,
    )
    seed_teacher_paper(
        sm,
        t,
        original_filename="c.pdf",
        status=UploadStatus.processing,
        stage="mark",
        progress_index=8,
        progress_total=14,
        run_started_at=now,
    )
    seed_teacher_paper(
        sm, t, original_filename="d.pdf", status=UploadStatus.failed, error="Grading failed: boom"
    )
    seed_teacher_paper(
        sm, t, original_filename="e.pdf", status=UploadStatus.failed, error=NO_SCHEME_MESSAGE
    )
    rows = {
        r["title"]: r
        for r in _client(sm, t, Role.teacher).get("/api/teacher/uploads/recent").json()["uploads"]
    }
    assert rows["a.pdf"]["kind"] == "queued"
    assert rows["b.pdf"]["kind"] == "queued"
    assert (rows["c.pdf"]["kind"], rows["c.pdf"]["done"], rows["c.pdf"]["total"]) == (
        "marking",
        8,
        14,
    )
    assert rows["d.pdf"]["kind"] == "stopped"
    assert rows["e.pdf"]["kind"] == "no_scheme"
    assert all(r["papers"] == 1 and r["namesNeedYou"] is None for r in rows.values())


def test_limit_and_visibility(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    t, other = seed_user(sm, Role.teacher), seed_user(sm, Role.teacher)
    for _ in range(3):
        seed_teacher_paper(sm, t)
    seed_teacher_paper(sm, other)
    body = _client(sm, t, Role.teacher).get("/api/teacher/uploads/recent?limit=2").json()
    assert len(body["uploads"]) == 2


def test_students_are_refused(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm = pg_sessionmaker
    s = seed_user(sm, Role.student)
    assert _client(sm, s, Role.student).get("/api/teacher/uploads/recent").status_code == 403


def test_marked_counts_review_items() -> None:
    from unittest.mock import MagicMock

    from lemely.web.services.marking_progress import recent_upload_dto

    q_ok, q_review = MagicMock(), MagicMock()
    row = MagicMock()
    row.id, row.original_filename, row.created_at = uuid.uuid4(), "f.pdf", datetime.now(UTC)
    row.status, row.stale, row.error, row.stage, row.progress = (
        UploadStatus.complete,
        False,
        None,
        "mark",
        None,
    )
    row.metadata = None
    row.report.correction.questions = [q_ok, q_review]
    row.report.correction.metadata.subject_code, row.report.correction.metadata.paper_number = (
        "0580",
        4,
    )
    row.report.correction.metadata.paper_variant = 2
    import lemely.web.services.marking_progress as svc

    original = svc.review_reasons_for
    svc.review_reasons_for = lambda q: iter(["low"]) if q is q_review else iter([])  # type: ignore[assignment]
    try:
        dto = recent_upload_dto(row)
    finally:
        svc.review_reasons_for = original  # type: ignore[assignment]
    assert (dto.kind, dto.toReview, dto.code) == ("marked", 1, "0580/42")
