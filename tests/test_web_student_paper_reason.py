"""The teacher's student-paper route never returns integrity wording, to any teacher.

``GET /api/teacher/students/{sid}/papers/{aid}`` lists each question's ``reviewReason``. The
marker appends ``plagiarism (score 0.94)`` to it for a flagged answer. That sentence belongs to
the review queue; this route is a marks view and drops it, for the marking teacher and for any
other teacher of the student alike, on a student's upload and on a released teacher paper.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.history_repo import DbHistoryStore
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.teacher_paper_repo import _stored_report
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_class_service,
    get_exam_cells_repo,
    get_history_store,
)
from tests.cover_link_fixtures import World, repo_for, seed_world
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper  # noqa: F401
from tests.test_released_attempt import RUN_STARTED, _batch
from tests.test_self_review_repo import (
    _INTEGRITY_ONLY_REASON,
    _question,
    _report,
    _scheme,
    _seed_attempt,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

OTHER_REASON = "Answer hard to read"


@pytest.fixture
def client(pg_sessionmaker: sessionmaker[Session]) -> Iterator[TestClient]:  # noqa: F811
    sm = pg_sessionmaker
    app = create_app()
    app.dependency_overrides[get_history_store] = lambda: DbHistoryStore(sm)
    app.dependency_overrides[get_class_service] = lambda: ClassService(sm)
    app.dependency_overrides[get_exam_cells_repo] = lambda: ExamCellsRepository(sm)
    yield TestClient(app)
    app.dependency_overrides.clear()


def _as(client: TestClient, user: uuid.UUID) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user), role=Role.teacher.value
    )


def _questions() -> list[object]:
    return [
        _question(
            "1",
            matched=["p1"],
            maximum=2,
            needs_review=True,
            plagiarism_flagged=True,
            review_reason=_INTEGRITY_ONLY_REASON,
        ),
        _question(
            "2",
            matched=[],
            maximum=3,
            confidence_score=0.2,
            needs_review=True,
            plagiarism_flagged=True,
            review_reason=f"{_INTEGRITY_ONLY_REASON} | {OTHER_REASON}",
        ),
    ]


def _teach_amira_too(sm: sessionmaker[Session], w: World) -> None:
    """The second teacher teaches the student too: a class of theirs the student is in."""
    with sm.begin() as session:
        class_id = session.execute(
            select(SchoolClass.id).where(SchoolClass.teacher_id == w.t2)
        ).scalar_one()
        session.add(ClassEnrollment(class_id=class_id, student_id=w.amira))


def _released_copy(sm: sessionmaker[Session], w: World) -> uuid.UUID:
    paper = seed_teacher_paper(
        sm,
        w.t1,
        batch_id=_batch(sm, w.t1, released=True),
        student_id=w.amira,
        status=UploadStatus.complete,
        link_state="confirmed",
        report_json=_stored_report(_report(_questions())),  # type: ignore[arg-type]
        mark_scheme_json=_scheme().model_dump(mode="json"),
        run_started_at=RUN_STARTED,
    )
    attempt = repo_for(sm).sync_released_attempt(paper, AttemptRepository(sm))
    assert attempt is not None
    return attempt


def _student_upload(sm: sessionmaker[Session], w: World) -> uuid.UUID:
    return _seed_attempt(sm, w.amira, _questions())  # type: ignore[arg-type]


@pytest.mark.parametrize("source", ["released_copy", "student_upload"])
@pytest.mark.parametrize("viewer", ["marking_teacher", "other_teacher"])
def test_no_teacher_gets_integrity_wording_from_the_student_paper_route(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    client: TestClient,
    source: str,
    viewer: str,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    _teach_amira_too(sm, w)
    attempt = _released_copy(sm, w) if source == "released_copy" else _student_upload(sm, w)
    _as(client, w.t1 if viewer == "marking_teacher" else w.t2)

    res = client.get(f"/api/teacher/students/{w.amira}/papers/{attempt}")

    assert res.status_code == 200, res.text
    assert "plagiar" not in res.text.lower()
    assert "0.94" not in res.text
    by_id = {q["questionId"]: q for q in res.json()["questions"]}
    assert by_id["1"]["reviewReason"] is None
    assert by_id["2"]["reviewReason"] == OTHER_REASON


def test_a_non_integrity_reason_is_unchanged(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    attempt = _seed_attempt(
        sm,
        w.amira,
        [_question("1", matched=[], maximum=2, needs_review=True, review_reason=OTHER_REASON)],
    )
    _as(client, w.t1)

    body = client.get(f"/api/teacher/students/{w.amira}/papers/{attempt}").json()

    assert body["questions"][0]["reviewReason"] == OTHER_REASON
